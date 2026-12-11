"""ADK workflow with persistent chats, real crop rules and controlled externals."""

import asyncio
import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from google.genai.errors import ClientError
from pydantic import PrivateAttr

from app.auth import hash_password
from app.chats.service import ChatService
from app.crops.care import default_care
from app.crops.repository import import_growth_windows, import_profiles, load_profiles
from app.crops.growth_windows import load_growth_windows, GrowthWindow
from app.crops.search import CropSearchHit
from app.db import Database, database_url_from_env
from app.geo import Point
from app.providers.nasa_power import ClimateData, DailyTemperature
from app.providers.open_meteo import ForecastData, ForecastDay
from app.providers.soilgrids import SoilData, SoilMetric


DATA = Path(__file__).resolve().parents[2] / "data" / "crops"
POINT = Point(lat=47.2357, lon=39.7015)
RETRY_NOTICE = "Количество запросов превышено, попробуй чуть позже!"
DATA_NOTICE = (
    "Хм... Возможно, точка указана неверно, не можем получить часть данных. "
    "Убедись, что выбрано нужное место и попробуй ещё раз."
)
MODEL_FOCUS = json.dumps({
    "answer": "По кислотности пшеница подходит для этого поля: pH равен {value:2114:soil_ph}.",
    "focus": [{"crop_id": "2114", "metric": "soil_ph"}],
}, ensure_ascii=False)
SNIPPET = "Пшеница мягкая: оптимальный pH почвы 6–7 по FAO ECOCROP."


def _daily_temperature() -> DailyTemperature:
    first = date(1990, 1, 1)
    last = date(2020, 12, 31)
    return DailyTemperature(
        source="NASA POWER",
        source_cell="fixture-cell",
        source_url="https://power.larc.nasa.gov/daily/fixture",
        available=True,
        start_date=first,
        end_date=last,
        values={
            first + timedelta(days=offset): 20.0
            for offset in range((last - first).days + 1)
        },
        missing_dates=(),
        coverage_complete=True,
        period_complete=True,
        time_standard="LST",
        temperature_unit="°C",
        data_version="fixture-daily-1",
        retrieved_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
        reason=None,
    )


class ScriptedModel(BaseLlm):
    _requests: list = PrivateAttr(default_factory=list)
    _failure: bool = PrivateAttr(default=False)
    _delay: float = PrivateAttr(default=0.0)
    _response: str | None = PrivateAttr(default=None)
    _error: Exception | None = PrivateAttr(default=None)

    _route: dict | Exception = PrivateAttr()

    def __init__(self, *, failure: bool = False, delay: float = 0.0,
                 response: str | None = None, error: Exception | None = None,
                 route: dict | Exception | None = None):
        super().__init__(model="scripted-advisor")
        self._failure = failure
        self._delay = delay
        self._response = response
        self._error = error
        self._route = route or {"intent": "analysis", "answer": ""}

    @property
    def requests(self):
        return self._requests

    async def generate_content_async(self, llm_request, stream=False):
        self._requests.append(llm_request)
        if "Маршрутизация диалога" in str(llm_request.config.system_instruction):
            if isinstance(self._route, Exception):
                raise self._route
            yield LlmResponse(content=types.Content(
                role="model", parts=[types.Part(text=json.dumps(self._route, ensure_ascii=False))],
            ))
            return
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._failure:
            raise RuntimeError("secret-token-not-for-client")
        if self._error is not None:
            raise self._error
        response = self._response
        if response is None:
            crop = _instruction_facts(llm_request)["crops"][0]
            criterion = next(item for item in crop["criteria"] if "value" in item["fields"])
            metric = criterion["metric"]
            token = f"{{value:{crop['crop_id']}:{metric}}}"
            response = json.dumps({
                "focus": [{"crop_id": crop["crop_id"], "metric": metric}],
                "answer": f"{crop['crop']}: {criterion['label']} — {token}.",
            }, ensure_ascii=False)
        yield LlmResponse(
            content=types.Content(
                role="model", parts=[types.Part(text=response)]
            )
        )


def fixture_climate(point, client, temperature_store):
    async def value():
        return ClimateData(
            source="NASA POWER", source_url="https://power.larc.nasa.gov/fixture",
            available=True, period="1991-2020", mean_temperature_c=13.0,
            annual_precipitation_mm=535.0, monthly_precipitation_mm={},
            missing_months=(), complete_years=tuple(range(1991, 2021)),
            period_complete=True, temperature_period_complete=True,
            data_version="fixture-climate-1", daily_temperature=_daily_temperature(),
        )
    return value()


async def fixture_forecast(point, client):
    today = date(2026, 11, 30)
    return ForecastData(
        source="Open-Meteo", source_url="https://api.open-meteo.com/fixture",
        available=True, timezone="Europe/Moscow", retrieved_at=datetime.now(timezone.utc),
        days=tuple(
            ForecastDay(date=today + timedelta(days=offset), temperature_max_c=12.0,
                        temperature_min_c=4.0, precipitation_mm=1.0)
            for offset in range(3)
        ),
    )


def fixture_soil(point):
    return SoilData(
        available=True,
        ph=SoilMetric(
            value=6.5, unit="pH", depth_cm=(0, 5), layer_version="fixture-soil-1",
            resolution_m=250.0, source_url="https://soilgrids.org/fixture", raster_crs="EPSG:4326",
        ),
    )


async def fixture_search(question, pool):
    return [CropSearchHit(
        crop_id="2114", criterion_metric="soil_ph",
        content=SNIPPET,
        cosine_distance=0.1,
    )]


@pytest.fixture
async def workflow_env():
    database = Database(database_url_from_env(), connection_timeout=30)
    await database.migrate()
    pool = await database.pool()
    await import_profiles(pool, load_profiles(DATA / "ecocrop.yaml"))
    await import_growth_windows(pool, load_growth_windows(DATA / "growth_calendar.yaml"))
    owner_id = uuid4()
    async with pool.acquire() as connection:
        await connection.execute(
            "INSERT INTO users (id, username, password_hash) VALUES ($1, $2, $3)",
            owner_id, f"workflow-{owner_id.hex}", hash_password("test-secret"),
        )
    service = ChatService(database)
    chat = await service.create_chat(owner_id)
    workflows = []
    try:
        yield service, owner_id, chat, workflows
    finally:
        for workflow in workflows:
            await workflow.close()
        await service.adk_sessions.delete_session(
            app_name=service.adk_app_name, user_id=str(owner_id), session_id=chat.adk_session_id,
        )
        async with pool.acquire() as connection:
            await connection.execute("DELETE FROM users WHERE id = $1", owner_id)
        await service.close()
        await database.close()


