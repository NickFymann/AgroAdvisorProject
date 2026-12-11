"""HTTP streaming and recovery against the real PostgreSQL chat store."""

from __future__ import annotations

import asyncio
import json
import socket
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from starlette.requests import ClientDisconnect

import app.chats.router as chat_router
from app.agent.events import WorkflowEvent
from app.agent.runner import AgentWorkflow
from app.auth import AuthUser, hash_password
from app.chats.repository import RunConflict
from app.crops.growth_windows import load_growth_windows
from app.crops.repository import import_growth_windows, import_profiles, load_profiles
from app.db import Database, database_url_from_env
from app.main import create_app
from test_agent_workflow import (
    DATA,
    ScriptedModel,
    _instruction_facts,
    fixture_climate,
    fixture_forecast,
    fixture_search,
    fixture_soil,
)


POINT = {"lat": 47.2357, "lon": 39.7015}


@dataclass
class WebEnvironment:
    app: object
    database: Database
    client: httpx.AsyncClient
    users: list[UUID]
    sessions: list[tuple[UUID, str]]

    async def add_user(self) -> str:
        user_id = uuid4()
        username = f"sse-test-{user_id.hex}"
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            await connection.execute(
                "INSERT INTO users (id, username, password_hash) VALUES ($1, $2, $3)",
                user_id, username, hash_password("test-secret"),
            )
        self.users.append(user_id)
        return username

    async def authenticated_client(self) -> tuple[httpx.AsyncClient, str]:
        username = await self.add_user()
        client = httpx.AsyncClient(base_url=str(self.client.base_url), timeout=5)
        login = await client.post(
            "/api/auth/login",
            json={"username": username, "password": "test-secret"},
            headers={"Origin": str(self.client.base_url).rstrip("/")},
        )
        assert login.status_code == 200, login.text
        return client, login.json()["csrf_token"]

    async def create_chat(self, client: httpx.AsyncClient, csrf: str) -> str:
        created = await client.post(
            "/api/chats", headers=mutation_headers(client, csrf),
        )
        assert created.status_code == 201, created.text
        chat = created.json()
        self.sessions.append((UUID(chat["owner_id"]), chat["adk_session_id"]))
        return chat["id"]


def mutation_headers(client: httpx.AsyncClient, csrf: str, key: str | None = None):
    headers = {
        "Origin": str(client.base_url).rstrip("/"),
        "X-CSRF-Token": csrf,
    }
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


@pytest.fixture
async def web_env():
    database = Database(database_url_from_env(), connection_timeout=10)
    await database.migrate()
    app = create_app(database_url=database.database_url, connection_timeout=10)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    listener.setblocking(False)
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="critical", lifespan="off", ws="none",
    ))
    server_task = asyncio.create_task(server.serve(sockets=[listener]))
    env = WebEnvironment(app, database, None, [], [])
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5) as client:
            for _ in range(100):
                if server.started:
                    break
                if server_task.done():
                    await server_task
                await asyncio.sleep(0.01)
            assert server.started, "test HTTP server did not start"
            env.client = client
            yield env
    finally:
        server.should_exit = True
        await asyncio.wait_for(server_task, timeout=5)
        for owner_id, session_id in env.sessions:
            await app.state.chat_service.adk_sessions.delete_session(
                app_name=app.state.chat_service.adk_app_name,
                user_id=str(owner_id), session_id=session_id,
            )
        if env.users:
            pool = await database.pool()
            async with pool.acquire() as connection:
                await connection.execute(
                    "DELETE FROM users WHERE id = ANY($1::uuid[])", env.users,
                )
        await app.state.agent_workflow.close()
        await app.state.chat_service.close()
        await app.state.database.close()
        await database.close()


class SseReader:
    def __init__(self, response: httpx.Response):
        self._lines = response.aiter_lines()

    async def line(self, timeout: float = 3) -> str:
        return await asyncio.wait_for(anext(self._lines), timeout)

    async def event(self, timeout: float = 3) -> tuple[str, dict]:
        kind = None
        data = []
        while True:
            line = await self.line(timeout)
            if line == "":
                if kind is not None:
                    return kind, json.loads("\n".join(data))
                continue
            if line.startswith("event:"):
                kind = line.partition(":")[2].strip()
            elif line.startswith("data:"):
                data.append(line.partition(":")[2].strip())


