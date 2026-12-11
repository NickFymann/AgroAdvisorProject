"""The dated demo snapshots travel through the ordinary chat workflow."""

import httpx
import pytest

from app.agent.runner import AgentWorkflow
from app.agent.dialogue import explicit_selection_route, local_route
from app.demo import demo_soil
from app.main import create_app
from app.geo import Point
from test_agent_workflow import DATA_NOTICE, ScriptedModel, collect, make_workflow, workflow_env


@pytest.mark.parametrize(("question", "expected"), [
    ("Привет!", "conversation"), ("Что ты умеешь?", "conversation"),
    ("Напиши скрипт для сравнения культур", "conversation"),
    ("Сравни фильмы про пшеницу", "conversation"), ("Что такое культура?", "conversation"),
    ("Зачем нужен севооборот?", "conversation"), ("Спасибо!", "conversation"),
    ("Как ухаживать за пшеницей?", "conversation"), ("Что можно выращивать?", "analysis"),
    ("Дай рекомендации по уходу за ячменём на моём участке", "conversation"),
    ("Подбери культуры и расскажи, как ухаживать за ними", "analysis"),
    ("Что посеять на моём участке и как ухаживать за посевами?", "analysis"),
    ("Что стоит посеять на этом участке и почему?", "analysis"),
    ("Что посоветуете вырастить?", "analysis"),
    ("Сравни культуры", "analysis"), ("А ячмень?", "analysis"),
    ("Какая кислотность почвы на моём участке?", "analysis"),
])
def test_offline_route_uses_agronomic_intent(question, expected):
    assert local_route(question, [])["intent"] == expected


@pytest.mark.parametrize("question", [
    "Что посеять на моём участке?",
    "Что можно выращивать?",
    "Подбери культуры для выбранного поля",
    "Помоги выбрать подходящую культуру",
    "Помоги оценить участок",
    "Проанализируй выбранное поле",
])
def test_explicit_selection_can_be_routed_without_the_model(question):
    result = explicit_selection_route(question)
    assert result is not None
    assert result["intent"] == "analysis"


@pytest.mark.parametrize("question", [
    "Привет",
    "Кто ты?",
    "Что ты умеешь?",
    "Ячмень",
    "Когда сеять ячмень?",
    "Как ухаживать за пшеницей?",
    "Почему выбран ячмень?",
    "Покажи карточку ячменя",
    "Напиши скрипт, который подскажет, что посеять на участке",
    "Сочини стих про то, что посеять на участке",
])
def test_explicit_selection_leaves_ambiguous_and_off_topic_turns_to_the_model(question):
    assert explicit_selection_route(question) is None


@pytest.mark.asyncio
async def test_barley_followups_use_the_previous_recommendation(workflow_env):
    service, owner, chat, workflows = workflow_env
    demo = AgentWorkflow(service, demo_mode=True)
    workflows.append(demo)
    point = Point(lat=47.25, lon=38.5)
    first = await collect(demo, owner, chat.id, "Подойдёт ли ячмень на этом участке?", point)
    assert set(first[-1].data["result"]["care_advice"]) == {"1232"}

    for question in ("Расскажи подробнее про ячмень", "Когда его сеять?", "Почему выбран ячмень?"):
        followup = await collect(demo, owner, chat.id, question)
        assert [event.kind for event in followup] == ["started", "completed"]
        reply = followup[-1].data["result"]
        assert reply["kind"] == "conversation" and "recommendation_ids" not in reply
        assert reply["answer"] != first[-1].data["result"]["answer"]
        if "сеять" in question:
            assert "март" in reply["answer"]

    # Even an analysis route must not attach a second card to this clarification.
    analytical = make_workflow(workflow_env, ScriptedModel())
    question = "Почему для выращивания подходит именно ячмень?"
    followup = (await collect(analytical, owner, chat.id, question))[-1].data["result"]
    assert followup["model"]["available"] and followup["care_advice"] == {}
    reshown = (await collect(demo, owner, chat.id, "Покажи карточку ячменя"))[-1].data["result"]
    assert set(reshown["care_advice"]) == {"1232"}
    other = await collect(demo, owner, chat.id, "Подойдёт ли ячмень на этом участке?", Point(lat=47.8, lon=42.2))
    assert set(other[-1].data["result"]["care_advice"]) == {"1232"}


@pytest.mark.asyncio
async def test_demo_endpoint_identifies_the_fixed_scenarios(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "1")
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/demo")

    assert response.status_code == 200
    payload = response.json()
    assert payload["enabled"] is True
    assert payload["as_of"] == "2026-12-01"
    assert payload["scenarios"]["west_field"] == {"lat": 47.25, "lon": 38.5}
    assert payload["scenarios"]["north_field"] == {"lat": 49.1, "lon": 41.0}
    assert payload["scenarios"]["rostov_urban"] == {"lat": 47.2357, "lon": 39.7015}
    await app.state.agent_workflow.close()
    await app.state.chat_service.close()
    await app.state.database.close()


def test_neighbor_click_labels_the_fixed_soil_fixture_point() -> None:
    soil = demo_soil(Point(lat=47.29, lon=38.52))
    assert soil.available is True
    assert soil.ph.value == 7.1
    assert "47.25, 38.5" in soil.source
    assert "может отличаться" in soil.source


