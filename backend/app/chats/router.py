"""Authenticated chat endpoints and live, recoverable workflow progress."""

import asyncio
import logging
from contextlib import aclosing
from time import monotonic
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.agent.events import WorkflowEvent, sse_frame
from app.auth import AuthUser, current_user, require_csrf
from app.chats.repository import ChatNotFound, ChatRun, RunConflict
from app.chats.service import ChatService
from app.geo import Point


router = APIRouter(prefix="/api/chats", tags=["chats"])
logger = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 10.0
REPLAY_POLL_SECONDS = 0.25
HEARTBEAT_FRAME = b": heartbeat\n\n"
_cleanup_tasks: set[asyncio.Task] = set()


class MessagePayload(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    point: Point | None = None
    replace_message_id: str | None = Field(default=None, min_length=1, max_length=255)
    history_version: int | None = Field(default=None, strict=True, ge=0)
    expected_updated_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def require_replacement_version(self) -> Self:
        fields = (self.replace_message_id, self.history_version, self.expected_updated_at)
        if any(value is None for value in fields) and any(value is not None for value in fields):
            raise ValueError("replace_message_id, history_version and expected_updated_at must be supplied together")
        return self


class RollbackPayload(BaseModel):
    history_version: int = Field(strict=True, ge=0)
    expected_updated_at: AwareDatetime


def _chat_service(request: Request) -> ChatService:
    return request.app.state.chat_service


def _started(run: ChatRun) -> WorkflowEvent:
    data = {"point": jsonable_encoder(run.point)}
    if run.replace_message_id is not None:
        data["history_version"] = run.history_version
    return WorkflowEvent("started", run.id, data)


async def _cancel_active_run(
    service: ChatService, owner_id: UUID, chat_id: UUID, run_id: UUID
) -> None:
    try:
        current = await service.get_run(owner_id, chat_id, run_id)
        if current.status in {"pending", "running"}:
            await service.cancel_run(owner_id, chat_id, run_id)
    except ChatNotFound:
        pass
    except Exception:
        logger.exception("could not terminalize disconnected chat run")


async def _finish_cleanup(coro) -> None:
    cleanup = _start_cleanup(coro)
    try:
        await asyncio.shield(cleanup)
    except asyncio.CancelledError:
        # Starlette's response task may already be cancelled. The cleanup task
        # continues independently and releases the database slot.
        pass


def _start_cleanup(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _cleanup_tasks.add(task)
    task.add_done_callback(_cleanup_tasks.discard)
    return task


async def _cancel_claim_when_ready(
    claim_task: asyncio.Task, service: ChatService, owner_id: UUID, chat_id: UUID
) -> None:
    try:
        run, created = await claim_task
    except (Exception, asyncio.CancelledError):
        return
    if created:
        await _cancel_active_run(service, owner_id, chat_id, run.id)


class _RunShutdown:
    """Stop the producer once, then release its database slot."""

    def __init__(
        self, service: ChatService, owner_id: UUID, chat_id: UUID, run_id: UUID,
        created: bool,
    ) -> None:
        self.service = service
        self.owner_id = owner_id
        self.chat_id = chat_id
        self.run_id = run_id
        self.created = created
        self.producer: asyncio.Task | None = None
        self._task: asyncio.Task | None = None

    async def _stop_and_release(self) -> None:
        if self.producer is not None and not self.producer.done():
            self.producer.cancel()
        if self.producer is not None:
            await asyncio.gather(self.producer, return_exceptions=True)
        if self.created:
            await _cancel_active_run(
                self.service, self.owner_id, self.chat_id, self.run_id
            )

    async def wait(self) -> None:
        if self._task is None:
            self._task = _start_cleanup(self._stop_and_release())
        try:
            await asyncio.shield(self._task)
        except asyncio.CancelledError:
            # The same shutdown task remains active after the response is cancelled.
            pass


class ClaimedRunResponse(StreamingResponse):
    """Release a committed claim even if headers fail before body iteration."""

    def __init__(
        self,
        *args,
        shutdown: _RunShutdown,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._shutdown = shutdown

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            async def close_stream_and_release() -> None:
                try:
                    close = getattr(self.body_iterator, "aclose", None)
                    if close is not None:
                        await close()
                except Exception:
                    logger.exception("could not close chat event stream")
                await self._shutdown.wait()

            # Closing the iterator stops its producer before the database slot
            # is released, including when a body write fails after progress.
            await _finish_cleanup(close_stream_and_release())


async def _replay_run(
    service: ChatService, owner_id: UUID, chat_id: UUID, run: ChatRun
):
    """Follow a previously claimed run without starting its workflow again."""
    comparison_sent = False
    last_heartbeat = monotonic()
    while True:
        current = await service.get_run(owner_id, chat_id, run.id)
        snapshot = current.result_snapshot or {}
        result = snapshot.get("result") or {}
        if not comparison_sent and result.get("kind") != "conversation" and "recommendation_ids" in result:
            comparison_sent = True
            yield sse_frame(WorkflowEvent(
                "comparison_ready", run.id, {"recommendation_ids": result["recommendation_ids"]}
            ))
        if current.status == "completed":
            yield sse_frame(WorkflowEvent("completed", run.id, snapshot))
            return
        if current.status in {"failed", "cancelled"}:
            yield sse_frame(WorkflowEvent(
                "run_error", run.id, {"reason": current.status}
            ))
            return
        await asyncio.sleep(REPLAY_POLL_SECONDS)
        if monotonic() - last_heartbeat >= HEARTBEAT_SECONDS:
            yield HEARTBEAT_FRAME
            last_heartbeat = monotonic()


async def _new_run_stream(
    request: Request,
    service: ChatService,
    owner_id: UUID,
    chat_id: UUID,
    run: ChatRun,
    shutdown: _RunShutdown,
):
    """Pump workflow events while heartbeats and disconnects remain responsive."""
    queue: asyncio.Queue[WorkflowEvent | None] = asyncio.Queue()

    async def produce() -> None:
        try:
            workflow = request.app.state.agent_workflow
            async with aclosing(workflow.run(
                owner_id, chat_id, run.question, run.point, existing_run=run
            )) as events:
                async for event in events:
                    if event.kind != "started":
                        await queue.put(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("chat workflow failed outside its event handler")
            current = await service.get_run(owner_id, chat_id, run.id)
            if current.status == "completed":
                await queue.put(WorkflowEvent(
                    "completed", run.id, current.result_snapshot or {}
                ))
            else:
                if current.status in {"pending", "running"}:
                    await service.fail_run(owner_id, chat_id, run.id)
                await queue.put(WorkflowEvent(
                    "run_error", run.id, {"reason": type(exc).__name__}
                ))
        finally:
            await queue.put(None)

    try:
        yield sse_frame(_started(run))
        shutdown.producer = asyncio.create_task(produce())
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                yield HEARTBEAT_FRAME
                continue
            if event is None:
                current = await service.get_run(owner_id, chat_id, run.id)
                if current.status == "completed":
                    yield sse_frame(WorkflowEvent(
                        "completed", run.id, current.result_snapshot or {}
                    ))
                else:
                    reason = current.status
                    if current.status in {"pending", "running"}:
                        await service.fail_run(owner_id, chat_id, run.id)
                        reason = "workflow_ended_without_terminal_event"
                    yield sse_frame(WorkflowEvent(
                        "run_error", run.id, {"reason": reason}
                    ))
                return
            yield sse_frame(event)
            if event.kind in {"completed", "run_error"}:
                return
    finally:
        await shutdown.wait()


async def _message_stream(
    request: Request,
    service: ChatService,
    owner_id: UUID,
    chat_id: UUID,
    run: ChatRun,
    created: bool,
    shutdown: _RunShutdown,
):
    if created:
        async with aclosing(_new_run_stream(
            request, service, owner_id, chat_id, run, shutdown
        )) as stream:
            async for frame in stream:
                yield frame
    else:
        yield sse_frame(_started(run))
        async for frame in _replay_run(service, owner_id, chat_id, run):
            yield frame


@router.get("")
async def list_chats(
    user: AuthUser = Depends(current_user),
    service: ChatService = Depends(_chat_service),
) -> list[dict]:
    return jsonable_encoder(await service.list_chats(user.id))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_chat(
    user: AuthUser = Depends(current_user),
    _: None = Depends(require_csrf),
    service: ChatService = Depends(_chat_service),
) -> dict:
    return jsonable_encoder(await service.create_chat(user.id))


@router.get("/{chat_id}")
async def get_chat(
    chat_id: UUID,
    user: AuthUser = Depends(current_user),
    service: ChatService = Depends(_chat_service),
) -> dict:
    try:
        return jsonable_encoder(await service.get_chat(user.id, chat_id))
    except ChatNotFound as exc:
        raise HTTPException(status_code=404, detail="chat not found") from exc


@router.post("/{chat_id}/messages")
async def post_message(
    chat_id: UUID,
    payload: MessagePayload,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
    user: AuthUser = Depends(require_csrf),
    service: ChatService = Depends(_chat_service),
) -> StreamingResponse:
    if not idempotency_key.strip():
        raise HTTPException(status_code=422, detail="Idempotency-Key must not be blank")
    claim_args = (user.id, chat_id, payload.question, payload.point, idempotency_key)
    if payload.replace_message_id is None:
        claim = service.claim_run(*claim_args)
    else:
        claim = service.claim_run(
            *claim_args, replace_message_id=payload.replace_message_id,
            history_version=payload.history_version, expected_updated_at=payload.expected_updated_at,
        )
    claim_task = asyncio.create_task(claim)
    try:
        run, created = await asyncio.shield(claim_task)
    except asyncio.CancelledError:
        # A committed INSERT may not have returned its run ID to this handler.
        # Let the claim finish, then release only a newly created run.
        _start_cleanup(_cancel_claim_when_ready(claim_task, service, user.id, chat_id))
        raise
    except ChatNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    shutdown = _RunShutdown(service, user.id, chat_id, run.id, created)
    try:
        return ClaimedRunResponse(
            _message_stream(request, service, user.id, chat_id, run, created, shutdown),
            shutdown=shutdown,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )
    except BaseException:
        if created:
            await _finish_cleanup(_cancel_active_run(service, user.id, chat_id, run.id))
        raise


@router.post("/{chat_id}/messages/{message_id}/rollback")
async def rollback_message(
    chat_id: UUID,
    message_id: Annotated[str, Path(min_length=1, max_length=255)],
    payload: RollbackPayload,
    user: AuthUser = Depends(require_csrf),
    service: ChatService = Depends(_chat_service),
) -> dict:
    try:
        detail = await service.rollback_history(
            user.id, chat_id, message_id, payload.history_version, expected_updated_at=payload.expected_updated_at,
        )
    except ChatNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return jsonable_encoder(detail)


@router.get("/{chat_id}/runs/{run_id}")
async def get_run(
    chat_id: UUID,
    run_id: UUID,
    user: AuthUser = Depends(current_user),
    service: ChatService = Depends(_chat_service),
) -> dict:
    try:
        return jsonable_encoder(await service.get_run(user.id, chat_id, run_id))
    except ChatNotFound as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc
