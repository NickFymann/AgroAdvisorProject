import json
from datetime import date, datetime, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from google.adk.models.llm_response import LlmResponse
from google.genai.types import Content, Part

from app.crops.growth_windows import GrowthWindow
from app.crops.repository import CropCriterion, CropProfile
from app.field_calendar import advisor, store
from app.geo import Point
from app.providers.nasa_power import ClimateData
from app.providers.open_meteo import ForecastData, ForecastDay
from app.providers.soilgrids import SoilData


@pytest.fixture
def field_data(monkeypatch):
    profile = CropProfile(
        id="2114",
        name_ru="Пшеница",
        scientific_name="Triticum aestivum",
        form="озимая",
        version="2026-01-01.1",
        criteria=[
            CropCriterion(
                metric="annual_precipitation", unit="mm", context="annual",
                optimal_min=400, optimal_max=700, absolute_min=300, absolute_max=850,
            ),
            CropCriterion(
                metric="soil_ph", unit="pH", context="soil_unspecified",
                optimal_min=6, optimal_max=7, absolute_min=5, absolute_max=8,
            ),
        ],
    )
    window = GrowthWindow(
        crop_id=profile.id, form=profile.form, precision="month",
        start_month=8, end_month=7, end_basis="harvest", version="2026-01-01.1",
    )
    owner_id = uuid4()
    field_id = uuid4()
    planting_id = uuid4()
    planting = store.Planting(
        id=planting_id, field_id=field_id, crop_id=profile.id, crop_name=profile.name_ru,
        crop_form=profile.form, harvest_year=2027, planned_sowing_date=date(2026, 8, 24),
        sown_date=None, stage=None, finished=False,
    )
    detail = store.PlantingDetail(
        field=store.Field(
            id=field_id, name="Северное", point=Point(lat=47.23, lon=39.72), plantings=[planting],
        ),
        planting=planting,
        tasks=[
            store.Task(id=uuid4(), title="Проверить семена", due_date=date(2026, 8, 20), completed=True),
            store.Task(id=uuid4(), title="Осмотреть участок", due_date=date(2026, 8, 25), completed=False),
        ],
        notes=[
            store.Note(id=uuid4(), text=f"Заметка {i}", created_at=datetime(2026, 8, 23, tzinfo=timezone.utc))
            for i in range(20)
        ],
        messages=[
            store.Message(
                id=uuid4(), role="user", text=f"Сообщение {i}",
                created_at=datetime(2026, 8, 23, tzinfo=timezone.utc),
            )
            for i in range(20)
        ],
        planned_weeks=[],
    )

    async def get_planting(pool, owner, planting):
        assert (owner, planting) == (owner_id, planting_id)
        return detail

    async def profiles(pool):
        return [profile.model_copy(update={"id": "1232", "form": "яровая"}), profile]

    async def growth_windows(pool, selected):
        assert selected == [profile]
        return {profile.id: window}

    async def climate(point, client, temperature_store):
        return ClimateData(
            source="NASA POWER", source_url="https://example.test/climate",
            available=True, period="1991-2020", mean_temperature_c=12,
            annual_precipitation_mm=600, monthly_precipitation_mm={},
            missing_months=(), complete_years=(), period_complete=True,
        )

    async def forecast(point, client):
        return ForecastData(
            source="Open-Meteo", source_url="https://example.test/forecast", available=True,
            timezone="Europe/Moscow", retrieved_at=datetime(2026, 8, 23, tzinfo=timezone.utc),
            days=(
                ForecastDay(date(2026, 8, 23), 25, 16, 0),
                ForecastDay(date(2026, 8, 24), 22, 16, 4),
                ForecastDay(date(2026, 8, 25), 21, 14, None),
            ),
            partial=True,
        )

    def soil(point):
        return SoilData(available=False, reason="nodata")

    monkeypatch.setattr(store, "get_planting", get_planting)
    monkeypatch.setattr(advisor, "get_active_profiles", profiles)
    monkeypatch.setattr(advisor, "get_active_growth_windows", growth_windows)
    monkeypatch.setattr(advisor, "demo_climate", climate)
    monkeypatch.setattr(advisor, "demo_forecast", forecast)
    monkeypatch.setattr(advisor, "demo_soil", soil)
    return owner_id, detail