@pytest.mark.asyncio
async def test_demo_fields_and_spruce_reply_uses_the_demo_observations(workflow_env):
    service, owner, chat, workflows = workflow_env
    demo = AgentWorkflow(service, demo_mode=True)
    workflows.append(demo)

    events = await collect(
        demo, owner, chat.id,
        "Расскажи о климате и почве на моём участке. можно ли там сеять ель также расскажи",
        Point(lat=47.25, lon=38.5),
    )
    result = events[-1].data["result"]
    assert result["model"]["available"]
    assert "1991-2020" in result["answer"]
    assert "7,1" in result["answer"]
    assert "ели" in result["answer"].lower()
    assert not result.get("recommendation_ids")
    assert not any(event.kind == "comparison_ready" for event in events)


@pytest.mark.asyncio
async def test_demo_workflow_persists_daily_series_and_explains_winter_season(
    workflow_env, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    async def forbidden_http(*args, **kwargs):
        raise AssertionError("demo mode made an outbound HTTP request")

    monkeypatch.setattr(httpx.AsyncClient, "get", forbidden_http)
    service, owner_id, chat, workflows = workflow_env
    workflow = AgentWorkflow(service)
    workflows.append(workflow)
    assert workflow.demo_mode is True

    events = await collect(
        workflow, owner_id, chat.id, "Какое окно роста у озимой пшеницы?", Point(lat=47.25, lon=38.5)
    )
    assert events[-1].kind == "completed"
    assert {event.kind for event in events} >= {"started", "source_status", "comparison_ready", "completed"}
    statuses = {event.data["name"]: event.data for event in events if event.kind == "source_status"}
    assert set(statuses) == {"climate", "forecast", "soil", "crop_search", "model"}
    assert all(status["available"] for status in statuses.values()), statuses
    run = await service.get_run(owner_id, chat.id, events[0].run_id)
    result = run.result_snapshot["result"]
    assert result["demo"] == {"enabled": True, "as_of": "2026-12-01", "scenario": "west_field"}
    assert result["recommendation_ids"] == ["2114"]
    assert result["care_advice"] == {}
    assert [day["date"] for day in result["forecast"]["days"]] == [
        "2026-11-29", "2026-11-30", "2026-12-01"
    ]
    assert "Ростова-на-Дону" in result["forecast"]["source"]
    assert "47.235, 39.717" in result["forecast"]["source"]
    assert result["model"] == {"name": "demo-fixture-model", "available": True, "reason": None}
    assert "августа предыдущего года" in result["answer"]
    assert "июля года урожая" in result["answer"]
    pool = await service.repository.database.pool()
    async with pool.acquire() as connection:
        rows = await connection.fetchval(
            "SELECT count(*) FROM temperature_daily WHERE data_version = $1",
            "demo-monthly-expanded-2026-12-01.1",
        )
        complete = await connection.fetchval(
            "SELECT bool_or(complete) FROM temperature_loads WHERE data_version = $1",
            "demo-monthly-expanded-2026-12-01.1",
        )
    assert rows == 11323
    assert complete is True


@pytest.mark.asyncio
async def test_demo_unknown_window_keeps_rainfall_and_soil_assessments(
    workflow_env, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "1")
    service, owner_id, chat, workflows = workflow_env
    workflow = AgentWorkflow(service)
    workflows.append(workflow)

    events = await collect(
        workflow, owner_id, chat.id, "Что с подсолнечником?", Point(lat=49.1, lon=41.0)
    )
    assert events[-1].kind == "completed"
    run = await service.get_run(owner_id, chat.id, events[0].run_id)
    result = run.result_snapshot["result"]
    assert result["demo"]["scenario"] == "north_field"
    assert result["recommendation_ids"] == ["1191"]
    assert result["care_advice"] == {}
    assert result["model"]["available"], result["model"]
    assert "нет регионального окна роста" in result["answer"].lower()


@pytest.mark.asyncio
async def test_demo_ph_question_explains_sunflower_soil_value(
    workflow_env, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "1")
    service, owner_id, chat, workflows = workflow_env
    workflow = AgentWorkflow(service)
    workflows.append(workflow)

    events = await collect(
        workflow, owner_id, chat.id,
        "Какой pH почвы у подсолнечника?", Point(lat=49.1, lon=41.0),
    )
    assert events[-1].kind == "completed"
    result = (await service.get_run(
        owner_id, chat.id, events[0].run_id
    )).result_snapshot["result"]
    assert "Подсолнечник: pH почвы — 6,9" in result["answer"]
    assert result["care_advice"] == {}
    assert "Окно роста" not in result["answer"]


@pytest.mark.asyncio
async def test_demo_urban_point_reports_soil_nodata_without_losing_climate(
    workflow_env, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "1")
    service, owner_id, chat, workflows = workflow_env
    workflow = AgentWorkflow(service)
    workflows.append(workflow)

    events = await collect(
        workflow, owner_id, chat.id, "Что можно выращивать?",
        Point(lat=47.2357, lon=39.7015),
    )
    assert events[-1].kind == "completed"
    result = (await service.get_run(owner_id, chat.id, events[0].run_id)).result_snapshot["result"]
    assert result["kind"] == "conversation"
    assert result["answer"] == DATA_NOTICE
    assert result["demo"]["scenario"] == "rostov_urban"
    assert result["demo"]["enabled"] is True
    assert result["sources"]["climate"]["available"] is True
    assert result["sources"]["forecast"]["available"] is True
    assert result["sources"]["soil"]["available"] is False
    assert result["sources"]["soil"]["reason"] == "nodata"
    assert result["recommendation_ids"] == []
    assert result["care_advice"] == {}
    assert "model" not in result
    assert not any(event.kind == "comparison_ready" for event in events)
    assert not any(
        event.kind == "source_status" and event.data["name"] == "model"
        for event in events
    )
