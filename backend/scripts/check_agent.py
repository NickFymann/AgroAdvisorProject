"""One live, temporary end-to-end ADK request using the server environment."""

from __future__ import annotations

import asyncio
import os
import time
from uuid import uuid4

from app.auth import hash_password
from app.geo import Point
from app.main import create_app


def _assert_usable_result(result: dict) -> None:
    """Require a concise, sourced field recommendation from the live model."""
    for name in ("climate", "soil"):
        source = result.get("sources", {}).get(name)
        if not source or not source["available"]:
            reason = source["reason"] if source else "missing_status"
            raise RuntimeError(f"required {name} source unavailable: {reason}")
        if source.get("partial"):
            raise RuntimeError(f"required {name} source incomplete: {source.get('reason')}")

    ids = result.get("recommendation_ids") or []
    if not 1 <= len(ids) <= 3 or len(set(ids)) != len(ids):
        raise RuntimeError("expected one to three distinct crop recommendations")
    if result.get("kind") != "analysis" or not result.get("answer", "").strip():
        raise RuntimeError("missing field recommendation")
    if "assessments" in result or "://" in result["answer"]:
        raise RuntimeError("technical crop data leaked into the public response")
    if not result["model"]["available"]:
        raise RuntimeError("the live model explanation was unavailable")


def _source_label(name: str, source: dict) -> str:
    if source.get("partial"):
        return f"{name}:partial:{source.get('reason') or 'incomplete_data'}"
    return f"{name}:{'ok' if source['available'] else source['reason']}"


async def main() -> None:
    if not os.getenv("GOOGLE_API_KEY"):
        raise SystemExit("GOOGLE_API_KEY is not configured in the server environment")

    app = create_app()
    database = app.state.database
    service = app.state.chat_service
    workflow = app.state.agent_workflow
    owner_id = uuid4()
    chat = None
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            await connection.execute(
                "INSERT INTO users (id, username, password_hash) VALUES ($1, $2, $3)",
                owner_id, f"live-agent-{owner_id.hex}", hash_password(uuid4().hex),
            )
        chat = await service.create_chat(owner_id)
        started = time.perf_counter()
        events = []
        async for event in workflow.run(
            owner_id, chat.id, "Какие культуры подходят здесь и почему?",
            Point(lat=47.0, lon=39.8),
        ):
            events.append(event)
        elapsed = time.perf_counter() - started
        terminal = events[-1]
        if terminal.kind != "completed":
            raise RuntimeError(f"ADK run did not complete: {terminal.payload()}")
        result = terminal.data["result"]
        statuses = ",".join(
            _source_label(name, item) for name, item in result.get("sources", {}).items()
        )
        print(
            f"model={result['model']['name']}; "
            f"model_status={'ok' if result['model']['available'] else result['model']['reason']}; "
            f"recommendations={len(result.get('recommendation_ids', []))}; sources={statuses}; "
            f"elapsed_s={elapsed:.2f}"
        )
        print(f"result={result['answer']}")
        _assert_usable_result(result)
    finally:
        if chat is not None:
            await service.adk_sessions.delete_session(
                app_name=service.adk_app_name,
                user_id=str(owner_id),
                session_id=chat.adk_session_id,
            )
        pool = await database.pool()
        async with pool.acquire() as connection:
            await connection.execute("DELETE FROM users WHERE id = $1", owner_id)
        await workflow.close()
        await service.close()
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