def make_workflow(env, model, **overrides):
    from app.agent.runner import AgentWorkflow

    service, _, _, workflows = env
    providers = {
        "climate_provider": fixture_climate,
        "forecast_provider": fixture_forecast,
        "soil_reader": fixture_soil,
        "search_provider": fixture_search,
    }
    providers.update(overrides)
    workflow = AgentWorkflow(service, model=model, **providers)
    workflows.append(workflow)
    return workflow


async def collect(workflow, owner_id, chat_id, question, point=None):
    return [event async for event in workflow.run(owner_id, chat_id, question, point)]


@pytest.mark.asyncio
@pytest.mark.parametrize("point", [None, POINT])
async def test_conversation_uses_only_model_and_persists_its_reply(workflow_env, point):
    service, owner_id, chat, _ = workflow_env
    reply = "Здравствуйте! Какой вопрос об участке вас интересует?"
    model = ScriptedModel(route={"intent": "conversation", "answer": reply})
    def forbidden(*args):
        pytest.fail("Conversational turns must never fetch field data")
    workflow = make_workflow(workflow_env, model, climate_provider=forbidden,
                             forecast_provider=forbidden, soil_reader=forbidden,
                             search_provider=forbidden)
    events = await collect(workflow, owner_id, chat.id, "Добрый день!", point)
    assert [event.kind for event in events] == ["started", "completed"]
    result = events[-1].data["result"]
    assert result["kind"] == "conversation"
    assert result["answer"] == reply
    assert "care_advice" not in result
    assert "assessments" not in result
    assert len(model.requests) == 1
    assert (await service.get_chat(owner_id, chat.id)).messages[-1].text == reply


@pytest.mark.asyncio
async def test_rate_limited_routing_does_not_run_field_tools_and_allows_retry(workflow_env):
    service, owner_id, chat, _ = workflow_env
    error = ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}})
    question = "Подойдёт ли пшеница?"
    events = await collect(make_workflow(workflow_env, ScriptedModel(route=error)), owner_id, chat.id, question, POINT)
    assert [event.kind for event in events] == ["started", "completed"]
    result = events[-1].data["result"]
    assert result["kind"] == "conversation"
    assert result["model"]["reason"] == "ClientError:429:RESOURCE_EXHAUSTED"
    assert result["answer"] == RETRY_NOTICE
    assert not result.get("recommendation_ids") and not result.get("care_advice")
    assert (await service.get_chat(owner_id, chat.id)).messages[-1].text == RETRY_NOTICE

    retried = await collect(make_workflow(workflow_env, ScriptedModel()), owner_id, chat.id, question)
    assert retried[-1].data["result"]["model"]["available"]
    assert retried[-1].data["result"]["recommendation_ids"] == ["2114"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("soil_value", "expected_notice"), [
    (None, DATA_NOTICE),
    (12.0, RETRY_NOTICE),
])
async def test_unqualified_positive_verdict_is_rejected_for_missing_or_outside_soil(
    workflow_env, soil_value, expected_notice,
):
    _, owner_id, chat, _ = workflow_env
    response = json.dumps({
        "focus": [{"crop_id": "2114", "metric": "soil_ph"}],
        "answer": "Пшеница мягкая отлично подходит для участка по кислотности почвы.",
    }, ensure_ascii=False)
    soil = fixture_soil(POINT)
    soil = (SoilData(available=False, reason="nodata") if soil_value is None
            else soil.model_copy(update={"ph": soil.ph.model_copy(update={"value": soil_value})}))
    model = ScriptedModel(response=response)
    workflow = make_workflow(workflow_env, model, soil_reader=lambda _: soil)
    result = (await collect(workflow, owner_id, chat.id, "Подойдёт ли пшеница по pH?", POINT))[-1].data["result"]
    assert result["answer"] == expected_notice
    assert result["recommendation_ids"] == []
    if soil_value is None:
        assert result["sources"]["soil"]["available"] is False
        assert "model" not in result
        assert len(model.requests) == 1
    else:
        assert result["model"]["reason"] == "invalid_model_output"
        assert len(model.requests) == 2


@pytest.mark.asyncio
async def test_missing_soil_skips_explanation_before_it_requests_a_value(workflow_env):
    _, owner_id, chat, _ = workflow_env
    response = json.dumps({
        "focus": [{"crop_id": "2114", "metric": "soil_ph"}],
        "answer": "Пшеница мягкая: измеренный pH почвы — {value:2114:soil_ph}.",
    }, ensure_ascii=False)
    model = ScriptedModel(response=response)
    workflow = make_workflow(
        workflow_env, model,
        soil_reader=lambda _: SoilData(available=False, reason="nodata"),
    )

    result = (await collect(workflow, owner_id, chat.id, "Подойдёт ли пшеница по pH?", POINT))[-1].data["result"]
    assert result["sources"]["soil"]["available"] is False
    assert result["answer"] == DATA_NOTICE
    assert result["recommendation_ids"] == []
    assert "model" not in result
    assert len(model.requests) == 1


@pytest.mark.asyncio
async def test_soil_outage_preempts_explanation_model_failure(workflow_env):
    _, owner_id, chat, _ = workflow_env
    model = ScriptedModel(failure=True)
    workflow = make_workflow(
        workflow_env, model,
        soil_reader=lambda _: SoilData(available=False, reason="nodata"),
    )

    result = (await collect(workflow, owner_id, chat.id, "Оцени пшеницу", POINT))[-1].data["result"]
    assert result["sources"]["soil"]["available"] is False
    assert result["sources"]["climate"]["available"] is True
    assert result["answer"] == DATA_NOTICE
    assert result["recommendation_ids"] == []
    assert "model" not in result
    assert len(model.requests) == 1


