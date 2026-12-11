"""Route each turn before loading field data, then persist the answer through ADK."""

from __future__ import annotations

import asyncio
import math
import os
import re
from contextlib import aclosing
from dataclasses import replace
from typing import AsyncGenerator
from uuid import UUID

import httpx
from fastapi.encoders import jsonable_encoder
from google.adk.agents import Agent, BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.agents.run_config import RunConfig
from google.adk.events import Event
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import Runner
from google.adk.tools import FunctionTool, ToolContext
from google.genai.errors import ClientError
from google.genai.types import Content, GenerateContentConfig, Part
from pydantic import PrivateAttr

from app.agent.dialogue import (
    POINT_REQUEST, explicit_selection_route, parse_route, requests_field_context, route_instruction,
)
from app.agent.events import WorkflowEvent
from app.agent.field_context import field_facts, field_instruction, grounded_field_answer
from app.agent.recommendation import (
    explanation_instruction, grounded_answer, recommendation_facts,
)
from app.agent.tools import (
    AgentToolset,
    ClimateProvider,
    ForecastProvider,
    SearchProvider,
    SoilReader,
    ToolTimeouts,
)
from app.cache import AsyncTTLCache
from app.chats.repository import ChatRun
from app.chats.service import ChatDetail, ChatService, CropMessage
from app.crops.assessment import CropAssessment, compare_active_crops
from app.crops.care import default_care
from app.demo import (
    DEMO_AS_OF,
    DemoModel,
    demo_climate,
    demo_forecast,
    demo_growth_window_overrides,
    demo_mode_enabled,
    demo_scenario_for_point,
    demo_search,
    demo_soil,
)
from app.geo import Point


MODEL_NAME = "gemini-3.5-flash-lite"
_RETRY_NOTICE = "Количество запросов превышено, попробуй чуть позже!"
_GEMINI_PRECONDITION = "ClientError:400:FAILED_PRECONDITION"
_FIELD_REPLY_NOTICE = "Не удалось сформировать ответ по данным участка. Попробуй чуть позже!"
_DATA_NOTICE = (
    "Хм... Возможно, точка указана неверно, не можем получить часть данных. "
    "Убедись, что выбрано нужное место и попробуй ещё раз."
)
_TOOL_NAMES = ("get_climate", "get_forecast", "get_soil", "search_crop_profiles")