async def wait_for_status(
    client: httpx.AsyncClient,
    chat_id: str,
    run_id: str,
    status: str,
):
    last_status = None
    for _ in range(50):
        response = await client.get(f"/api/chats/{chat_id}/runs/{run_id}")
        assert response.status_code == 200, response.text
        last_status = response.json()["status"]
        if last_status == status:
            return response.json()
        await asyncio.sleep(0.05)
    pytest.fail(f"run {run_id} did not reach {status}; last={last_status}")


@pytest.mark.asyncio
async def test_progress_arrives_before_provider_finishes(web_env, monkeypatch):
    """A delayed provider must not hold back the first actual HTTP frames."""
    client, csrf = await web_env.authenticated_client()
    try:
        monkeypatch.setattr(chat_router, "HEARTBEAT_SECONDS", 0.1, raising=False)
        chat_id = await web_env.create_chat(client, csrf)
        release_provider = asyncio.Event()
        provider_finished = asyncio.Event()

        async def delayed_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            assert str(target_chat_id) == chat_id
            run = existing_run
            pool = await web_env.database.pool()
            async with pool.acquire() as connection:
                async with connection.transaction():
                    # The HTTP claim transaction must end before the workflow starts.
                    locked_chat = await connection.fetchval(
                        "SELECT id FROM chats WHERE id = $1 FOR UPDATE NOWAIT",
                        target_chat_id,
                    )
                    assert locked_chat == target_chat_id
            yield WorkflowEvent("started", run.id, {"point": run.point.model_dump()})
            yield WorkflowEvent("source_status", run.id, {
                "name": "climate", "available": True, "reason": None,
            })
            await release_provider.wait()
            provider_finished.set()
            yield WorkflowEvent("comparison_ready", run.id, {"recommendation_ids": ["2114"]})
            completed = await web_env.app.state.chat_service.complete_run(
                owner_id, target_chat_id, run.id,
                result={"answer": "Пшеница подходит."},
            )
            yield WorkflowEvent("completed", run.id, completed.result_snapshot)

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", delayed_run)
        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages",
            json={"question": "Что посадить?", "point": POINT},
            headers=mutation_headers(client, csrf, "progress-1"),
        ) as response:
            assert response.status_code == 200, await response.aread()
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers.get("x-accel-buffering") == "no"
            reader = SseReader(response)
            started_kind, started = await reader.event()
            source_kind, source = await reader.event()
            assert started_kind == "started"
            assert UUID(started["run_id"])
            assert source_kind == "source_status"
            assert source["name"] == "climate"
            assert provider_finished.is_set() is False

            # A quiet provider keeps the connection alive without inventing progress.
            while True:
                heartbeat = await reader.line(timeout=3)
                if heartbeat.startswith(":"):
                    break
            assert provider_finished.is_set() is False
            release_provider.set()
            comparison_kind, _ = await reader.event()
            completed_kind, completed = await reader.event()
            assert comparison_kind == "comparison_ready"
            assert completed_kind == "completed"
            assert completed["run_id"] == started["run_id"]
            persisted = await client.get(
                f"/api/chats/{chat_id}/runs/{started['run_id']}"
            )
            assert persisted.json()["status"] == "completed"
            assert persisted.json()["result_snapshot"]["result"]["answer"] == "Пшеница подходит."
    finally:
        if "release_provider" in locals():
            release_provider.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_real_adk_progress_precedes_gated_forecast_and_final_answer_is_durable(web_env):
    """The real ADK workflow reaches HTTP clients before every provider finishes."""
    client, csrf = await web_env.authenticated_client()
    release_forecast = asyncio.Event()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        pool = await web_env.database.pool()
        await import_profiles(pool, load_profiles(DATA / "ecocrop.yaml"))
        await import_growth_windows(pool, load_growth_windows(DATA / "growth_calendar.yaml"))
        forecast_entered = asyncio.Event()
        forecast_finished = asyncio.Event()

        async def gated_forecast(point, http_client):
            forecast_entered.set()
            await release_forecast.wait()
            result = await fixture_forecast(point, http_client)
            forecast_finished.set()
            return result

        await web_env.app.state.agent_workflow.close()
        web_env.app.state.agent_workflow = AgentWorkflow(
            web_env.app.state.chat_service,
            model=ScriptedModel(),
            climate_provider=fixture_climate,
            forecast_provider=gated_forecast,
            soil_reader=fixture_soil,
            search_provider=fixture_search,
        )

        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages",
            json={"question": "Какие культуры подходят и почему?", "point": POINT},
            headers=mutation_headers(client, csrf, "real-adk-gated"),
        ) as response:
            assert response.status_code == 200, await response.aread()
            reader = SseReader(response)
            started_kind, started = await reader.event(timeout=10)
            assert started_kind == "started"
            await asyncio.wait_for(forecast_entered.wait(), timeout=10)
            source_kind, source = await reader.event(timeout=10)
            assert source_kind == "source_status"
            assert source["name"] in {"climate", "soil", "crop_search"}
            assert forecast_finished.is_set() is False

            release_forecast.set()
            kinds = [source_kind]
            terminal = None
            while terminal is None:
                kind, data = await reader.event(timeout=15)
                kinds.append(kind)
                if kind in {"completed", "run_error"}:
                    terminal = data
            assert "comparison_ready" in kinds
            assert kinds[-1] == "completed", terminal
            assert terminal["run_id"] == started["run_id"]
            assert terminal["result"]["recommendation_ids"]
            assert not {"assessments", "snippets"} & terminal["result"].keys()

            run = await client.get(f"/api/chats/{chat_id}/runs/{started['run_id']}")
            assert run.status_code == 200, run.text
            assert run.json()["status"] == "completed"
            assert run.json()["result_snapshot"]["result"] == terminal["result"]

        detail = await client.get(f"/api/chats/{chat_id}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["runs"][0]["status"] == "completed"
        assert any(
            message["role"] == "assistant" and message["text"].strip()
            for message in detail.json()["messages"]
        )
    finally:
        release_forecast.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_duplicate_request_creates_one_run(web_env, monkeypatch):
    """A retry of the same request joins its existing run and preserves its ID."""
    client, csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        release = asyncio.Event()
        executions = 0

        async def delayed_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            nonlocal executions
            executions += 1
            run = existing_run
            yield WorkflowEvent("started", run.id, {"point": run.point.model_dump()})
            await release.wait()
            completed = await web_env.app.state.chat_service.complete_run(
                owner_id, target_chat_id, run.id,
                result={"answer": "Готово"},
            )
            yield WorkflowEvent("completed", run.id, completed.result_snapshot)

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", delayed_run)
        body = {"question": "Что посадить?", "point": POINT}
        headers = mutation_headers(client, csrf, "same-request")
        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages", json=body, headers=headers,
        ) as first:
            first_reader = SseReader(first)
            first_kind, first_data = await first_reader.event()
            assert first_kind == "started"
            async with client.stream(
                "POST", f"/api/chats/{chat_id}/messages", json=body, headers=headers,
            ) as duplicate:
                duplicate_reader = SseReader(duplicate)
                duplicate_kind, duplicate_data = await duplicate_reader.event()
                assert duplicate_kind == "started"
                assert duplicate_data["run_id"] == first_data["run_id"]
                detail = await client.get(f"/api/chats/{chat_id}")
                assert detail.status_code == 200
                assert len(detail.json()["runs"]) == 1
                assert detail.json()["runs"][0]["idempotency_key"] == "same-request"
                assert executions == 1
                release.set()
                terminal_kind, _ = await first_reader.event()
                assert terminal_kind == "completed"
                await wait_for_status(client, chat_id, first_data["run_id"], "completed")
        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages", json=body, headers=headers,
        ) as replay:
            reader = SseReader(replay)
            replay_kind, replay_data = await reader.event()
            terminal_kind, _ = await reader.event()
            assert replay_kind == "started"
            assert replay_data["run_id"] == first_data["run_id"]
            assert terminal_kind == "completed"
            assert executions == 1
    finally:
        if "release" in locals():
            release.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_old_key_without_point_conflicts_after_chat_moves(web_env, monkeypatch):
    """HTTP replay uses the chat's current point when the request omits one."""
    client, csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        point_b = {"lat": 47.25, "lon": 39.72}

        async def completed_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            run = existing_run
            yield WorkflowEvent("started", run.id, {"point": run.point.model_dump()})
            completed = await web_env.app.state.chat_service.complete_run(
                owner_id, target_chat_id, run.id,
                result={"answer": "Готово"},
            )
            yield WorkflowEvent("completed", run.id, completed.result_snapshot)

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", completed_run)
        route = f"/api/chats/{chat_id}/messages"

        async def send_and_complete(key: str, point: dict) -> str:
            async with client.stream(
                "POST", route,
                json={"question": "Что посадить?", "point": point},
                headers=mutation_headers(client, csrf, key),
            ) as response:
                assert response.status_code == 200
                reader = SseReader(response)
                _, started = await reader.event()
                kind, _ = await reader.event()
                assert kind == "completed"
                return started["run_id"]

        first_id = await send_and_complete("old-key", POINT)
        second_id = await send_and_complete("new-key", point_b)
        assert first_id != second_id

        replay_without_point = await client.post(
            route, json={"question": "Что посадить?"},
            headers=mutation_headers(client, csrf, "old-key"),
        )
        assert replay_without_point.status_code == 409

        async with client.stream(
            "POST", route,
            json={"question": "Что посадить?", "point": POINT},
            headers=mutation_headers(client, csrf, "old-key"),
        ) as replay_original:
            assert replay_original.status_code == 200
            reader = SseReader(replay_original)
            _, started = await reader.event()
            kind, _ = await reader.event()
            assert kind == "completed"
            assert started["run_id"] == first_id
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_disconnect_terminalizes_run(web_env, monkeypatch):
    """Closing a live HTTP response releases the chat for a new request."""
    client, csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        waiting = asyncio.Event()
        producer_closed = asyncio.Event()

        async def cancellable_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            run = existing_run
            try:
                yield WorkflowEvent("started", run.id, {"point": run.point.model_dump()})
                if question == "Первый запрос":
                    await waiting.wait()
                else:
                    completed = await web_env.app.state.chat_service.complete_run(
                        owner_id, target_chat_id, run.id,
                        result={"answer": "Повтор успешен"},
                    )
                    yield WorkflowEvent("completed", run.id, completed.result_snapshot)
            finally:
                producer_closed.set()

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", cancellable_run)
        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages",
            json={"question": "Первый запрос", "point": POINT},
            headers=mutation_headers(client, csrf, "broken-connection"),
        ) as response:
            reader = SseReader(response)
            kind, first = await reader.event()
            assert kind == "started"
        interrupted = await wait_for_status(
            client, chat_id, first["run_id"], "cancelled",
        )
        assert producer_closed.is_set()
        assert interrupted["result_snapshot"] is None
        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages",
            json={"question": "Повтор", "point": POINT},
            headers=mutation_headers(client, csrf, "new-key"),
        ) as response:
            reader = SseReader(response)
            _, retried = await reader.event()
            kind, _ = await reader.event()
            assert kind == "completed"
            assert retried["run_id"] != first["run_id"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_disconnect_before_sse_body_releases_claim(web_env, monkeypatch):
    """A failed header send must not strand a run before the iterator starts."""
    client, csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        key = "disconnect-before-body"
        body = json.dumps({"question": "Что посадить?", "point": POINT}).encode()
        cookie = client.cookies.get("agronom_session")
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": f"/api/chats/{chat_id}/messages",
            "raw_path": f"/api/chats/{chat_id}/messages".encode(),
            "query_string": b"", "root_path": "",
            "headers": [
                (b"host", b"127.0.0.1"),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cookie", f"agronom_session={cookie}".encode()),
                (b"x-csrf-token", csrf.encode()),
                (b"idempotency-key", key.encode()),
            ],
            "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 12345),
        }
        received = False
        sent_start = False

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal sent_start
            if message["type"] == "http.response.start":
                sent_start = True
                raise OSError("connection closed before SSE body")

        with pytest.raises((OSError, ClientDisconnect)):
            await web_env.app(scope, receive, send)
        assert sent_start
        detail = await client.get(f"/api/chats/{chat_id}")
        assert detail.status_code == 200
        assert len(detail.json()["runs"]) == 1
        run_id = detail.json()["runs"][0]["id"]
        await wait_for_status(client, chat_id, run_id, "cancelled")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_cancellation_after_claim_commit_releases_chat(web_env, monkeypatch):
    """Cancel the HTTP handler after the INSERT commits, before it gets the run ID."""
    client, csrf = await web_env.authenticated_client()
    return_claim = asyncio.Event()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        me = (await client.get("/api/auth/me")).json()
        user = AuthUser(id=UUID(me["id"]), username=me["username"])
        service = web_env.app.state.chat_service
        real_claim = service.claim_run
        committed = asyncio.Event()

        async def hold_committed_claim(*args, **kwargs):
            result = await real_claim(*args, **kwargs)
            committed.set()
            await return_claim.wait()
            return result

        monkeypatch.setattr(service, "claim_run", hold_committed_claim)
        handler = asyncio.create_task(chat_router.post_message(
            UUID(chat_id), chat_router.MessagePayload(question="Первый вопрос", point=POINT),
            None, "claim-before-response", user, service,
        ))
        await asyncio.wait_for(committed.wait(), timeout=5)
        handler.cancel()
        with pytest.raises(asyncio.CancelledError):
            await handler
        return_claim.set()

        detail = await client.get(f"/api/chats/{chat_id}")
        assert len(detail.json()["runs"]) == 1
        first_id = detail.json()["runs"][0]["id"]
        await wait_for_status(client, chat_id, first_id, "cancelled")
        second, created = await real_claim(
            user.id, UUID(chat_id), "Второй вопрос", None, "after-cancel"
        )
        assert created and str(second.id) != first_id
        await service.cancel_run(user.id, UUID(chat_id), second.id)
    finally:
        return_claim.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_disconnect_waits_for_producer_shutdown_before_releasing_chat(web_env, monkeypatch):
    """The chat slot stays held while a cancelled producer is still closing."""
    client, csrf = await web_env.authenticated_client()
    allow_shutdown = asyncio.Event()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        body = json.dumps({"question": "Первый вопрос", "point": POINT}).encode()
        cookie = client.cookies.get("agronom_session")
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": f"/api/chats/{chat_id}/messages",
            "raw_path": f"/api/chats/{chat_id}/messages".encode(),
            "query_string": b"", "root_path": "",
            "headers": [
                (b"host", b"127.0.0.1"),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cookie", f"agronom_session={cookie}".encode()),
                (b"x-csrf-token", csrf.encode()),
                (b"idempotency-key", b"shutdown-order"),
            ],
            "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 12345),
        }
        received = False
        producer_entered = asyncio.Event()
        shutdown_entered = asyncio.Event()
        shutdown_done = asyncio.Event()

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": body, "more_body": False}
            await producer_entered.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        async def blocked_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            try:
                producer_entered.set()
                yield WorkflowEvent("started", existing_run.id, {"point": existing_run.point.model_dump()})
                await asyncio.Event().wait()
            finally:
                shutdown_entered.set()
                await allow_shutdown.wait()
                shutdown_done.set()

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", blocked_run)
        handler = asyncio.create_task(web_env.app(scope, receive, send))
        await asyncio.wait_for(shutdown_entered.wait(), timeout=5)
        detail = await client.get(f"/api/chats/{chat_id}")
        first_id = detail.json()["runs"][0]["id"]
        await asyncio.sleep(0.1)
        held = await client.get(f"/api/chats/{chat_id}/runs/{first_id}")
        assert held.json()["status"] in {"pending", "running"}
        with pytest.raises(RunConflict):
            await web_env.app.state.chat_service.claim_run(
                UUID(detail.json()["owner_id"]), UUID(chat_id),
                "Второй вопрос", None, "after-disconnect",
            )
        assert not shutdown_done.is_set()

        allow_shutdown.set()
        await wait_for_status(client, chat_id, first_id, "cancelled")
        await asyncio.wait_for(handler, timeout=5)
    finally:
        allow_shutdown.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_failed_progress_send_stops_work_before_releasing_chat(web_env, monkeypatch):
    """A broken SSE write must stop the producer before a new run may start."""
    client, csrf = await web_env.authenticated_client()
    release = asyncio.Event()
    producer_closed = asyncio.Event()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        body = json.dumps({"question": "Что посадить?", "point": POINT}).encode()
        cookie = client.cookies.get("agronom_session")
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": f"/api/chats/{chat_id}/messages",
            "raw_path": f"/api/chats/{chat_id}/messages".encode(),
            "query_string": b"", "root_path": "",
            "headers": [
                (b"host", b"127.0.0.1"),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cookie", f"agronom_session={cookie}".encode()),
                (b"x-csrf-token", csrf.encode()),
                (b"idempotency-key", b"broken-progress-write"),
            ],
            "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 12345),
        }
        received = False
        progress_sent = False

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal progress_sent
            if message["type"] == "http.response.body" and b"event: source_status" in message["body"]:
                progress_sent = True
                raise OSError("connection closed after progress")

        async def blocked_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            run = existing_run
            try:
                yield WorkflowEvent("started", run.id, {"point": run.point.model_dump()})
                yield WorkflowEvent("source_status", run.id, {"name": "climate", "available": True})
                await release.wait()
            finally:
                producer_closed.set()

        retained_responses = []
        response_class = chat_router.ClaimedRunResponse

        def retain_response(*args, **kwargs):
            response = response_class(*args, **kwargs)
            retained_responses.append(response)
            return response

        monkeypatch.setattr(chat_router, "ClaimedRunResponse", retain_response)
        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", blocked_run)
        with pytest.raises((OSError, ClientDisconnect)):
            await web_env.app(scope, receive, send)
        assert progress_sent
        detail = await client.get(f"/api/chats/{chat_id}")
        assert detail.status_code == 200
        run_id = detail.json()["runs"][0]["id"]
        await wait_for_status(client, chat_id, run_id, "cancelled")
        assert producer_closed.is_set(), "workflow kept running after the chat slot was released"
    finally:
        release.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_message_replacement_and_rollback_through_http(web_env):
    client, csrf = await web_env.authenticated_client()
    outsider, outsider_csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        route = f"/api/chats/{chat_id}/messages"
        await web_env.app.state.agent_workflow.close()
        model = ScriptedModel(route={"intent": "conversation", "answer": "Ответ советника."})
        web_env.app.state.agent_workflow = AgentWorkflow(web_env.app.state.chat_service, model=model)

        async def send(body, key):
            async with client.stream(
                "POST", route, json=body, headers=mutation_headers(client, csrf, key),
            ) as response:
                assert response.status_code == 200, await response.aread()
                reader = SseReader(response)
                kind, started = await reader.event()
                assert kind == "started"
                kind, terminal = await reader.event()
                assert kind == "completed", terminal
                return started

        prefix = await send({"question": "Вопрос до редактирования"}, "prefix")
        await send({"question": "Исходный вопрос"}, "original")
        detail_url = f"/api/chats/{chat_id}"
        before_append = (await client.get(detail_url)).json()
        original = before_append["messages"][2]
        assert original["role"] == "user"
        revision = before_append["history_version"]
        later_body = {"question": "Поздний вопрос", "point": POINT}
        later = await send(later_body, "later")
        before = (await client.get(detail_url)).json()
        assert before["history_version"] == revision
        replacement = {
            "question": "Уточнённый вопрос", "replace_message_id": original["id"],
            "history_version": revision, "expected_updated_at": before["updated_at"],
        }
        invalid = await client.post(
            route, json={"question": "Неполный запрос", "history_version": revision},
            headers=mutation_headers(client, csrf, "missing-target"),
        )
        assert invalid.status_code == 422
        stale_timestamp = {"history_version": revision, "expected_updated_at": before_append["updated_at"]}
        stale_replacement = await client.post(
            route, json={**replacement, **stale_timestamp},
            headers=mutation_headers(client, csrf, "stale-replacement"),
        )
        assert stale_replacement.status_code == 409
        stale_rollback = await client.post(
            f"{route}/{original['id']}/rollback", json=stale_timestamp,
            headers=mutation_headers(client, csrf),
        )
        assert stale_rollback.status_code == 409
        assert (await client.get(detail_url)).json()["messages"] == before["messages"]

        updated = await send(replacement, "replacement")
        assert updated["point"] is None
        assert updated["history_version"] == revision + 1
        assert _instruction_facts(model.requests[-1])["recent_history"] == [
            {"role": "user", "text": "Вопрос до редактирования"},
            {"role": "assistant", "text": "Ответ советника."},
        ]
        replay = await send(replacement, "replacement")
        assert replay == updated
        assert (await client.get(f"{detail_url}/runs/{later['run_id']}")).status_code == 404
        removed_retry = await client.post(route, json=later_body, headers=mutation_headers(client, csrf, "later"))
        assert removed_retry.status_code == 409

        after = (await client.get(detail_url)).json()
        assert [message["text"] for message in after["messages"]] == [
            "Вопрос до редактирования", "Ответ советника.", "Уточнённый вопрос", "Ответ советника.",
        ]
        rollback_url = f"{route}/{after['messages'][2]['id']}/rollback"
        payload = {"history_version": updated["history_version"], "expected_updated_at": after["updated_at"]}
        assert (await client.post(rollback_url, json=payload)).status_code == 403
        assert (await outsider.post(
            rollback_url, json=payload, headers=mutation_headers(outsider, outsider_csrf),
        )).status_code == 404
        assert (await client.post(
            rollback_url, json={**payload, "expected_updated_at": "2026-12-01T10:00:00"},
            headers=mutation_headers(client, csrf),
        )).status_code == 422
        stale = await client.post(
            rollback_url, json={**payload, "history_version": revision}, headers=mutation_headers(client, csrf),
        )
        assert stale.status_code == 409

        rolled_back = await client.post(rollback_url, json=payload, headers=mutation_headers(client, csrf))
        assert rolled_back.status_code == 200, rolled_back.text
        assert rolled_back.json()["history_version"] == revision + 2
        assert [message["id"] for message in rolled_back.json()["messages"]] == [
            message["id"] for message in after["messages"][:3]
        ]
        assert [run["id"] for run in rolled_back.json()["runs"]] == [prefix["run_id"]]
    finally:
        await client.aclose()
        await outsider.aclose()