@pytest.mark.parametrize(("harvest_year", "sowing"), [(2027, (8, 2026)), (1, (None, None))])
async def test_assessment_retains_regional_sowing_month_with_missing_soil(field_data, harvest_year, sowing):
    owner_id, detail = field_data
    detail.planting.harvest_year = harvest_year
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True)
        result = await service.assessment(None, owner_id, detail.planting.id)
    assert result.status == "insufficient"
    assert (result.sowing_month, result.sowing_year) == sowing
    assert "кислотность почвы" in result.summary


async def test_advisor_uses_recent_planting_history_and_stores_the_exchange(field_data, monkeypatch):
    owner_id, detail = field_data
    question, answer = "Что подготовить к посеву?", "Проверьте посевной материал."

    async def generate(instruction, payload):
        facts = json.loads(payload)
        assert facts["question"] == question
        assert facts["planting"]["sown_date"] is None
        assert facts["planting"]["stage"] is None
        assert facts["planting"]["crop_name"] == "Пшеница"
        assert any(task["completed"] for task in facts["tasks"])
        assert facts["notes"][-1]["text"] == "Заметка 19"
        assert facts["notes"][0]["text"] != "Заметка 0"
        assert facts["messages"][-1]["text"] == "Сообщение 19"
        assert facts["messages"][0]["text"] != "Сообщение 0"
        assert facts["forecast"]["partial"] is True
        assert facts["soil"]["available"] is False
        return json.dumps({"answer": answer})

    async def save_exchange(pool, owner, planting, submitted, reply):
        assert (owner, planting, submitted, reply) == (owner_id, detail.planting.id, question, answer)
        return [
            store.Message(
                id=uuid4(), role=role, text=text,
                created_at=datetime(2026, 8, 23, tzinfo=timezone.utc),
            )
            for role, text in [("user", submitted), ("assistant", reply)]
        ]

    monkeypatch.setattr(store, "save_exchange", save_exchange)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True, generate=generate)
        messages = await service.message(None, owner_id, detail.planting.id, question)
    assert [(message.role, message.text) for message in messages] == [("user", question), ("assistant", answer)]


async def test_advisor_does_not_save_model_answers_containing_null_characters(field_data, monkeypatch):
    owner_id, detail = field_data

    async def generate(instruction, payload):
        return json.dumps({"answer": "Проверьте\x00почву."})

    async def no_write(*_):
        pytest.fail("The invalid answer reached calendar storage")

    monkeypatch.setattr(store, "save_exchange", no_write)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True, generate=generate)
        with pytest.raises(HTTPException) as error:
            await service.message(None, owner_id, detail.planting.id, "Как проверить почву?")
    assert error.value.status_code == 429


async def test_offline_demo_answers_with_a_labeled_check_before_sowing(field_data, monkeypatch):
    owner_id, detail = field_data

    async def save_exchange(pool, owner, planting, question, answer):
        return answer

    monkeypatch.setattr(store, "save_exchange", save_exchange)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True)
        answer = await service.message(None, owner_id, detail.planting.id, "Что делать сейчас?")
    assert answer.startswith("Деморежим.")
    assert "семена" in answer.lower()


async def test_demo_week_checks_the_planting_only_after_its_recorded_sowing_date(field_data, monkeypatch):
    owner_id, detail = field_data
    detail.planting.sown_date = date(2026, 8, 26)

    async def get_week_plan(*_):
        return None

    async def save_week_plan(pool, owner, planting, start, tasks):
        return tasks

    monkeypatch.setattr(store, "get_week_plan", get_week_plan)
    monkeypatch.setattr(store, "save_week_plan", save_week_plan)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True)
        tasks = await service.weekly_plan(None, owner_id, detail.planting.id, date(2026, 8, 24))
    assert len(tasks) == 2
    assert all(date(2026, 8, 24) <= task.due_date <= date(2026, 8, 30) for task in tasks)
    assert "семена" in tasks[0].title.lower()
    assert "осмотреть посев" in tasks[1].title.lower()


async def test_demo_week_can_suggest_another_check_when_seed_checks_are_already_scheduled(field_data, monkeypatch):
    owner_id, detail = field_data
    for day in range(24, 31):
        detail.tasks.append(store.Task(
            id=uuid4(), title="Проверить семена перед посевом",
            due_date=date(2026, 8, day), completed=False,
        ))
    detail.tasks.sort(key=lambda task: task.due_date)

    async def get_week_plan(*_):
        return None

    async def save_week_plan(pool, owner, planting, start, tasks):
        return tasks

    monkeypatch.setattr(store, "get_week_plan", get_week_plan)
    monkeypatch.setattr(store, "save_week_plan", save_week_plan)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True)
        tasks = await service.weekly_plan(None, owner_id, detail.planting.id, date(2026, 8, 24))
    assert [task.title for task in tasks] == ["Проверить готовность почвы к посеву"]