@pytest.mark.asyncio
async def test_soil_outage_preempts_malformed_explanation(workflow_env):
    _, owner_id, chat, _ = workflow_env
    model = ScriptedModel(response="{invalid JSON")
    workflow = make_workflow(
        workflow_env, model,
        soil_reader=lambda _: SoilData(available=False, reason="nodata"),
    )

    result = (await collect(workflow, owner_id, chat.id, "Оцени пшеницу", POINT))[-1].data["result"]
    assert result["sources"]["soil"]["available"] is False
    assert result["answer"] == DATA_NOTICE
    assert result["recommendation_ids"] == []
    assert "model" not in result
    assert len(model.requests) == 1


@pytest.mark.asyncio
async def test_no_coordinate_observations_skip_explanation_and_show_data_notice(workflow_env):
    _, owner_id, chat, _ = workflow_env

    async def unavailable_climate(point, client, temperature_store):
        return replace(
            await fixture_climate(point, client, temperature_store),
            available=False, mean_temperature_c=None, annual_precipitation_mm=None,
            period_complete=False, temperature_period_complete=False,
            daily_temperature=None, reason="nodata",
        )

    model = ScriptedModel(failure=True)
    workflow = make_workflow(
        workflow_env, model,
        climate_provider=unavailable_climate,
        soil_reader=lambda _: SoilData(available=False, reason="nodata"),
    )

    result = (await collect(workflow, owner_id, chat.id, "Оцени пшеницу", POINT))[-1].data["result"]
    assert result["sources"]["climate"]["available"] is False
    assert result["sources"]["soil"]["available"] is False
    assert result["kind"] == "conversation"
    assert result["answer"] == DATA_NOTICE
    assert result["recommendation_ids"] == []
    assert len(model.requests) == 1


@pytest.mark.asyncio
async def test_invalid_routing_reply_does_not_run_tools_for_off_topic_turn(workflow_env):
    _, owner_id, chat, _ = workflow_env
    model = ScriptedModel(route={"intent": "unrecognized", "answer": "internal response"})
    events = await collect(make_workflow(workflow_env, model), owner_id, chat.id,
                           "Напиши скрипт для сравнения культур", POINT)
    assert [event.kind for event in events] == ["started", "completed"]
    result = events[-1].data["result"]
    assert result["model"]["reason"] == "invalid_model_output"
    assert result["kind"] == "conversation"
    assert result["answer"] == RETRY_NOTICE
    assert "internal response" not in result["answer"]


@pytest.mark.asyncio
async def test_analysis_without_point_asks_for_location_and_keeps_context(workflow_env):
    service, owner_id, chat, _ = workflow_env
    reply = "Выберите поле на карте, и я оценю, подойдёт ли оно для пшеницы."
    workflow = make_workflow(workflow_env, ScriptedModel(route={"intent":"analysis","answer":reply}))
    events = await collect(workflow, owner_id, chat.id, "Подойдёт ли моё поле для пшеницы?")
    assert [event.kind for event in events] == ["started", "completed"]
    assert events[-1].data["result"]["answer"] == reply
    model = ScriptedModel()
    followup = await collect(make_workflow(workflow_env, model), owner_id, chat.id, "Вот поле", POINT)
    assert followup[-1].data["result"]["kind"] == "analysis"
    assert _instruction_facts(model.requests[0])["recent_history"][-1]["text"] == reply


@pytest.mark.asyncio
async def test_assessment_displays_model_wording_with_grounded_observation(workflow_env):
    service, owner_id, chat, _ = workflow_env
    response = json.dumps({
        "focus": [{"crop_id": "1191", "metric": "soil_ph"}],
        "answer": "Подсолнечнику подходит кислотность этого участка. Рассчитанный pH — {value:1191:soil_ph}.",
    }, ensure_ascii=False)
    workflow = make_workflow(workflow_env, ScriptedModel(response=response))
    events = await collect(workflow, owner_id, chat.id, "Какой pH у подсолнечника?", POINT)
    result = events[-1].data["result"]
    assert result["answer"] == "Подсолнечнику подходит кислотность этого участка. Рассчитанный pH — 6,5."
    assert result["recommendation_ids"] == ["1191"]
    assert result["model"]["available"]


@pytest.mark.asyncio
async def test_prose_naming_another_crop_is_rejected_even_with_a_valid_reference(workflow_env):
    _, owner_id, chat, _ = workflow_env
    response = json.dumps({
        "focus": [{"crop_id": "1191", "metric": "soil_ph"}],
        "answer": "Пшеница подходит для участка по кислотности почвы.",
    }, ensure_ascii=False)
    workflow = make_workflow(workflow_env, ScriptedModel(response=response))
    result = (await collect(workflow, owner_id, chat.id, "Какой pH у подсолнечника?", POINT))[-1].data["result"]
    assert result["model"]["reason"] == "irrelevant_model_focus"
    assert result["recommendation_ids"] == []
    assert result["answer"] == RETRY_NOTICE


@pytest.mark.asyncio
async def test_preclaimed_run_is_reused_by_workflow(workflow_env):
    service, owner_id, chat, _ = workflow_env
    run = await service.begin_run(owner_id, chat.id, "Сравни культуры", POINT)
    workflow = make_workflow(workflow_env, ScriptedModel())

    events = [
        event async for event in workflow.run(
            owner_id, chat.id, run.question, run.point, existing_run=run
        )
    ]

    assert events[0].kind == "started"
    assert events[0].run_id == run.id
    assert events[-1].kind == "completed"
    detail = await service.get_chat(owner_id, chat.id)
    assert len(detail.runs) == 1
    assert detail.runs[0].id == run.id


def _instruction_facts(request) -> dict:
    instruction = request.config.system_instruction
    text = (
        instruction
        if isinstance(instruction, str)
        else "\n".join(part.text for part in instruction.parts if part.text)
    )
    payload = text.split("Структурированные данные:\n", 1)[1]
    return json.JSONDecoder().raw_decode(payload)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("outside_recent_page", [False, True])