def _model_failure_reason(exc: Exception) -> str:
    if not isinstance(exc, ClientError):
        return type(exc).__name__
    code = exc.code
    if isinstance(code, bool) or not isinstance(code, int) or not 400 <= code <= 499:
        return "ClientError"
    status = exc.status
    if isinstance(status, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", status):
        return f"ClientError:{code}:{status}"
    return f"ClientError:{code}"


def _partial_window_reason(cards: list[CropAssessment]) -> list[CropAssessment]:
    normalized = []
    for card in cards:
        missing_window = False
        criteria = []
        for criterion in card.criteria:
            if (
                criterion.metric == "temperature"
                and criterion.status == "insufficient_data"
                and (criterion.growth_window is None or criterion.growth_window.precision == "unknown")
            ):
                criterion = replace(
                    criterion,
                    reason="нет регионального окна роста",
                )
                missing_window = True
            criteria.append(criterion)
        if missing_window:
            card = replace(
                card,
                criteria=tuple(criteria),
                reason=f"нет регионального окна роста; {card.reason}",
            )
        normalized.append(card)
    return normalized


def _snapshot_safe(value):
    """Keep a partial assessment serializable when an upstream number overflows."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _snapshot_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_snapshot_safe(item) for item in value]
    return value


class AdvisorAgent(BaseAgent):
    """Use the model to route the turn and explain the deterministic field comparison."""

    _service: ChatService = PrivateAttr()
    _client: httpx.AsyncClient = PrivateAttr()
    _climate_cache: AsyncTTLCache = PrivateAttr()
    _forecast_cache: AsyncTTLCache = PrivateAttr()
    _semaphore: asyncio.Semaphore = PrivateAttr()
    _search_semaphore: asyncio.Semaphore = PrivateAttr()
    _providers: dict = PrivateAttr()
    _timeouts: ToolTimeouts | None = PrivateAttr()
    _model_timeout: float = PrivateAttr()
    _model_name: str = PrivateAttr()
    _demo_mode: bool = PrivateAttr()

    def __init__(
        self,
        *,
        service: ChatService,
        client: httpx.AsyncClient,
        climate_cache: AsyncTTLCache,
        forecast_cache: AsyncTTLCache,
        semaphore: asyncio.Semaphore,
        model: str | BaseLlm,
        providers: dict,
        timeouts: ToolTimeouts | None,
        model_timeout: float,
        demo_mode: bool = False,
    ) -> None:
        def text_agent(name, instruction):
            return Agent(
                name=name, model=model, instruction=instruction, include_contents="none",
                disallow_transfer_to_parent=True, disallow_transfer_to_peers=True,
                generate_content_config=GenerateContentConfig(response_mime_type="application/json"),
            )

        super().__init__(name="advisor", sub_agents=[
            text_agent("dialogue", route_instruction), text_agent("explanation", ""),
        ])
        self._service = service
        self._client = client
        self._climate_cache = climate_cache
        self._forecast_cache = forecast_cache
        self._semaphore = semaphore
        self._search_semaphore = asyncio.Semaphore(2)
        self._providers = providers
        self._timeouts = timeouts
        self._model_timeout = model_timeout
        self._model_name = model if isinstance(model, str) else model.model
        self._demo_mode = demo_mode

    async def _model_reply(self, agent: BaseAgent, ctx: InvocationContext) -> str:
        async with asyncio.timeout(self._model_timeout):
            async with aclosing(agent.run_async(ctx)) as events:
                async for event in events:
                    if event.error_code or event.error_message:
                        raise RuntimeError("model_request_failed")
                    if event.content and event.is_final_response():
                        text = "\n".join(
                            part.text for part in event.content.parts if part.text and not part.thought
                        ).strip()
                        if text:
                            return text
        raise ValueError("empty_model_response")

    async def _finish(self, ctx, run_id, result):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(role="model", parts=[Part(text=result["answer"])]),
            custom_metadata={"chat_run_id": str(run_id)},
        )
        completed = await self._service.complete_run(
            UUID(ctx.session.state["temp:owner_id"]), UUID(ctx.session.state["temp:chat_id"]),
            run_id, result=result,
        )
        yield Event(
            author=self.name, invocation_id=ctx.invocation_id, partial=True,
            custom_metadata={"kind": "completed", "data": completed.result_snapshot},
        )

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        run_id = UUID(ctx.session.state["temp:run_id"])
        question = ctx.user_content.parts[0].text
        dialogue = ctx.session.state["temp:dialogue"]
        history = dialogue["recent_history"]
        raw_point = dialogue["point"]
        routing_error = None
        try:
            raw = await self._model_reply(self.sub_agents[0], ctx)
        except Exception as exc:
            routing_error = _model_failure_reason(exc)
        else:
            try:
                route = parse_route(raw)
            except ValueError:
                routing_error = "invalid_model_output"

        field_requested = requests_field_context(question)
        if routing_error:
            fallback_route = None
            if raw_point is not None and routing_error == _GEMINI_PRECONDITION:
                fallback_route = {"intent": "field_context"} if field_requested else explicit_selection_route(question)
            route = fallback_route or {"intent": "conversation", "answer": _RETRY_NOTICE}
        elif field_requested and raw_point is not None:
            route["intent"] = "field_context"
        if route["intent"] == "conversation" or raw_point is None:
            result = {
                "kind": "conversation", "question": question, "point": raw_point,
                "answer": route.get("answer") or POINT_REQUEST,
                "model": {"name": self._model_name, "available": routing_error is None,
                          "reason": routing_error},
            }
            async with aclosing(self._finish(ctx, run_id, result)) as completed:
                async for event in completed:
                    yield event
            return

        field_context = route["intent"] == "field_context"
        point = Point.model_validate(raw_point)
        analysis_question = route.get("analysis_question") or question
        pool = await self._service.repository.database.pool()
        toolset = AgentToolset(
            point=point,
            question=analysis_question,
            client=self._client,
            pool=pool,
            climate_cache=self._climate_cache,
            forecast_cache=self._forecast_cache,
            semaphore=self._semaphore,
            search_semaphore=self._search_semaphore,
            timeouts=self._timeouts,
            **self._providers,
        )
        tool_names = ("get_climate", "get_soil") if field_context else _TOOL_NAMES
        tools = {name: FunctionTool(getattr(toolset, name)) for name in tool_names}

        async def run_tool(name: str) -> dict:
            return await tools[name].run_async(args={}, tool_context=ToolContext(ctx))

        pending = [asyncio.create_task(run_tool(name)) for name in tool_names]
        statuses = {}
        try:
            for future in asyncio.as_completed(pending):
                status = await future
                # HTTP exceptions can include a full request URL in their diagnostic string.
                if re.search(r"https?://", status.get("reason") or "", re.I):
                    status["reason"] = (
                        f"incomplete_{status['name']}_data" if status.get("partial") else "provider_unavailable"
                    )
                statuses[status["name"]] = status
                yield Event(
                    author=self.name,
                    invocation_id=ctx.invocation_id,
                    partial=True,
                    custom_metadata={"kind": "source_status", "data": status},
                )
        finally:
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        demo_metadata = {}
        if self._demo_mode:
            demo_metadata = {"demo": {
                "enabled": True,
                "as_of": DEMO_AS_OF,
                "scenario": demo_scenario_for_point(point),
            }}
        required_sources = ("climate", "soil") if field_context else ("climate", "forecast", "soil")
        # A site description uses climate averages. A crop comparison also
        # needs the daily temperature series to evaluate growing seasons.
        if any(not statuses[name]["available"] or
               (not field_context and statuses[name].get("partial")) for name in required_sources):
            result = {
                "kind": "conversation", "point": point.model_dump(), "question": question,
                "answer": _DATA_NOTICE, "sources": statuses,
                "recommendation_ids": [], "care_advice": {},
                **demo_metadata,
            }
            async with aclosing(self._finish(ctx, run_id, result)) as completed:
                async for event in completed:
                    yield event
            return

        assert toolset.climate is not None
        assert toolset.soil is not None
        if field_context:
            facts = field_facts(
                question, analysis_question, history, point.model_dump(), toolset.climate, toolset.soil,
            )
            result = {
                "kind": "conversation", "point": raw_point, "question": question, "sources": statuses,
                "recommendation_ids": [], "care_advice": {}, **demo_metadata,
            }
            if not any(key in facts["observations"] for key in ("mean_temperature_c", "annual_precipitation_mm")):
                result["answer"] = _DATA_NOTICE
            else:
                raw, model_error = await self._explain(ctx, field_instruction(facts))
                if model_error is None:
                    try:
                        result["answer"] = grounded_field_answer(raw, facts)
                    except ValueError:
                        model_error = "invalid_model_output"
                if model_error:
                    result["answer"] = (_RETRY_NOTICE if model_error.startswith("ClientError:429")
                                        else _FIELD_REPLY_NOTICE)
                result["model"] = self._model_status(model_error)
                yield self._model_event(ctx, result["model"])
            async with aclosing(self._finish(ctx, run_id, result)) as completed:
                async for event in completed:
                    yield event
            return

        assert toolset.forecast is not None
        assert toolset.snippets is not None
        cards = _partial_window_reason(
            await compare_active_crops(
                toolset.climate,
                toolset.soil,
                pool,
                growth_windows=(
                    demo_growth_window_overrides(point) if self._demo_mode else None
                ),
            )
        )
        if not cards:
            raise RuntimeError("active crop profiles are unavailable")
        facts, focus = recommendation_facts(
            _snapshot_safe(jsonable_encoder(cards)), question, analysis_question, history,
            point.model_dump(), toolset.snippets, repeat_cards=route.get("repeat_cards", False),
        )
        recommendation_ids = [crop["crop_id"] for crop in facts["crops"]]
        forecast = {key: jsonable_encoder(getattr(toolset.forecast, key)) for key in (
            "days", "available", "partial", "temperature_unit", "precipitation_unit",
            "source", "timezone", "retrieved_at",
        )}
        forecast["reason"] = statuses["forecast"]["reason"]
        result = _snapshot_safe({
            "kind": "analysis",
            "point": point.model_dump(),
            "question": question,
            "recommendation_ids": recommendation_ids,
            "care_advice": {},
            "forecast": forecast,
            "sources": statuses,
            **demo_metadata,
        })
        await self._service.save_run_progress(
            UUID(ctx.session.state["temp:owner_id"]),
            UUID(ctx.session.state["temp:chat_id"]),
            run_id,
            result=result,
        )
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            partial=True,
            custom_metadata={
                "kind": "comparison_ready",
                "data": {"recommendation_ids": recommendation_ids},
            },
        )

        raw, model_error = await self._explain(ctx, explanation_instruction(facts))
        if model_error is None:
            try:
                crop_names = [{"crop_id": crop.crop_id, "name_ru": crop.name_ru} for crop in cards]
                answer, recommendation_ids, care = grounded_answer(raw, facts, focus, crop_names)
            except ValueError as exc:
                model_error = ("irrelevant_model_focus" if str(exc) == "irrelevant_model_focus"
                               else "invalid_model_output")
        if model_error:
            result["kind"] = "conversation"
            answer, recommendation_ids, care = _RETRY_NOTICE, [], {}
        result["answer"] = answer
        result["model"] = self._model_status(model_error)
        result["recommendation_ids"] = recommendation_ids
        result["care_advice"] = care
        yield self._model_event(ctx, result["model"])
        async with aclosing(self._finish(ctx, run_id, result)) as completed:
            async for event in completed:
                yield event

    async def _explain(self, ctx: InvocationContext, instruction: str) -> tuple[str, str | None]:
        # Bind only this invocation's facts to the prompt, outside ADK session state.
        explanation = self.sub_agents[1].model_copy(update={"instruction": lambda _: instruction})
        try:
            return await self._model_reply(explanation, ctx), None
        except Exception as exc:
            return "", _model_failure_reason(exc)

    def _model_status(self, error: str | None) -> dict:
        return {"name": self._model_name, "available": error is None, "reason": error}

    def _model_event(self, ctx: InvocationContext, status: dict) -> Event:
        return Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            partial=True,
            custom_metadata={"kind": "source_status", "data": {
                "name": "model", "source": self._model_name,
                "available": status["available"], "reason": status["reason"],
            }},
        )

def _recent_history(detail: ChatDetail, current_point: dict | None) -> list[dict]:
    recent = {str(run.id): run for run in detail.runs if run.status == "completed" and run.result_snapshot}
    history = []
    shown_here = set()
    for offset, message in enumerate(reversed(detail.messages)):
        turn: dict = {"role": message.role, "text": message.text[:1000]}
        keep = offset < 6
        if message.role == "assistant":
            if isinstance(message, CropMessage):
                ids, tips, point = message.recommendation_ids, message.care_advice, message.point
            else:
                run = recent.get(message.run_id)
                result = run.result_snapshot["result"] if run else {}
                point = run.point.model_dump() if run and run.point else None
                ids, tips = result.get("recommendation_ids", []), result.get("care_advice")
                if result.get("kind") == "analysis":
                    turn["point"] = point
            # JSONB keys may be reordered. Ordinal follow-ups refer to visible card order.
            cards = [
                {"crop_id": crop_id, "text": (tips or {}).get(crop_id) or default_care(crop_id)}
                for crop_id in dict.fromkeys(ids) if tips is None or crop_id in tips
            ]
            if cards:
                turn["care_advice"] = cards
                turn["point"] = point
                if point == current_point:
                    ids_on_screen = {card["crop_id"] for card in cards}
                    # Preserve the last recommendation for each crop at this point even in long chats.
                    keep |= bool(ids_on_screen - shown_here)
                    shown_here.update(ids_on_screen)
        if keep:
            history.append(turn)
    return list(reversed(history))


class AgentWorkflow:
    """Stable application entry point consumed by the future chat HTTP route."""

    def __init__(
        self,
        chat_service: ChatService,
        *,
        model: str | BaseLlm | None = None,
        client: httpx.AsyncClient | None = None,
        climate_provider: ClimateProvider | None = None,
        forecast_provider: ForecastProvider | None = None,
        soil_reader: SoilReader | None = None,
        search_provider: SearchProvider | None = None,
        timeouts: ToolTimeouts | None = None,
        model_timeout: float = 60.0,
        demo_mode: bool | None = None,
    ) -> None:
        if isinstance(model_timeout, bool) or not math.isfinite(model_timeout) or model_timeout <= 0:
            raise ValueError("model_timeout must be positive and finite")
        self.chat_service = chat_service
        has_injections = any(value is not None for value in (
            model, client, climate_provider, forecast_provider, soil_reader,
            search_provider,
        ))
        self.demo_mode = (
            demo_mode_enabled() if demo_mode is None and not has_injections
            else bool(demo_mode)
        )
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(90.0, connect=10.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
        providers = {
            key: value
            for key, value in {
                "climate_provider": climate_provider or (demo_climate if self.demo_mode else None),
                "forecast_provider": forecast_provider or (demo_forecast if self.demo_mode else None),
                "soil_reader": soil_reader or (demo_soil if self.demo_mode else None),
                "search_provider": search_provider or (demo_search if self.demo_mode else None),
                "search_source": "DEMO fixture / ECOCROP" if self.demo_mode else None,
            }.items() if value is not None
        }
        configured_model = model or (
            DemoModel() if self.demo_mode else os.getenv("GEMINI_MODEL", MODEL_NAME)
        )
        agent = AdvisorAgent(
            service=chat_service,
            client=self.client,
            climate_cache=AsyncTTLCache(max_size=64),
            forecast_cache=AsyncTTLCache(max_size=256),
            semaphore=asyncio.Semaphore(5),
            model=configured_model,
            providers=providers,
            timeouts=timeouts,
            model_timeout=model_timeout,
            demo_mode=self.demo_mode,
        )
        self._agent = agent
        self._runner: Runner | None = None

    @property
    def runner(self) -> Runner:
        # Keep application construction and health checks independent of a
        # valid ADK database URL; sessions are opened when a chat actually runs.
        if self._runner is None:
            self._runner = Runner(
                agent=self._agent,
                app_name=self.chat_service.adk_app_name,
                session_service=self.chat_service.adk_sessions,
            )
        return self._runner

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    async def run(
        self,
        owner_id: UUID,
        chat_id: UUID,
        question: str,
        point: Point | None = None,
        *,
        existing_run: ChatRun | None = None,
    ) -> AsyncGenerator[WorkflowEvent, None]:
        """Persist the validated request, stream progress, then the saved result."""
        if existing_run is None:
            begin_task = asyncio.create_task(
                self.chat_service.begin_run(owner_id, chat_id, question, point)
            )
            try:
                run = await asyncio.shield(begin_task)
            except (asyncio.CancelledError, GeneratorExit):
                # The INSERT may have committed when the caller stopped waiting.
                # Let it return its run ID, then terminalize that persisted row.
                run = await begin_task
                try:
                    await self.chat_service.cancel_run(owner_id, chat_id, run.id)
                except Exception:
                    pass
                raise
        else:
            run = existing_run
        try:
            point_data = run.point.model_dump() if run.point is not None else None
            yield WorkflowEvent("started", run.id, {"point": point_data})
            detail = await self.chat_service.get_chat(owner_id, chat_id)
            async with aclosing(self.runner.run_async(
                user_id=str(owner_id),
                session_id=detail.adk_session_id,
                new_message=Content(role="user", parts=[Part(text=run.question)]),
                run_config=RunConfig(custom_metadata={"chat_run_id": str(run.id)}),
                state_delta={
                    "temp:run_id": str(run.id),
                    "temp:owner_id": str(owner_id),
                    "temp:chat_id": str(chat_id),
                    "temp:dialogue": {
                        "question": run.question, "point": point_data, "recent_history": _recent_history(detail, point_data),
                    },
                },
            )) as adk_events:
                async for event in adk_events:
                    metadata = event.custom_metadata or {}
                    if metadata.get("kind") in {
                        "source_status", "comparison_ready", "completed"
                    }:
                        yield WorkflowEvent(metadata["kind"], run.id, metadata["data"])
        except (asyncio.CancelledError, GeneratorExit):
            try:
                await self.chat_service.cancel_run(owner_id, chat_id, run.id)
            except Exception:
                pass
            raise
        except Exception as exc:
            try:
                persisted = await self.chat_service.get_run(owner_id, chat_id, run.id)
            except Exception:
                persisted = None
            if persisted is not None and persisted.status == "completed":
                yield WorkflowEvent("completed", run.id, persisted.result_snapshot)
                return
            try:
                await self.chat_service.fail_run(owner_id, chat_id, run.id)
            except Exception:
                pass
            yield WorkflowEvent(
                "run_error", run.id,
                {"reason": type(exc).__name__},
            )