@pytest.mark.parametrize(("instruction", "facts", "reply"), [
    pytest.param(
        advisor._MESSAGE_INSTRUCTION, {"question": "Когда проверить влажность?"}, {"answer": "Проверьте почву."},
        id="message",
    ),
    pytest.param(
        advisor._PLAN_INSTRUCTION,
        {"week_start": "2026-08-24", "week_end": "2026-08-30"},
        {"tasks": [{"title": "Проверить почву", "due_date": "2026-08-24"}]},
        id="weekly-plan",
    ),
])
async def test_live_advisor_asks_gemini_for_a_structured_response(monkeypatch, instruction, facts, reply):
    async def generate_content_async(model, request):
        config = request.config
        assert config.response_mime_type == "application/json"
        schema = config.response_json_schema
        assert schema["required"] == list(reply)
        assert schema["additionalProperties"] is False
        if "tasks" in reply:
            tasks = schema["properties"]["tasks"]
            assert (tasks["minItems"], tasks["maxItems"]) == (1, 5)
            assert set(tasks["items"]["required"]) == {"title", "due_date"}
        yield LlmResponse(content=Content(role="model", parts=[Part(text=json.dumps(reply))]))

    monkeypatch.setattr(advisor.Gemini, "generate_content_async", generate_content_async)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client)
        actual = await service.generate(instruction, json.dumps(facts))
    assert json.loads(actual) == reply


@pytest.mark.parametrize("plan", [
    {"tasks": [{"title": "Проверить влажность", "due_date": "2026-08-31"}]},
    {"tasks": [{"title": "Проверить влажность", "due_date": "2026-08-24T00:00:00"}]},
    {"tasks": [{"title": "   ", "due_date": "2026-08-24"}]},
    {"tasks": []},
])
async def test_weekly_plan_rejects_invalid_model_tasks_without_saving(field_data, monkeypatch, plan):
    owner_id, detail = field_data
    week = date(2026, 8, 24)

    async def get_week_plan(*_):
        return None

    async def no_write(*_):
        pytest.fail("Invalid tasks were written to the calendar")

    async def generate(instruction, payload):
        return json.dumps(plan)

    monkeypatch.setattr(store, "get_week_plan", get_week_plan)
    monkeypatch.setattr(store, "save_week_plan", no_write)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True, generate=generate)
        with pytest.raises(HTTPException) as error:
            await service.weekly_plan(None, owner_id, detail.planting.id, week)
    assert error.value.status_code == 429
    assert "попробуй чуть позже" in error.value.detail


async def test_weekly_plan_saves_validated_tasks_using_only_weather_inside_the_week(field_data, monkeypatch):
    owner_id, detail = field_data
    week = date(2026, 8, 24)

    async def get_week_plan(*_):
        return None

    async def generate(instruction, payload):
        facts = json.loads(payload)
        assert facts["week_start"] == "2026-08-24"
        assert facts["week_end"] == "2026-08-30"
        assert [day["date"] for day in facts["forecast"]["days"]] == ["2026-08-24", "2026-08-25"]
        return '{"tasks":[{"title":"  Проверить влажность  ","due_date":"2026-08-30"}]}'

    async def save_week_plan(pool, owner, planting, start, tasks):
        assert (owner, planting, start) == (owner_id, detail.planting.id, week)
        return tasks

    monkeypatch.setattr(store, "get_week_plan", get_week_plan)
    monkeypatch.setattr(store, "save_week_plan", save_week_plan)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True, generate=generate)
        tasks = await service.weekly_plan(None, owner_id, detail.planting.id, week)
    assert [task.model_dump() for task in tasks] == [
        {"title": "Проверить влажность", "due_date": date(2026, 8, 30)},
    ]


async def test_a_generated_week_is_returned_even_when_its_tasks_were_deleted(field_data, monkeypatch):
    owner_id, detail = field_data

    async def get_week_plan(pool, owner, planting, start):
        assert (owner, planting, start) == (owner_id, detail.planting.id, date(2026, 8, 24))
        return []

    async def generate(*_):
        pytest.fail("The model was called for a previously generated week")

    monkeypatch.setattr(store, "get_week_plan", get_week_plan)
    async with httpx.AsyncClient() as client:
        service = advisor.CalendarAdvisor(client=client, demo_mode=True, generate=generate)
        assert await service.weekly_plan(None, owner_id, detail.planting.id, date(2026, 8, 24)) == []