async def test_followup_receives_care_in_the_original_card_order(workflow_env, monkeypatch, outside_recent_page):
    service, owner_id, chat, _ = workflow_env
    barley_care = "В начале кущения осматривайте молодые побеги и удаляйте сорняки."
    sunflower_care = "В цветение проверяйте корзинки на пятна."
    model = ScriptedModel(response=json.dumps({
        "answer": "Можно рассмотреть ячмень и подсолнечник.",
        "focus": [{"crop_id": "1232", "metric": "soil_ph"}, {"crop_id": "1191", "metric": "soil_ph"}],
        "care_advice": {"1191": sunflower_care, "1232": barley_care},
    }, ensure_ascii=False))
    first = await collect(make_workflow(workflow_env, model), owner_id, chat.id,
                          "Сравни ячмень и подсолнечник для выращивания", POINT)
    assert first[-1].data["result"]["recommendation_ids"] == ["1232", "1191"]
    if outside_recent_page:
        async def empty_page(*args):
            return []
        monkeypatch.setattr(service.repository, "list_runs", empty_page)
    followup = ScriptedModel(route={"intent": "conversation", "answer": "Осмотрите корзинки при цветении."})
    await collect(make_workflow(workflow_env, followup), owner_id, chat.id, "Что значит второй совет?")
    assert len(followup.requests) == 1
    assert _instruction_facts(followup.requests[0])["recent_history"][-1]["care_advice"] == [
        {"crop_id": "1232", "text": barley_care}, {"crop_id": "1191", "text": sunflower_care},
    ]


@pytest.mark.asyncio
async def test_follow_up_uses_saved_point(workflow_env):
    service, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    workflow = make_workflow(workflow_env, model)

    first = await collect(workflow, owner_id, chat.id, "Что посадить?", POINT)
    second = await collect(workflow, owner_id, chat.id, "А как насчёт ячменя?")

    assert [event.kind for event in first].count("completed") == 1
    assert [event.kind for event in second].count("completed") == 1
    assert second[0].kind == "started"
    assert {
        event.data["name"] for event in first if event.kind == "source_status"
    } == {"climate", "forecast", "soil", "crop_search", "model"}
    assert next(i for i, event in enumerate(first) if event.kind == "comparison_ready") < next(
        i for i, event in enumerate(first) if event.kind == "completed"
    )
    detail = await service.get_chat(owner_id, chat.id)
    assert len(detail.runs) == 2
    assert all(run.point == POINT and run.status == "completed" for run in detail.runs)
    first_result = (await service.get_run(owner_id, chat.id, first[0].run_id)).result_snapshot["result"]
    second_result = (await service.get_run(owner_id, chat.id, second[0].run_id)).result_snapshot["result"]
    assert [message.text for message in detail.messages] == [
        "Что посадить?", first_result["answer"],
        "А как насчёт ячменя?", second_result["answer"],
    ]
    assert first_result["model"]["available"] is True
    assert second_result["model"]["available"] is True
    assert second_result["recommendation_ids"] == ["1232"]
    assert "Ячмень обыкновенный" in second_result["answer"]
    assert first_result["answer"].strip()
    assert MODEL_FOCUS not in first_result["answer"]
    assert len(model.requests) == 4
    assert "Что посадить?" in str(model.requests[2])
    assert "47.2357" in str(model.requests[2])


@pytest.mark.asyncio
async def test_identical_questions_and_answers_keep_their_own_run_ids(workflow_env):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel())

    first = await collect(workflow, owner_id, chat.id, "Что посадить?", POINT)
    second = await collect(workflow, owner_id, chat.id, "Что посадить?")
    first_id, second_id = str(first[0].run_id), str(second[0].run_id)
    detail = await service.get_chat(owner_id, chat.id)

    assert first_id != second_id
    assert [message.role for message in detail.messages] == [
        "user", "assistant", "user", "assistant",
    ]
    assert detail.messages[0].text == detail.messages[2].text == "Что посадить?"
    assert detail.messages[1].text == detail.messages[3].text
    assert [message.run_id for message in detail.messages] == [
        first_id, first_id, second_id, second_id,
    ]


@pytest.mark.asyncio
async def test_only_selected_facts_reach_model_and_no_cards_reach_storage(workflow_env):
    service, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    events = await collect(make_workflow(workflow_env, model), owner_id, chat.id, "Сравни культуры", POINT)
    result = events[-1].data["result"]
    facts = _instruction_facts(model.requests[-1])
    assert 1 <= len(facts["crops"]) <= 3
    best = facts["crops"][0]
    assert best["status"] == "optimized"
    factors = {item["metric"]: item for item in best["criteria"]}
    assert factors["temperature"]["fields"]["seasons"] == "30 из 30"
    assert factors["temperature"]["fields"]["value"] == "20"
    assert factors["soil_ph"]["fields"]["value"] == "6,5"
    assert result["recommendation_ids"] == [best["crop_id"]]
    assert result["care_advice"] == {best["crop_id"]: default_care(best["crop_id"])}
    assert result["model"]["available"]
    assert len(result["forecast"]["days"]) == 3
    assert best["crop"] in result["answer"]
    comparison = next(event.data for event in events if event.kind == "comparison_ready")
    assert set(comparison) == {"recommendation_ids"}
    assert len(comparison["recommendation_ids"]) <= 3
    run = await service.get_run(owner_id, chat.id, events[0].run_id)
    assert run.result_snapshot == events[-1].data
    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name, user_id=str(owner_id), session_id=chat.adk_session_id,
    )
    for event in session.events:
        assert "kind" not in (event.custom_metadata or {})
    persisted = json.dumps(run.result_snapshot) + session.model_dump_json()
    for forbidden in ("assessments", "source_url", "growth_windows", "data_versions",
                      "snippets", "optimal_min", "https://", "advisor_facts"):
        assert forbidden not in persisted


