"""HTTP entry point for the agronomic advisor."""

import asyncio
import logging
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.agent.runner import AgentWorkflow
from app.auth import router as auth_router
from app.chats.router import router as chats_router
from app.chats.service import ChatService
from app.crops.router import router as crops_router
from app.db import Database, database_url_from_env
from app.demo import demo_description, demo_mode_enabled
from app.economics import router as economics_router
from app.field_calendar.advisor import CalendarAdvisor, router as calendar_advisor_router
from app.field_calendar.router import router as field_calendar_router
from app.geo import region_geojson


logger = logging.getLogger(__name__)
STALE_SWEEP_SECONDS = 30


def create_app(
    database_url: str | None = None, connection_timeout: float = 2.0
) -> FastAPI:
    demo_mode = demo_mode_enabled()
    database = Database(
        database_url or database_url_from_env(),
        connection_timeout=connection_timeout,
    )
    chat_service = ChatService(database)
    agent_workflow = AgentWorkflow(chat_service, demo_mode=demo_mode)

    async def sweep_stale_runs() -> None:
        while True:
            await asyncio.sleep(STALE_SWEEP_SECONDS)
            try:
                await chat_service.expire_stale_runs()
            except Exception:
                logger.exception("could not expire stale chat runs")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            await chat_service.expire_stale_runs()
        except Exception:
            logger.exception("could not expire stale chat runs on startup")
        sweep_task = asyncio.create_task(sweep_stale_runs())
        try:
            yield
        finally:
            sweep_task.cancel()
            await asyncio.gather(sweep_task, return_exceptions=True)
            try:
                await agent_workflow.close()
            finally:
                try:
                    await chat_service.close()
                finally:
                    await database.close()

    app = FastAPI(title="Агрономический советник", lifespan=lifespan)
    app.state.database = database
    app.state.chat_service = chat_service
    app.state.agent_workflow = agent_workflow
    app.state.calendar_advisor = CalendarAdvisor(client=agent_workflow.client, demo_mode=demo_mode)
    app.state.demo_mode = demo_mode
    app.include_router(auth_router)
    app.include_router(chats_router)
    app.include_router(crops_router)
    app.include_router(economics_router)
    app.include_router(field_calendar_router)
    app.include_router(calendar_advisor_router)

    @app.get("/api/region")
    async def region() -> dict:
        return region_geojson()

    @app.get("/api/demo")
    async def demo() -> dict:
        return demo_description(demo_mode)

    @app.get("/api/health")
    async def health() -> JSONResponse:
        try:
            vector_ready = await database.vector_is_ready()
        except (asyncpg.PostgresError, OSError, asyncio.TimeoutError, ValueError):
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unavailable",
                    "database": "unavailable",
                    "vector": "unavailable",
                },
            )
        if not vector_ready:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unavailable",
                    "database": "ready",
                    "vector": "unavailable",
                },
            )
        return JSONResponse(
            content={"status": "ready", "database": "ready", "vector": "ready"}
        )

    return app


app = create_app()
