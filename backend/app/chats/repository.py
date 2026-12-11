"""PostgreSQL persistence for chats and immutable run locations."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import UUID, uuid4

import asyncpg
from google.adk.events import Event
from google.adk.sessions import Session

from app.db import Database
from app.geo import Point


class ChatNotFound(LookupError):
    """The chat or run does not belong to the requested user."""


class RunConflict(RuntimeError):
    """A request key was reused for different content or a chat is busy."""


@dataclass(frozen=True)
class Chat:
    id: UUID
    owner_id: UUID
    adk_session_id: str
    point: Point | None
    created_at: datetime
    updated_at: datetime
    history_version: int = field(default=0, kw_only=True)


@dataclass(frozen=True)
class ChatRun:
    id: UUID
    chat_id: UUID
    question: str
    idempotency_key: str | None
    point: Point | None
    status: str
    result_snapshot: dict | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    history_version: int = 0
    replace_message_id: str | None = None


_ROLLBACK_POINTS = "agronom_history_points"


def event_text(event: Event) -> str:
    parts = event.content.parts if event.content else None
    return "\n".join(part.text for part in parts or () if part.text and not part.thought)


def event_run_id(event: Event) -> str | None:
    run_id = (event.custom_metadata or {}).get("chat_run_id")
    if run_id is None and event.author == "user":
        run_id = (event.actions.state_delta or {}).get("temp:run_id")
    return str(run_id) if run_id is not None else None


def rolled_back_message_ids(session: Session) -> set[str]:
    return set(session.state.get(_ROLLBACK_POINTS, {}))


def _point_from_coords(lat: float | None, lon: float | None) -> Point | None:
    if lat is None or lon is None:
        return None
    return Point(lat=lat, lon=lon)


def _chat_from_row(row: asyncpg.Record) -> Chat:
    return Chat(
        id=row["id"],
        owner_id=row["owner_id"],
        adk_session_id=row["adk_session_id"],
        point=_point_from_coords(row["current_lat"], row["current_lon"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        history_version=row["history_version"],
    )


def _run_from_row(row: asyncpg.Record) -> ChatRun:
    snapshot = row["result_snapshot"]
    if isinstance(snapshot, str):
        snapshot = json.loads(snapshot)
    return ChatRun(
        id=row["id"],
        chat_id=row["chat_id"],
        question=row["question"],
        idempotency_key=row["idempotency_key"],
        point=_point_from_coords(row["original_lat"], row["original_lon"]),
        status=row["status"],
        result_snapshot=snapshot,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        finished_at=row["finished_at"],
        history_version=row["history_version"],
        replace_message_id=row["replace_message_id"],
    )


class ChatRepository:
    def __init__(
        self, database: Database, app_name: str,
        load_session: Callable[[Chat], Awaitable[Session | None]],
    ):
        self.database = database
        self._app_name = app_name
        self._load_session = load_session

    async def create_chat(self, owner_id: UUID, chat_id: UUID, adk_session_id: str) -> Chat:
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "INSERT INTO chats (id, owner_id, adk_session_id) VALUES ($1, $2, $3) "
                "RETURNING *",
                chat_id,
                owner_id,
                adk_session_id,
            )
        return _chat_from_row(row)

    async def list_chats(self, owner_id: UUID) -> list[Chat]:
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            rows = await connection.fetch(
                "SELECT * FROM chats WHERE owner_id = $1 ORDER BY updated_at DESC, id DESC",
                owner_id,
            )
        return [_chat_from_row(row) for row in rows]

    async def get_chat(self, owner_id: UUID, chat_id: UUID) -> Chat:
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "SELECT * FROM chats WHERE id = $1 AND owner_id = $2",
                chat_id,
                owner_id,
            )
        if row is None:
            raise ChatNotFound("chat not found")
        return _chat_from_row(row)

    async def begin_run(
        self, owner_id: UUID, chat_id: UUID, question: str, point: Point | None
    ) -> ChatRun:
        run, _ = await self.claim_run(owner_id, chat_id, question, point, None)
        return run

    async def claim_run(
        self,
        owner_id: UUID,
        chat_id: UUID,
        question: str,
        point: Point | None,
        idempotency_key: str | None,
        *,
        stale_after_seconds: int = 300,
        replace_message_id: str | None = None,
        history_version: int | None = None,
        expected_updated_at: datetime | None = None,
    ) -> tuple[ChatRun, bool]:
        """Claim the sole active slot after locking the chat row."""
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            async with connection.transaction():
                chat = await self._lock_chat(connection, owner_id, chat_id)
                effective_point = point or chat.point
                await connection.execute(
                    "UPDATE chat_runs SET status = 'failed', updated_at = now(), "
                    "finished_at = now() WHERE chat_id = $1 "
                    "AND status IN ('pending', 'running') "
                    "AND updated_at <= now() - make_interval(secs => $2)",
                    chat_id,
                    stale_after_seconds,
                )
                if idempotency_key is not None:
                    existing = await connection.fetchrow(
                        "SELECT * FROM chat_runs WHERE chat_id = $1 "
                        "AND idempotency_key = $2",
                        chat_id,
                        idempotency_key,
                    )
                    if existing is not None:
                        run = _run_from_row(existing)
                        # A location-free request can be retried after the first
                        # selection. Its original turn had no coordinates to inherit.
                        if replace_message_id is not None:
                            same_request = (run.replace_message_id == replace_message_id
                                            and history_version == run.history_version - 1)
                        else:
                            requested_point = point if run.point is None else effective_point
                            same_request = run.replace_message_id is None and run.point == requested_point
                        if run.question != question or not same_request:
                            raise RunConflict("idempotency key belongs to another request")
                        if replace_message_id is not None and run.history_version != chat.history_version:
                            raise RunConflict("chat history has changed")
                        return run, False
                    if await connection.fetchval(
                        "SELECT EXISTS (SELECT 1 FROM chat_removed_requests "
                        "WHERE chat_id = $1 AND idempotency_key = $2)", chat_id, idempotency_key,
                    ):
                        raise RunConflict("request was removed from chat history")
                await self._require_inactive(connection, chat_id)
                version = chat.history_version
                if replace_message_id is not None:
                    effective_point = await self._truncate_history(
                        connection, chat, replace_message_id, history_version,
                        expected_updated_at, keep_target=False,
                    )
                    version += 1
                await self._update_chat(connection, chat_id, effective_point, version)
                row = await connection.fetchrow(
                    "INSERT INTO chat_runs "
                    "(id, chat_id, question, original_lat, original_lon, status, idempotency_key, "
                    "history_version, replace_message_id) "
                    "VALUES ($1, $2, $3, $4, $5, 'pending', $6, $7, $8) RETURNING *",
                    uuid4(),
                    chat_id,
                    question,
                    effective_point.lat if effective_point else None,
                    effective_point.lon if effective_point else None,
                    idempotency_key,
                    version,
                    replace_message_id,
                )
        return _run_from_row(row), True

    @staticmethod
    async def _lock_chat(connection: asyncpg.Connection, owner_id: UUID, chat_id: UUID) -> Chat:
        row = await connection.fetchrow(
            "SELECT * FROM chats WHERE id = $1 AND owner_id = $2 FOR UPDATE", chat_id, owner_id,
        )
        if row is None:
            raise ChatNotFound("chat not found")
        return _chat_from_row(row)

    @staticmethod
    async def _require_inactive(connection: asyncpg.Connection, chat_id: UUID) -> None:
        if await connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM chat_runs WHERE chat_id = $1 "
            "AND status IN ('pending', 'running'))", chat_id,
        ):
            raise RunConflict("chat already has an active run")

    @staticmethod
    async def _update_chat(
        connection: asyncpg.Connection, chat_id: UUID, point: Point | None, version: int,
    ) -> None:
        await connection.execute(
            "UPDATE chats SET current_lat = $1, current_lon = $2, "
            "history_version = $3, updated_at = clock_timestamp() WHERE id = $4",
            point.lat if point else None, point.lon if point else None, version, chat_id,
        )

    async def rollback_history(
        self, owner_id: UUID, chat_id: UUID, message_id: str, history_version: int,
        *, expected_updated_at: datetime | None = None,
    ) -> None:
        pool = await self.database.pool()
        async with pool.acquire() as connection, connection.transaction():
            chat = await self._lock_chat(connection, owner_id, chat_id)
            await self._require_inactive(connection, chat_id)
            point = await self._truncate_history(
                connection, chat, message_id, history_version, expected_updated_at, keep_target=True,
            )
            await self._update_chat(connection, chat_id, point, chat.history_version + 1)

    async def _truncate_history(
        self, connection: asyncpg.Connection, chat: Chat, message_id: str,
        expected_version: int | None, expected_updated_at: datetime | None, *, keep_target: bool,
    ) -> Point | None:
        if expected_version != chat.history_version or (
            expected_updated_at is not None and expected_updated_at != chat.updated_at
        ):
            raise RunConflict("chat history has changed")
        # Serialize with ADK's event writes as well as new app requests.
        session_key = (self._app_name, str(chat.owner_id), chat.adk_session_id)
        locked_session = await connection.fetchval(
            "SELECT id FROM sessions WHERE app_name = $1 AND user_id = $2 AND id = $3 FOR UPDATE",
            *session_key,
        )
        if locked_session is None:
            raise ChatNotFound("chat not found")
        # Read after taking ADK's row lock to use its own chronological ordering
        # and decoding for both old and current event storage formats.
        session = await self._load_session(chat)
        if session is None:
            raise ChatNotFound("chat not found")
        target_index = next((index for index, event in enumerate(session.events)
                             if event.id == message_id and event.author == "user" and event_text(event)), None)
        if target_index is None:
            raise ChatNotFound("message not found")

        prefix = session.events[:target_index]
        target = session.events[target_index]
        suffix = session.events[target_index:]
        anchors = session.state.get(_ROLLBACK_POINTS, {})
        runs = await connection.fetch(
            "SELECT id, question, original_lat, original_lon, created_at, finished_at "
            "FROM chat_runs WHERE chat_id = $1 ORDER BY created_at, id", chat.id,
        )
        point, removed_runs = self._history_boundary(prefix, target, suffix, anchors, runs)
        retained = session.events[:target_index + int(keep_target)]
        removed = session.events[len(retained):]
        preserved_points = {event.id: anchors[event.id] for event in retained if event.id in anchors}
        if keep_target:
            preserved_points[message_id] = point.model_dump() if point is not None else None

        await connection.execute(
            "DELETE FROM events WHERE app_name = $1 AND user_id = $2 AND session_id = $3 "
            "AND id = ANY($4::text[])", *session_key, [event.id for event in removed],
        )
        await connection.execute(
            "UPDATE sessions SET state = jsonb_set(state, ARRAY[$4::text], $5::jsonb), "
            "update_time = GREATEST(update_time + interval '1 microsecond', timezone('UTC', clock_timestamp())) "
            "WHERE app_name = $1 AND user_id = $2 AND id = $3",
            *session_key, _ROLLBACK_POINTS, json.dumps(preserved_points),
        )
        await connection.execute(
            "WITH removed AS (DELETE FROM chat_runs WHERE chat_id = $1 AND id = ANY($2::uuid[]) "
            "RETURNING chat_id, idempotency_key) "
            "INSERT INTO chat_removed_requests (chat_id, idempotency_key) "
            "SELECT chat_id, idempotency_key FROM removed WHERE idempotency_key IS NOT NULL",
            chat.id, removed_runs,
        )
        return point

    @staticmethod
    def _history_boundary(
        prefix: list[Event], target: Event, suffix: list[Event],
        anchors: dict, runs: list[asyncpg.Record],
    ) -> tuple[Point | None, list[UUID]]:
        earlier_ids = {event_run_id(event) for event in prefix}
        later_ids = {event_run_id(event) for event in suffix}
        by_id = {str(run["id"]): run for run in runs}
        target_at = datetime.fromtimestamp(target.timestamp, timezone.utc)
        target_run = by_id.get(event_run_id(target))
        if target.id not in anchors and target_run is None:
            # Legacy user events may lack a run tag. Their own invocation or
            # the request active when they were written identifies the run.
            target_run = next((by_id[tag] for event in suffix
                               if event.invocation_id == target.invocation_id
                               and (tag := event_run_id(event)) in by_id), None)
            if target_run is None:
                target_run = next((run for run in reversed(runs)
                                   if str(run["id"]) not in earlier_ids | later_ids
                                   and run["question"] == event_text(target)
                                   and run["created_at"] <= target_at
                                   and (run["finished_at"] is None or target_at <= run["finished_at"])), None)

        if target.id in anchors:
            original = anchors[target.id]
            point = Point.model_validate(original) if original is not None else None
        else:
            location_run = target_run or next((run for run in reversed(runs)
                                               if run["created_at"] <= target_at), None)
            point = _point_from_coords(location_run["original_lat"], location_run["original_lon"]) if location_run else None

        boundary = target_run["created_at"] if target_run is not None else target_at
        removed = [run["id"] for run in runs if str(run["id"]) not in earlier_ids
                   and (run["created_at"] >= boundary or str(run["id"]) in later_ids)]
        return point, removed

    async def expire_stale_runs(self, max_age_seconds: int) -> int:
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            return await connection.fetchval(
                "WITH expired AS ("
                "UPDATE chat_runs SET status = 'failed', updated_at = now(), "
                "finished_at = now() WHERE status IN ('pending', 'running') "
                "AND updated_at <= now() - make_interval(secs => $1) "
                "RETURNING id) SELECT count(*) FROM expired",
                max_age_seconds,
            )

    async def complete_run(
        self, owner_id: UUID, chat_id: UUID, run_id: UUID, snapshot: dict
    ) -> ChatRun:
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            async with connection.transaction():
                row = await connection.fetchrow(
                    "UPDATE chat_runs AS run SET status = 'completed', "
                    "result_snapshot = $1::jsonb, updated_at = now(), finished_at = now() "
                    "FROM chats AS chat "
                    "WHERE run.id = $2 AND run.chat_id = $3 AND chat.id = run.chat_id "
                    "AND chat.owner_id = $4 AND run.status IN ('pending', 'running') "
                    "RETURNING run.*",
                    json.dumps(snapshot, ensure_ascii=False),
                    run_id,
                    chat_id,
                    owner_id,
                )
                if row is not None:
                    await connection.execute(
                        "UPDATE chats SET updated_at = now() WHERE id = $1", chat_id
                    )
        if row is None:
            raise ChatNotFound("active run not found")
        return _run_from_row(row)

    async def save_run_progress(
        self, owner_id: UUID, chat_id: UUID, run_id: UUID, snapshot: dict
    ) -> ChatRun:
        """Keep numeric cards recoverable while the model is still working."""
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "UPDATE chat_runs AS run SET status = 'running', "
                "result_snapshot = $1::jsonb, updated_at = now() "
                "FROM chats AS chat "
                "WHERE run.id = $2 AND run.chat_id = $3 AND chat.id = run.chat_id "
                "AND chat.owner_id = $4 AND run.status IN ('pending', 'running') "
                "RETURNING run.*",
                json.dumps(snapshot, ensure_ascii=False), run_id, chat_id, owner_id,
            )
        if row is None:
            raise ChatNotFound("active run not found")
        return _run_from_row(row)

    async def fail_run(self, owner_id: UUID, chat_id: UUID, run_id: UUID) -> ChatRun:
        """Terminalize a fatal workflow error without discarding partial data."""
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "UPDATE chat_runs AS run SET status = 'failed', "
                "updated_at = now(), finished_at = now() "
                "FROM chats AS chat "
                "WHERE run.id = $1 AND run.chat_id = $2 AND chat.id = run.chat_id "
                "AND chat.owner_id = $3 AND run.status IN ('pending', 'running') "
                "RETURNING run.*",
                run_id, chat_id, owner_id,
            )
        if row is None:
            raise ChatNotFound("active run not found")
        return _run_from_row(row)

    async def cancel_run(self, owner_id: UUID, chat_id: UUID, run_id: UUID) -> ChatRun:
        """Record cancellation while retaining a comparison already saved."""
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "UPDATE chat_runs AS run SET status = 'cancelled', "
                "updated_at = now(), finished_at = now() "
                "FROM chats AS chat "
                "WHERE run.id = $1 AND run.chat_id = $2 AND chat.id = run.chat_id "
                "AND chat.owner_id = $3 AND run.status IN ('pending', 'running') "
                "RETURNING run.*",
                run_id, chat_id, owner_id,
            )
        if row is None:
            raise ChatNotFound("active run not found")
        return _run_from_row(row)

    async def get_run(self, owner_id: UUID, chat_id: UUID, run_id: UUID) -> ChatRun:
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "SELECT run.* FROM chat_runs AS run "
                "JOIN chats AS chat ON chat.id = run.chat_id "
                "WHERE run.id = $1 AND run.chat_id = $2 AND chat.owner_id = $3",
                run_id,
                chat_id,
                owner_id,
            )
        if row is None:
            raise ChatNotFound("run not found")
        return _run_from_row(row)

    async def list_runs(self, owner_id: UUID, chat_id: UUID) -> list[ChatRun]:
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            rows = await connection.fetch(
                "SELECT run.* FROM chat_runs AS run "
                "JOIN chats AS chat ON chat.id = run.chat_id "
                "WHERE run.chat_id = $1 AND chat.owner_id = $2 "
                "ORDER BY run.created_at DESC, run.id DESC LIMIT 20",
                chat_id,
                owner_id,
            )
        return [_run_from_row(row) for row in rows]

    async def completed_message_runs(
        self, owner_id: UUID, chat_id: UUID, recent_completed_ids: list[UUID],
    ) -> dict[str, dict | None]:
        """Identify visible replies and recover card data beyond the recent runs page."""
        pool = await self.database.pool()
        async with pool.acquire() as connection:
            rows = await connection.fetch(
                "SELECT run.id, CASE WHEN NOT (run.id = ANY($3::uuid[])) "
                "AND run.result_snapshot#>'{result,recommendation_ids}' IS NOT NULL "
                "THEN jsonb_build_object("
                "'recommendation_ids', run.result_snapshot#>'{result,recommendation_ids}', "
                "'care_advice', run.result_snapshot#>'{result,care_advice}', "
                "'point', CASE WHEN run.original_lat IS NOT NULL THEN "
                "jsonb_build_object('lat', run.original_lat, 'lon', run.original_lon) END) END AS crops "
                "FROM chat_runs AS run "
                "JOIN chats AS chat ON chat.id = run.chat_id "
                "WHERE run.chat_id = $1 AND chat.owner_id = $2 AND run.status = 'completed'",
                chat_id, owner_id, recent_completed_ids,
            )
        return {str(row["id"]): json.loads(row["crops"]) if row["crops"] else None for row in rows}