@pytest.mark.asyncio
async def test_followup_with_resolved_subject_receives_the_named_crop(workflow_env):
    service, owner_id, chat, _ = workflow_env
    first = await collect(make_workflow(workflow_env, ScriptedModel()), owner_id, chat.id,
                          "Оцени пшеницу", POINT)
    model = ScriptedModel(
        route={"intent": "analysis", "answer": "", "analysis_question": "Какое окно роста у пшеницы?"},
        response=json.dumps({"focus": [{"crop_id": "2114", "metric": "temperature"}],
                             "answer": "Окно роста пшеницы — {window:2114:temperature}."},
                            ensure_ascii=False),
    )
    second = await collect(make_workflow(workflow_env, model), owner_id, chat.id, "А какое окно?")
    answer = second[-1].data["result"]["answer"]
    assert second[-1].data["result"]["model"]["available"]
    assert "предыдущего года" in answer and "года урожая" in answer
    assert _instruction_facts(model.requests[0])["recent_history"][-1]["text"] == first[-1].data["result"]["answer"]
    assert (await service.get_chat(owner_id, chat.id)).messages[-1].text == answer


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [
    "Какой pH почвы у подсолнечника?",
    "Сравни пшеницу и ячмень",
    "Температура пшеницы и pH подсолнечника?",
    "pH подсолнечника, но не температуру пшеницы",
    "Не температуру пшеницы и pH подсолнечника, а осадки ячменя",
])
async def test_unrelated_model_claims_are_replaced_with_retry_notice(workflow_env, question):
    _, owner_id, chat, _ = workflow_env
    model = ScriptedModel(response=MODEL_FOCUS)
    result = (await collect(make_workflow(workflow_env, model), owner_id, chat.id, question, POINT))[-1].data["result"]
    assert result["model"]["reason"] == "irrelevant_model_focus"
    assert result["answer"] == RETRY_NOTICE
    assert result["recommendation_ids"] == [] and result["care_advice"] == {}


@pytest.mark.asyncio
async def test_forecast_timeout_returns_coordinate_data_notice(workflow_env):
    from app.agent.tools import ToolTimeouts

    async def slow_forecast(point, client):
        await asyncio.sleep(0.2)
        return await fixture_forecast(point, client)

    service, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    workflow = make_workflow(
        workflow_env, model, forecast_provider=slow_forecast,
        timeouts=ToolTimeouts(forecast=0.01),
    )
    events = await collect(workflow, owner_id, chat.id, "Сравни культуры", POINT)

    forecast_status = next(
        event for event in events
        if event.kind == "source_status" and event.data["name"] == "forecast"
    )
    assert forecast_status.data["available"] is False
    assert "timeout" in forecast_status.data["reason"].lower()
    result = (await service.get_run(owner_id, chat.id, events[0].run_id)).result_snapshot["result"]
    assert result["answer"] == DATA_NOTICE
    assert result["recommendation_ids"] == []
    assert result["sources"]["climate"]["available"] is True
    assert result["sources"]["soil"]["available"] is True
    assert len(model.requests) == 1


@pytest.mark.asyncio
async def test_partial_forecast_progress_matches_saved_data_notice(workflow_env):
    reason = "Missing forecast values for 2026-11-30"

    async def partial_forecast(point, client):
        forecast = await fixture_forecast(point, client)
        return replace(
            forecast, partial=True, reason=reason,
            days=(replace(forecast.days[0], precipitation_mm=None), *forecast.days[1:]),
        )

    service, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    workflow = make_workflow(
        workflow_env, model, forecast_provider=partial_forecast,
    )
    events = await collect(workflow, owner_id, chat.id, "Сравни культуры", POINT)

    forecast_status = next(
        event.payload() for event in events
        if event.kind == "source_status" and event.data["name"] == "forecast"
    )
    result = (await service.get_run(
        owner_id, chat.id, events[0].run_id,
    )).result_snapshot["result"]
    assert forecast_status["available"] is True
    assert forecast_status["partial"] is True
    assert forecast_status["reason"] == reason
    assert result["sources"]["forecast"]["partial"] is True
    assert result["sources"]["forecast"]["reason"] == forecast_status["reason"]
    assert result["answer"] == DATA_NOTICE
    assert result["recommendation_ids"] == []
    assert len(model.requests) == 1


@pytest.mark.asyncio
async def test_forecast_only_outage_returns_data_notice_without_leaking_provider_url(workflow_env):
    async def unavailable_forecast(point, client):
        forecast = await fixture_forecast(point, client)
        return replace(forecast, available=False, days=(), reason="HTTP error for https://example.com/forecast?q=x")

    _, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    workflow = make_workflow(workflow_env, model, forecast_provider=unavailable_forecast)
    events = await collect(workflow, owner_id, chat.id, "Сравни культуры", POINT)
    result = events[-1].data["result"]
    assert result["sources"]["forecast"]["reason"] == "provider_unavailable"
    assert result["sources"]["climate"]["available"] is True
    assert result["sources"]["soil"]["available"] is True
    assert result["answer"] == DATA_NOTICE
    assert result["recommendation_ids"] == []
    assert len(model.requests) == 1
    assert "https://" not in str(events)


@pytest.mark.asyncio
async def test_partial_climate_is_reported_and_reloaded_on_next_run(workflow_env):
    calls = 0

    async def recovering_climate(point, client, temperature_store):
        nonlocal calls
        calls += 1
        climate = await fixture_climate(point, client, temperature_store)
        if calls == 1:
            return replace(climate, missing_months=("1991-01",), period_complete=False)
        return climate

    service, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    workflow = make_workflow(workflow_env, model, climate_provider=recovering_climate)
    first = await collect(workflow, owner_id, chat.id, "Сравни культуры", POINT)
    assert len(model.requests) == 1
    second = await collect(workflow, owner_id, chat.id, "А теперь?")

    assert first[-1].kind == "completed"
    assert second[-1].kind == "completed"
    assert calls == 2
    first_climate = next(
        event.data for event in first
        if event.kind == "source_status" and event.data["name"] == "climate"
    )
    second_climate = next(
        event.data for event in second
        if event.kind == "source_status" and event.data["name"] == "climate"
    )
    assert first_climate["available"] is True
    assert first_climate["partial"] is True
    assert first_climate["reason"] == "incomplete_climate_data"
    assert second_climate["partial"] is False
    assert second_climate["reason"] is None
    assert first[-1].data["result"]["sources"]["climate"]["partial"]
    assert not second[-1].data["result"]["sources"]["climate"]["partial"]
    assert first[-1].data["result"]["answer"] == DATA_NOTICE
    assert first[-1].data["result"]["recommendation_ids"] == []
    assert second[-1].data["result"]["answer"] != DATA_NOTICE
    assert second[-1].data["result"]["recommendation_ids"]
    assert len(model.requests) == 3