@pytest.mark.asyncio
async def test_pre_stream_checks_and_owner_scoped_recovery(web_env, monkeypatch):
    """Invalid requests never start work; only the owner can recover a run."""
    owner, owner_csrf = await web_env.authenticated_client()
    outsider, outsider_csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(owner, owner_csrf)
        calls = 0

        async def completed_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            nonlocal calls
            calls += 1
            run = existing_run
            assert point is None and run.point is None
            completed = await web_env.app.state.chat_service.complete_run(
                owner_id, target_chat_id, run.id,
                result={"kind": "conversation", "answer": "Здравствуйте!", "point": None},
            )
            yield WorkflowEvent("completed", run.id, completed.result_snapshot)

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", completed_run)
        route = f"/api/chats/{chat_id}/messages"
        body = {"question": "Что посадить?", "point": POINT}
        unauthenticated = await web_env.client.post(
            route, json=body, headers={"Idempotency-Key": "unauth"},
        )
        assert unauthenticated.status_code == 401
        foreign = await outsider.post(
            route, json=body,
            headers=mutation_headers(outsider, outsider_csrf, "foreign"),
        )
        assert foreign.status_code == 404
        no_key = await owner.post(
            route, json=body, headers=mutation_headers(owner, owner_csrf),
        )
        assert no_key.status_code == 422
        no_csrf = await owner.post(
            route, json=body,
            headers={"Origin": str(owner.base_url).rstrip("/"), "Idempotency-Key": "no-csrf"},
        )
        assert no_csrf.status_code == 403
        outside = await owner.post(
            route, json={"question": "Что посадить?", "point": {"lat": 0, "lon": 0}},
            headers=mutation_headers(owner, owner_csrf, "outside"),
        )
        assert outside.status_code == 422
        blank = await owner.post(
            route, json={"question": "  ", "point": POINT},
            headers=mutation_headers(owner, owner_csrf, "blank"),
        )
        assert blank.status_code == 422
        assert calls == 0
        detail = await owner.get(f"/api/chats/{chat_id}")
        assert detail.json()["runs"] == []

        run_ids = []
        for _ in range(2):
            async with owner.stream(
                "POST", route, json={"question": "Привет"},
                headers=mutation_headers(owner, owner_csrf, "recover-me"),
            ) as response:
                assert response.status_code == 200
                reader = SseReader(response)
                kind, started = await reader.event()
                assert kind == "started" and started["point"] is None
                kind, completed = await reader.event()
                assert kind == "completed"
                assert completed["result"]["kind"] == "conversation"
                run_ids.append(started["run_id"])
        run_id = run_ids[0]
        assert run_ids == [run_id, run_id] and calls == 1
        own_status = await owner.get(f"/api/chats/{chat_id}/runs/{run_id}")
        assert own_status.status_code == 200
        assert own_status.json()["status"] == "completed"
        assert own_status.json()["point"] is None
        assert own_status.json()["result_snapshot"]["result"]["answer"] == "Здравствуйте!"
        assert own_status.json()["idempotency_key"] == "recover-me"
        assert (await outsider.get(f"/api/chats/{chat_id}/runs/{run_id}")).status_code == 404
        assert (await web_env.client.get(f"/api/chats/{chat_id}/runs/{run_id}")).status_code == 401
    finally:
        await owner.aclose()
        await outsider.aclose()


