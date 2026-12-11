"""Conversation lifecycle and ADK-backed message history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from google.adk.events import Event
from google.adk.sessions import DatabaseSessionService, Session

from app.chats.repository import (
    Chat, ChatNotFound, ChatRepository, ChatRun, RunConflict, event_run_id, event_text,
    rolled_back_message_ids,
)
from app.db import Database
from app.geo import Point, validate_region


@dataclass(frozen=True)
class ChatMessage:
    role: str
    text: str
    run_id: str | None = None
    id: str | None = None


@dataclass(frozen=True, kw_only=True)
class CropMessage(ChatMessage):
    recommendation_ids: list[str]
    care_advice: dict[str, str] | None
    point: dict | None


@dataclass(frozen=True)
class ChatDetail(Chat):
    messages: tuple[ChatMessage, ...]
    runs: tuple[ChatRun, ...]


def _adk_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://") :]
    if database_url.startswith("postgres://"):
        return "postgresql+asyncpg://" + database_url[len("postgres://") :]
    raise ValueError("ADK sessions require a PostgreSQL database URL")


class _ChatSessionService(DatabaseSessionService):
    def __init__(self, database_url: str, repository: ChatRepository):
        super().__init__(database_url)
        self._repository = repository

    async def append_event(self, session: Session, event: Event) -> Event:
        state = event.actions.state_delta or {}
        chat_id, run_id = state.get("temp:chat_id"), state.get("temp:run_id")
        if event.author == "user" and chat_id and run_id:
            # ADK loaded the session before calling append_event. If a rewind
            # already deleted this run, it cannot write using the new history.
            # If it rewinds after this check, ADK rejects the old session marker.
            run = await self._repository.get_run(UUID(session.user_id), UUID(chat_id), UUID(run_id))
            if run.status not in {"pending", "running"}:
                raise RunConflict("chat run is no longer active")
        return await super().append_event(session, event)


def _visible_messages(
    session: Session, completed_runs: Mapping[str, dict | None], recent_runs: list[ChatRun]
) -> tuple[ChatMessage, ...]:
    messages = []
    rolled_back = rolled_back_message_ids(session)
    for event in session.events:
        text = event_text(event)
        if not text:
            continue
        if event.author == "user":
            messages.append(ChatMessage(
                role="user", text=text, id=event.id,
                run_id=None if event.id in rolled_back else event_run_id(event),
            ))
        elif event.content.role == "model" and event.is_final_response():
            metadata = event.custom_metadata or {}
            run_id = metadata.get("chat_run_id")
            run_id = str(run_id) if run_id is not None else None
            if "chat_run_id" in metadata and run_id not in completed_runs:
                continue
            crops = completed_runs.get(run_id) if run_id else None
            if crops and crops["recommendation_ids"]:
                messages.append(CropMessage(role="assistant", text=text, run_id=run_id, id=event.id, **crops))
            else:
                messages.append(ChatMessage(role="assistant", text=text, run_id=run_id, id=event.id))
    # Older ADK replies may lack a run ID even when the matching card is visible in the chat.
    linked = {message.run_id for message in messages if message.role == "assistant" and message.run_id}
    unmatched = [run for run in reversed(recent_runs)
                 if str(run.id) in completed_runs and str(run.id) not in linked and run.result_snapshot]
    for index, message in enumerate(messages):
        if message.role != "assistant" or message.run_id or not unmatched:
            continue
        previous = messages[index - 1] if index else None
        for run in unmatched:
            if (run.result_snapshot["result"].get("answer") == message.text
                    and (not previous or previous.role != "user" or previous.text == run.question)):
                messages[index] = ChatMessage(
                    role="assistant", text=message.text, run_id=str(run.id), id=message.id,
                )
                unmatched.remove(run)
                break
    return tuple(messages)


class ChatService:
    adk_app_name = "agronomic_advisor"

    def __init__(self, database: Database):
        self._adk_database_url = database.database_url
        self._adk_sessions: DatabaseSessionService | None = None
        self.repository = ChatRepository(database, self.adk_app_name, self._get_adk_session)

    @property
    def adk_sessions(self) -> DatabaseSessionService:
        if self._adk_sessions is None:
            self._adk_sessions = _ChatSessionService(_adk_url(self._adk_database_url), self.repository)
        return self._adk_sessions

    async def close(self) -> None:
        if self._adk_sessions is not None:
            await self._adk_sessions.db_engine.dispose()
            self._adk_sessions = None

    async def create_chat(self, owner_id: UUID) -> Chat:
        chat_id = uuid4()
        adk_session_id = str(chat_id)
        await self.adk_sessions.create_session(
            app_name=self.adk_app_name,
            user_id=str(owner_id),
            session_id=adk_session_id,
        )
        try:
            return await self.repository.create_chat(owner_id, chat_id, adk_session_id)
        except BaseException:
            await self.adk_sessions.delete_session(
                app_name=self.adk_app_name,
                user_id=str(owner_id),
                session_id=adk_session_id,
            )
            raise

    async def list_chats(self, owner_id: UUID) -> list[Chat]:
        return await self.repository.list_chats(owner_id)

    async def _get_adk_session(self, chat: Chat) -> Session | None:
        return await self.adk_sessions.get_session(
            app_name=self.adk_app_name,
            user_id=str(chat.owner_id),
            session_id=chat.adk_session_id,
        )

    async def get_chat(self, owner_id: UUID, chat_id: UUID) -> ChatDetail:
        chat = await self.repository.get_chat(owner_id, chat_id)
        while True:
            session = await self._get_adk_session(chat)
            if session is None:
                raise RuntimeError("chat has no ADK session")
            runs = await self.repository.list_runs(owner_id, chat_id)
            completed_runs = await self.repository.completed_message_runs(
                owner_id, chat_id, [run.id for run in runs if run.status == "completed"],
            )
            # ADK and app reads use different connections. Retry if a turn or
            # rewind changed the stored chat while assembling this response.
            current = await self.repository.get_chat(owner_id, chat_id)
            if (current.history_version == chat.history_version
                    and current.updated_at == chat.updated_at):
                return ChatDetail(
                    id=chat.id,
                    owner_id=chat.owner_id,
                    adk_session_id=chat.adk_session_id,
                    point=chat.point,
                    created_at=chat.created_at,
                    updated_at=chat.updated_at,
                    history_version=chat.history_version,
                    messages=_visible_messages(session, completed_runs, runs),
                    runs=tuple(runs),
                )
            chat = current

    async def rollback_history(
        self, owner_id: UUID, chat_id: UUID, message_id: str, history_version: int,
        *, expected_updated_at: datetime | None = None,
    ) -> ChatDetail:
        await self.repository.rollback_history(
            owner_id, chat_id, message_id, history_version, expected_updated_at=expected_updated_at,
        )
        return await self.get_chat(owner_id, chat_id)

    async def begin_run(
        self,
        owner_id: UUID,
        chat_id: UUID,
        question: str,
        point: Point | None = None,
    ) -> ChatRun:
        question = question.strip()
        if not question:
            raise ValueError("question must not be blank")
        if point is not None:
            validate_region(point)
        return await self.repository.begin_run(owner_id, chat_id, question, point)

    async def claim_run(
        self,
        owner_id: UUID,
        chat_id: UUID,
        question: str,
        point: Point | None,
        idempotency_key: str,
        *,
        replace_message_id: str | None = None,
        history_version: int | None = None,
        expected_updated_at: datetime | None = None,
    ) -> tuple[ChatRun, bool]:
        question = question.strip()
        if not question:
            raise ValueError("question must not be blank")
        if not idempotency_key.strip():
            raise ValueError("idempotency key must not be blank")
        if (replace_message_id is None) != (history_version is None):
            raise ValueError("replacement message and history version are both required")
        if point is not None:
            validate_region(point)
        return await self.repository.claim_run(
            owner_id, chat_id, question, point, idempotency_key,
            replace_message_id=replace_message_id, history_version=history_version,
            expected_updated_at=expected_updated_at,
        )

    async def expire_stale_runs(self, max_age_seconds: int = 300) -> int:
        return await self.repository.expire_stale_runs(max_age_seconds)

    async def complete_run(
        self,
        owner_id: UUID,
        chat_id: UUID,
        run_id: UUID,
        *,
        result: Any,
    ) -> ChatRun:
        snapshot = {"result": jsonable_encoder(result)}
        return await self.repository.complete_run(owner_id, chat_id, run_id, snapshot)

    async def save_run_progress(
        self,
        owner_id: UUID,
        chat_id: UUID,
        run_id: UUID,
        *,
        result: Any,
    ) -> ChatRun:
        snapshot = {"result": jsonable_encoder(result)}
        return await self.repository.save_run_progress(owner_id, chat_id, run_id, snapshot)

    async def fail_run(
        self, owner_id: UUID, chat_id: UUID, run_id: UUID
    ) -> ChatRun:
        return await self.repository.fail_run(owner_id, chat_id, run_id)

    async def cancel_run(
        self, owner_id: UUID, chat_id: UUID, run_id: UUID
    ) -> ChatRun:
        return await self.repository.cancel_run(owner_id, chat_id, run_id)

    async def get_run(self, owner_id: UUID, chat_id: UUID, run_id: UUID) -> ChatRun:
        return await self.repository.get_run(owner_id, chat_id, run_id)