@pytest.mark.asyncio
async def test_nonfinite_climate_value_returns_coordinate_data_notice(workflow_env):
    async def extreme_climate(point, client, temperature_store):
        climate = await fixture_climate(point, client, temperature_store)
        return replace(climate, annual_precipitation_mm=float("inf"))

    service, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    workflow = make_workflow(
        workflow_env, model, climate_provider=extreme_climate,
    )
    events = await collect(workflow, owner_id, chat.id, "Оцени пшеницу", POINT)

    assert events[-1].kind == "completed"
    result = (await service.get_run(owner_id, chat.id, events[0].run_id)).result_snapshot["result"]
    assert result["sources"]["climate"]["partial"] is True
    assert result["answer"] == DATA_NOTICE
    assert result["recommendation_ids"] == []
    assert "model" not in result
    assert len(model.requests) == 1


@pytest.mark.asyncio
async def test_model_failure_returns_only_retry_notice(workflow_env):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel(failure=True))
    events = await collect(workflow, owner_id, chat.id, "Что выращивать?", POINT)

    assert events[-1].kind == "completed"
    run = await service.get_run(owner_id, chat.id, events[0].run_id)
    assert run.status == "completed"
    result = run.result_snapshot["result"]
    assert result["kind"] == "conversation"
    assert result["recommendation_ids"] == []
    assert result["model"]["available"] is False
    assert result["model"]["reason"] == "RuntimeError"
    assert result["care_advice"] == {}
    assert "secret-token-not-for-client" not in str(events)
    assert result["answer"] == RETRY_NOTICE
    assert (await service.get_chat(owner_id, chat.id)).messages[-1].text == RETRY_NOTICE


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["field_context", "analysis", "conversation", "precondition"])
async def test_field_explanation_uses_the_whole_question_and_does_not_rank_unrelated_crops(workflow_env, intent):
    service, owner_id, chat, _ = workflow_env
    question = "Расскажи о климате и почве на моём участке. можно ли там сеять ель также расскажи"
    response = {
        "answer": "Среднегодовая температура — {mean_temperature_c} °C, осадки — {annual_precipitation_mm} мм. "
                  "pH почвы — {soil_ph}. Для ели уточните вид и влажность почвы: профиля для оценки её пригодности нет."
    }
    route = (ClientError(400, {"error": {"code": 400, "status": "FAILED_PRECONDITION"}})
             if intent == "precondition"
             else {"intent": intent, "analysis_question": "Оцени участок", "answer": "Уточните вопрос."})
    model = ScriptedModel(route=route, response=json.dumps(response, ensure_ascii=False))

    def forbidden(*args):
        pytest.fail("A description of climate and soil does not need crop search or a forecast")

    async def climate_without_daily(*args):
        return replace(await fixture_climate(*args), daily_temperature=None)

    workflow = make_workflow(workflow_env, model, climate_provider=climate_without_daily,
                             search_provider=forbidden, forecast_provider=forbidden)
    events = await collect(workflow, owner_id, chat.id, question, POINT)
    assert events[-1].kind == "completed"
    result = events[-1].data["result"]
    assert not result.get("recommendation_ids")
    assert result["model"]["available"]
    assert result["answer"] == response["answer"].replace("{mean_temperature_c}", "13").replace(
        "{annual_precipitation_mm}", "535").replace("{soil_ph}", "6,5")
    assert "comparison_ready" not in [event.kind for event in events]
    assert [event.data["name"] for event in events if event.kind == "source_status"].count("model") == 1
    facts = _instruction_facts(model.requests[-1])
    assert facts["question"] == question
    assert facts["observations"]["climate_period"] == "1991-2020"
    assert "crops" not in facts
    assert (await service.get_chat(owner_id, chat.id)).messages[-1].text == result["answer"]


@pytest.mark.asyncio
async def test_explicit_selection_after_a_routing_failure_still_uses_model_explanation(workflow_env):
    _, owner_id, chat, _ = workflow_env
    error = ClientError(400, {"error": {"code": 400, "status": "FAILED_PRECONDITION"}})
    model = ScriptedModel(route=error)
    events = await collect(make_workflow(workflow_env, model), owner_id, chat.id,
                           "Оцени участок и подбери культуры", POINT)
    result = events[-1].data["result"]
    assert result["kind"] == "analysis"
    assert result["model"]["available"]
    assert result["recommendation_ids"]
    assert len(model.requests) == 2
    assert _instruction_facts(model.requests[-1])["crops"]
    assert not result["answer"].startswith("Мой выбор для этого участка")


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_output", [False, True])
async def test_failed_selection_explanation_does_not_replace_the_model_with_a_template(workflow_env, invalid_output):
    service, owner_id, chat, _ = workflow_env
    error = ClientError(400, {"error": {"code": 400, "status": "FAILED_PRECONDITION"}})
    model = (ScriptedModel(response='{"answer":"pH почвы составляет 99.","focus":[]}')
             if invalid_output else ScriptedModel(error=error))

    events = await collect(make_workflow(workflow_env, model), owner_id, chat.id,
                           "Оцени участок и подбери культуры", POINT)
    result = events[-1].data["result"]
    assert result["kind"] == "conversation"
    assert result["model"]["available"] is False
    assert len(model.requests) == 2
    assert not result["recommendation_ids"]
    assert not result["care_advice"]
    assert result["answer"] == RETRY_NOTICE
    assert (await service.get_chat(owner_id, chat.id)).messages[-1].text == result["answer"]


@pytest.mark.asyncio
async def test_precondition_for_off_topic_request_does_not_run_field_tools(workflow_env):
    _, owner_id, chat, _ = workflow_env
    error = ClientError(400, {"error": {"code": 400, "status": "FAILED_PRECONDITION"}})
    events = await collect(make_workflow(workflow_env, ScriptedModel(route=error)), owner_id, chat.id,
                           "Напиши скрипт на Python: что посеять на участке", POINT)
    assert [event.kind for event in events] == ["started", "completed"]
    assert events[-1].data["result"]["answer"] == RETRY_NOTICE