@pytest.mark.asyncio
async def test_active_run_rejects_new_key_and_key_cannot_change_payload(web_env, monkeypatch):
    """A chat has one active run and a key identifies exactly one request."""
    client, csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        release = asyncio.Event()

        async def blocked_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            run = existing_run
            yield WorkflowEvent("started", run.id, {"point": run.point.model_dump()})
            await release.wait()
            completed = await web_env.app.state.chat_service.complete_run(
                owner_id, target_chat_id, run.id,
                result={"answer": "Готово"},
            )
            yield WorkflowEvent("completed", run.id, completed.result_snapshot)

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", blocked_run)
        route = f"/api/chats/{chat_id}/messages"
        body = {"question": "Первый вопрос", "point": POINT}
        async with client.stream(
            "POST", route, json=body,
            headers=mutation_headers(client, csrf, "key-one"),
        ) as response:
            reader = SseReader(response)
            _, started = await reader.event()
            changed = await client.post(
                route, json={"question": "Другой вопрос", "point": POINT},
                headers=mutation_headers(client, csrf, "key-one"),
            )
            assert changed.status_code == 409
            new_key = await client.post(
                route, json=body,
                headers=mutation_headers(client, csrf, "key-two"),
            )
            assert new_key.status_code == 409
            detail = await client.get(f"/api/chats/{chat_id}")
            assert len(detail.json()["runs"]) == 1
            assert detail.json()["runs"][0]["id"] == started["run_id"]
            release.set()
    finally:
        if "release" in locals():
            release.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_run_error_is_streamed_and_saved(web_env, monkeypatch):
    """Fatal workflow errors leave a recoverable failed run."""
    client, csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)

        async def failed_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            run = existing_run
            yield WorkflowEvent("started", run.id, {"point": run.point.model_dump()})
            await web_env.app.state.chat_service.fail_run(owner_id, target_chat_id, run.id)
            yield WorkflowEvent("run_error", run.id, {"reason": "scripted_failure"})

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", failed_run)
        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages",
            json={"question": "Что посадить?", "point": POINT},
            headers=mutation_headers(client, csrf, "failure-key"),
        ) as response:
            assert response.status_code == 200
            reader = SseReader(response)
            _, started = await reader.event()
            terminal_kind, terminal = await reader.event()
            assert terminal_kind == "run_error"
            assert terminal["run_id"] == started["run_id"]
            assert terminal["reason"] == "scripted_failure"
        failed = await client.get(f"/api/chats/{chat_id}/runs/{started['run_id']}")
        assert failed.status_code == 200
        assert failed.json()["status"] == "failed"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_workflow_without_terminal_event_reports_failed_reason(web_env, monkeypatch):
    """An exhausted workflow reports why it failed, matching the saved status."""
    client, csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)

        async def unfinished_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            yield WorkflowEvent("started", existing_run.id, {"point": existing_run.point.model_dump()})

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", unfinished_run)
        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages",
            json={"question": "Что посадить?", "point": POINT},
            headers=mutation_headers(client, csrf, "unfinished-workflow"),
        ) as response:
            assert response.status_code == 200
            reader = SseReader(response)
            _, started = await reader.event()
            kind, terminal = await reader.event()
            assert kind == "run_error"
            assert terminal["run_id"] == started["run_id"]
            assert terminal["reason"] == "workflow_ended_without_terminal_event"

        persisted = await client.get(f"/api/chats/{chat_id}/runs/{started['run_id']}")
        assert persisted.status_code == 200
        assert persisted.json()["status"] == "failed"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_restart_expires_stale_run_and_frees_chat(web_env, monkeypatch):
    """A new app instance marks orphaned work terminal before taking requests."""
    client, csrf = await web_env.authenticated_client()
    try:
        chat_id = await web_env.create_chat(client, csrf)
        stale_id = uuid4()
        pool = await web_env.database.pool()
        async with pool.acquire() as connection:
            await connection.execute(
                "INSERT INTO chat_runs "
                "(id, chat_id, question, original_lat, original_lon, status, "
                "idempotency_key, updated_at) "
                "VALUES ($1, $2, 'Interrupted question', $3, $4, 'pending', "
                "'stale-request', now() - interval '1 day')",
                stale_id, UUID(chat_id), POINT["lat"], POINT["lon"],
            )

        restarted = create_app(database_url=web_env.database.database_url, connection_timeout=10)
        async with restarted.router.lifespan_context(restarted):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=restarted),
                base_url=str(client.base_url), cookies=client.cookies,
            ) as recovered_client:
                recovered = await recovered_client.get(
                    f"/api/chats/{chat_id}/runs/{stale_id}"
                )
                assert recovered.status_code == 200, recovered.text
                assert recovered.json()["status"] == "failed"
                assert recovered.json()["idempotency_key"] == "stale-request"

        async def completed_run(owner_id, target_chat_id, question, point=None, *, existing_run=None):
            run = existing_run
            yield WorkflowEvent("started", run.id, {"point": run.point.model_dump()})
            completed = await web_env.app.state.chat_service.complete_run(
                owner_id, target_chat_id, run.id,
                result={"answer": "Новый ответ"},
            )
            yield WorkflowEvent("completed", run.id, completed.result_snapshot)

        monkeypatch.setattr(web_env.app.state.agent_workflow, "run", completed_run)
        async with client.stream(
            "POST", f"/api/chats/{chat_id}/messages",
            json={"question": "Новый вопрос", "point": POINT},
            headers=mutation_headers(client, csrf, "after-restart"),
        ) as response:
            assert response.status_code == 200
            reader = SseReader(response)
            _, started = await reader.event()
            terminal_kind, _ = await reader.event()
            assert terminal_kind == "completed"
            assert started["run_id"] != str(stale_id)
    finally:
        await client.aclose()