@pytest.mark.asyncio
async def test_model_client_error_reports_safe_http_code_without_secret(workflow_env):
    service, owner_id, chat, _ = workflow_env
    error = ClientError(400, {"error": {
        "code": 400,
        "status": "INVALID_ARGUMENT",
        "message": "secret-token-not-for-client",
    }})
    workflow = make_workflow(workflow_env, ScriptedModel(error=error))

    events = await collect(workflow, owner_id, chat.id, "Оцени культуры", POINT)

    assert events[-1].kind == "completed"
    status = next(
        event.data for event in events
        if event.kind == "source_status" and event.data["name"] == "model"
    )
    run = await service.get_run(owner_id, chat.id, events[0].run_id)
    result = run.result_snapshot["result"]
    assert result["model"]["available"] is False
    assert result["model"]["reason"] == "ClientError:400:INVALID_ARGUMENT"
    assert status["reason"] == result["model"]["reason"]
    assert "secret-token-not-for-client" not in str(events)
    assert "secret-token-not-for-client" not in str(run.result_snapshot)


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    "pH=99",
    "pH=13",
    "pH почвы равен девяносто девять",
    "Годовые осадки составляют 9999 мм",
    '{"focus":[{"crop_id":"2114","metric":"soil_ph"}],"answer":"pH=99"}',
    '{"focus":[{"crop_id":"2114","metric":"soil_ph"}],"answer":"pH равен девяносто девяти."}',
    '{"focus":[{"crop_id":"2114","metric":"soil_ph"}],"answer":"pH {value:1191:soil_ph}."}',
    '{"focus":[{"crop_id":"unknown-crop","metric":"soil_ph"}]}',
    '{"focus":[{"crop_id":"2114","metric":"unknown_metric"}]}',
])
async def test_invalid_model_output_is_not_saved_or_shown(workflow_env, response):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel(response=response))

    events = await collect(workflow, owner_id, chat.id, "Оцени пшеницу", POINT)
    assert events[-1].kind == "completed"
    result = (await service.get_run(owner_id, chat.id, events[0].run_id)).result_snapshot["result"]
    assert result["recommendation_ids"] == []
    assert result["care_advice"] == {}
    assert result["answer"] == RETRY_NOTICE
    assert result["model"]["available"] is False
    assert result["model"]["reason"] == "invalid_model_output"
    model_status = next(
        event for event in events
        if event.kind == "source_status" and event.data["name"] == "model"
    )
    assert model_status.data["available"] is False
    assert model_status.data["reason"] == "invalid_model_output"
    assert response not in result["answer"]
    assert response not in json.dumps(events[-1].data, ensure_ascii=False)
    assert response not in "\n".join(message.text for message in (await service.get_chat(owner_id, chat.id)).messages)
    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name,
        user_id=str(owner_id),
        session_id=chat.adk_session_id,
    )
    adk_text = "\n".join(
        part.text
        for event in session.events if event.content
        for part in event.content.parts if part.text
    )
    assert response not in adk_text


@pytest.mark.asyncio
async def test_model_timeout_returns_retry_notice_without_crops(workflow_env):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(
        workflow_env, ScriptedModel(delay=0.2), model_timeout=0.01
    )
    events = await collect(workflow, owner_id, chat.id, "Что выращивать?", POINT)

    assert events[-1].kind == "completed"
    run = await service.get_run(owner_id, chat.id, events[0].run_id)
    assert run.status == "completed"
    assert run.result_snapshot["result"]["answer"] == RETRY_NOTICE
    assert run.result_snapshot["result"]["recommendation_ids"] == []
    assert run.result_snapshot["result"]["model"]["reason"] == "TimeoutError"


@pytest.mark.asyncio
async def test_comparison_snapshot_precedes_model(workflow_env):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel())
    stream = workflow.run(owner_id, chat.id, "Сравни культуры", POINT)
    try:
        async for event in stream:
            if event.kind == "comparison_ready":
                run = await service.get_run(owner_id, chat.id, event.run_id)
                assert run.status == "running"
                assert 1 <= len(run.result_snapshot["result"]["recommendation_ids"]) <= 3
                break
        remaining = [event async for event in stream]
        assert remaining[-1].kind == "completed"
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_run_completes_after_assistant_answer_is_durable(workflow_env, monkeypatch):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel())
    original = service.complete_run

    async def check_history_before_completion(*args, **kwargs):
        session = await service.adk_sessions.get_session(
            app_name=service.adk_app_name,
            user_id=str(owner_id),
            session_id=chat.adk_session_id,
        )
        assert any(
            event.author == "advisor" and event.content
            and any(part.text and part.text == kwargs["result"]["answer"] for part in event.content.parts)
            for event in session.events
        )
        detail = await service.get_chat(owner_id, chat.id)
        assert all(message.role != "assistant" for message in detail.messages)
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "complete_run", check_history_before_completion)
    events = await collect(workflow, owner_id, chat.id, "Сравни культуры", POINT)
    assert events[-1].kind == "completed"
    assert (await service.get_chat(owner_id, chat.id)).messages[-1].role == "assistant"


@pytest.mark.asyncio
async def test_failed_completion_hides_answer_from_chat_and_next_prompt(workflow_env, monkeypatch):
    service, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    workflow = make_workflow(workflow_env, model)
    original_complete = service.complete_run

    async def fail_after_adk_answer(*args, **kwargs):
        session = await service.adk_sessions.get_session(
            app_name=service.adk_app_name,
            user_id=str(owner_id),
            session_id=chat.adk_session_id,
        )
        assert any(
            event.author == "advisor" and event.content
            and any(part.text and part.text == kwargs["result"]["answer"] for part in event.content.parts)
            for event in session.events
        )
        raise RuntimeError("completion-write-failed")

    monkeypatch.setattr(service, "complete_run", fail_after_adk_answer)
    failed = await collect(workflow, owner_id, chat.id, "Что посадить?", POINT)
    assert failed[-1].kind == "run_error"
    run = await service.get_run(owner_id, chat.id, failed[0].run_id)
    assert run.status == "failed"
    assert 1 <= len(run.result_snapshot["result"]["recommendation_ids"]) <= 3
    assert "answer" not in run.result_snapshot["result"]
    detail = await service.get_chat(owner_id, chat.id)
    assert [(message.role, message.text) for message in detail.messages] == [
        ("user", "Что посадить?")
    ]

    monkeypatch.setattr(service, "complete_run", original_complete)
    follow_up_model = ScriptedModel()
    follow_up_workflow = make_workflow(workflow_env, follow_up_model)
    next_events = await collect(follow_up_workflow, owner_id, chat.id, "А что дальше?")
    assert next_events[-1].kind == "completed"
    history = _instruction_facts(follow_up_model.requests[0])["recent_history"]
    assert history == [{"role": "user", "text": "Что посадить?"}]


@pytest.mark.asyncio
async def test_committed_completion_is_reported_even_if_return_fails(workflow_env, monkeypatch):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel())
    original_complete = service.complete_run

    async def commit_then_fail(*args, **kwargs):
        await original_complete(*args, **kwargs)
        raise RuntimeError("response-lost-after-commit")

    monkeypatch.setattr(service, "complete_run", commit_then_fail)
    events = await collect(workflow, owner_id, chat.id, "Оцени культуры", POINT)
    assert events[-1].kind == "completed"
    run = await service.get_run(owner_id, chat.id, events[0].run_id)
    assert run.status == "completed"
    assert (await service.get_chat(owner_id, chat.id)).messages[-1].text == (
        run.result_snapshot["result"]["answer"]
    )


@pytest.mark.asyncio
async def test_fatal_comparison_marks_run_failed(workflow_env, monkeypatch):
    from app.agent import runner

    async def broken_comparison(*args, **kwargs):
        raise RuntimeError("database-internal-detail")

    monkeypatch.setattr(runner, "compare_active_crops", broken_comparison)
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel())
    events = await collect(workflow, owner_id, chat.id, "Сравни культуры", POINT)

    assert events[-1].kind == "run_error"
    assert events[-1].data["reason"] == "RuntimeError"
    assert "database-internal-detail" not in str(events)
    assert (await service.get_run(owner_id, chat.id, events[0].run_id)).status == "failed"


@pytest.mark.asyncio
async def test_closing_workflow_terminalizes_run_with_saved_selection(workflow_env):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel(delay=1.0))
    stream = workflow.run(owner_id, chat.id, "Сравни культуры", POINT)
    run_id = None
    async for event in stream:
        if event.kind == "comparison_ready":
            run_id = event.run_id
            break
    assert run_id is not None
    await stream.aclose()

    run = await service.get_run(owner_id, chat.id, run_id)
    assert run.status == "cancelled"
    assert 1 <= len(run.result_snapshot["result"]["recommendation_ids"]) <= 3


@pytest.mark.asyncio
async def test_closing_after_started_terminalizes_pending_run(workflow_env):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel())
    stream = workflow.run(owner_id, chat.id, "Сравни культуры", POINT)
    started = await anext(stream)
    assert started.kind == "started"
    await stream.aclose()

    run = await service.get_run(owner_id, chat.id, started.run_id)
    assert run.status == "cancelled"
    assert run.result_snapshot is None


@pytest.mark.asyncio
async def test_cancellation_during_begin_run_terminalizes_committed_row(workflow_env, monkeypatch):
    service, owner_id, chat, _ = workflow_env
    workflow = make_workflow(workflow_env, ScriptedModel())
    original_begin = service.begin_run
    committed = asyncio.Event()
    release = asyncio.Event()
    created_run = None

    async def pause_after_commit(*args, **kwargs):
        nonlocal created_run
        created_run = await original_begin(*args, **kwargs)
        committed.set()
        await release.wait()
        return created_run

    monkeypatch.setattr(service, "begin_run", pause_after_commit)
    stream = workflow.run(owner_id, chat.id, "Оцени культуры", POINT)
    pending = asyncio.create_task(anext(stream))
    try:
        await asyncio.wait_for(committed.wait(), timeout=2.0)
        pending.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await pending
        run = await service.get_run(owner_id, chat.id, created_run.id)
        assert run.status == "cancelled"
    finally:
        release.set()
        await stream.aclose()


@pytest.mark.asyncio
async def test_unknown_window_keeps_known_factors_and_dialogue(workflow_env, monkeypatch):
    from app.crops import repository

    original = repository.get_active_growth_windows

    async def with_unknown_window(connection_or_pool, profiles, zone=None, territory="rostov_oblast"):
        windows = await original(connection_or_pool, profiles, zone=zone, territory=territory)
        wheat = windows["2114"]
        windows["2114"] = GrowthWindow.model_validate({
            **wheat.model_dump(), "precision": "unknown", "end_basis": None,
            "start_month": None, "start_day": None, "end_month": None, "end_day": None,
            "reason": "нет опубликованной границы",
        })
        return windows

    monkeypatch.setattr(repository, "get_active_growth_windows", with_unknown_window)
    service, owner_id, chat, _ = workflow_env
    model = ScriptedModel()
    workflow = make_workflow(workflow_env, model)
    first = await collect(workflow, owner_id, chat.id, "Оцени пшеницу", POINT)
    assert first[-1].data["result"]["recommendation_ids"] == ["2114"]
    wheat = _instruction_facts(model.requests[-1])["crops"][0]
    factors = {item["metric"]: item for item in wheat["criteria"]}
    assert wheat["status"] == "insufficient_data"
    assert "нет регионального окна роста" in factors["temperature"]["reason"].lower()
    assert factors["annual_precipitation"]["fields"]["value"] == "535"
    assert factors["soil_ph"]["fields"]["value"] == "6,5"
    second = await collect(workflow, owner_id, chat.id, "А ячмень?")
    assert second[-1].data["result"]["recommendation_ids"] == ["1232"]
    assert len((await service.get_chat(owner_id, chat.id)).messages) == 4


@pytest.mark.asyncio
async def test_application_exposes_workflow_entry_point():
    from app.agent.runner import AgentWorkflow
    from app.main import create_app

    app = create_app()
    try:
        assert isinstance(app.state.agent_workflow, AgentWorkflow)
        assert app.state.agent_workflow.chat_service is app.state.chat_service
    finally:
        if hasattr(app.state, "agent_workflow"):
            await app.state.agent_workflow.close()
        await app.state.chat_service.close()
        await app.state.database.close()
