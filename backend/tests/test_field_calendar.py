"""Exercise the calendar API and persistence against real PostgreSQL."""

import asyncio
from datetime import date
from uuid import UUID, uuid4

import httpx
import pytest

from app.db import database_url_from_env
from app.main import create_app


POINT = {"lat": 47.2357, "lon": 39.7015}


@pytest.fixture
async def calendar_app():
    app = create_app(database_url=database_url_from_env(), connection_timeout=10)
    database = app.state.database
    await database.migrate()
    pool = await database.pool()
    users = []
    wheat_id, barley_id = f"test-wheat-{uuid4()}", f"test-barley-{uuid4()}"
    async with pool.acquire() as connection:
        await connection.execute(
            """
            INSERT INTO crop_profiles (id, version, name_ru, form, scientific_name, active, criteria)
            VALUES ($1, '2026.1', 'Пшеница', 'озимая', 'Triticum aestivum', true, $3::jsonb),
                   ($2, '2026.1', 'Ячмень', NULL, 'Hordeum vulgare', true, $3::jsonb)
            """,
            wheat_id, barley_id,
            '[{"metric":"temperature","context":"growing_cycle","unit":"°C",'
            '"optimal_min":15,"optimal_max":25,"absolute_min":5,"absolute_max":35}]',
        )
    try:
        yield app, users, wheat_id, barley_id
    finally:
        async with pool.acquire() as connection:
            await connection.execute("DELETE FROM users WHERE id = ANY($1::uuid[])", users)
            await connection.execute(
                "DELETE FROM crop_profiles WHERE id = ANY($1::text[])", [wheat_id, barley_id]
            )
        await app.state.agent_workflow.close()
        await app.state.chat_service.close()
        await database.close()


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def register(client, users):
    response = await client.post(
        "/api/auth/register",
        json={"email": f"calendar-{uuid4()}@example.test", "password": "calendar-test-password"},
        headers={"Origin": "http://test"},
    )
    assert response.status_code == 201, response.text
    users.append(UUID(response.json()["id"]))
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client.cookies


async def add_field(client):
    response = await client.post("/api/fields", json={"point": POINT})
    assert response.status_code == 201, response.text
    return response.json()


async def add_planting(client, field, crop_id, year):
    response = await client.post(
        f"/api/fields/{field['id']}/plantings", json={"crop_id": crop_id, "harvest_year": year}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_calendar_restores_independent_plantings_and_field_names(calendar_app):
    app, users, wheat_id, barley_id = calendar_app
    async with client_for(app) as client:
        cookies = await register(client, users)
        first, second = await asyncio.gather(add_field(client), add_field(client))
        assert {first["name"], second["name"]} == {"Поле 1", "Поле 2"}
        field_path = f"/api/fields/{first['id']}"
        renamed = await client.patch(field_path, json={"name": "  Северное  "})
        assert renamed.status_code == 200 and renamed.json()["name"] == "Северное"
        wheat = await add_planting(client, first, wheat_id, 2027)
        barley = await add_planting(client, first, barley_id, 2027)
        assert (wheat["crop_name"], wheat["crop_form"]) == ("Пшеница", "озимая")
        assert (barley["crop_name"], barley["crop_form"]) == ("Ячмень", None)
        wheat_path = f"/api/plantings/{wheat['id']}"
        changed = await client.patch(wheat_path, json={
            "planned_sowing_date": "2026-09-11", "sown_date": "2026-09-13",
            "stage": "Всходы", "finished": True,
        })
        assert changed.status_code == 200 and changed.json()["finished"] is True
        assert (await client.patch(wheat_path, json={"sown_date": None})).status_code == 200
        task = await client.post(f"{wheat_path}/tasks", json={"title": "Осмотр", "due_date": "2026-10-04"})
        assert task.status_code == 201, task.text
        done = await client.patch(f"{wheat_path}/tasks/{task.json()['id']}", json={"completed": True})
        assert done.status_code == 200 and done.json()["completed"] is True
        note = await client.post(f"{wheat_path}/notes", json={"text": "Дождь после сева"})
        assert note.status_code == 201, note.text

    async with client_for(app) as reloaded:
        reloaded.cookies.update(cookies)
        fields = (await reloaded.get("/api/fields")).json()
        stored = next(field for field in fields if field["id"] == first["id"])
        assert (stored["name"], stored["point"]) == ("Северное", POINT)
        assert {item["id"] for item in stored["plantings"]} == {wheat["id"], barley["id"]}
        assert stored["plantings"][0]["harvest_year"] == 2027
        detail = (await reloaded.get(wheat_path)).json()
        assert detail["field"] == stored
        assert detail["planting"]["planned_sowing_date"] == "2026-09-11"
        assert detail["planting"]["sown_date"] is None
        assert detail["planting"]["stage"] == "Всходы"
        assert detail["planting"]["finished"] is True
        assert detail["tasks"] == [done.json()]
        assert detail["notes"] == [note.json()]
        other = (await reloaded.get(f"/api/plantings/{barley['id']}")).json()
        assert other["planting"]["planned_sowing_date"] is None
        assert other["planting"]["finished"] is False
        assert other["tasks"] == other["notes"] == []


async def test_calendar_validates_inputs_csrf_and_nested_ownership(calendar_app):
    app, users, wheat_id, barley_id = calendar_app
    async with client_for(app) as owner, client_for(app) as stranger:
        assert (await owner.get("/api/fields")).status_code == 401
        await register(owner, users)
        await register(stranger, users)
        assert (await owner.post("/api/fields", json={"point": POINT}, headers={"X-CSRF-Token": ""})).status_code == 403
        outside = await owner.post("/api/fields", json={"point": {"lat": 55.75, "lon": 37.61}})
        assert outside.status_code == 422
        assert outside.json()["detail"][0]["msg"].startswith("Точка вне Ростовской области.")
        field = await add_field(owner)
        field_path = f"/api/fields/{field['id']}"
        payload = {"crop_id": wheat_id, "harvest_year": 2027}
        unknown = await owner.post(f"{field_path}/plantings", json={**payload, "crop_id": "missing-crop"})
        assert unknown.status_code == 404
        assert unknown.json()["detail"] == "Культура не найдена в каталоге."
        planting = await add_planting(owner, field, wheat_id, 2027)
        sibling = await add_planting(owner, field, barley_id, 2027)
        planting_path = f"/api/plantings/{planting['id']}"
        invalid = await owner.patch(planting_path, json={"sown_date": "2026-02-29"})
        assert invalid.status_code == 422
        assert invalid.json()["detail"][0]["msg"] == "Укажите существующую дату в формате ГГГГ-ММ-ДД."
        assert (await owner.patch(planting_path, json={"finished": None})).status_code == 422
        task_data = {"title": "Проверить всходы", "due_date": "2026-11-17"}
        task = await owner.post(f"{planting_path}/tasks", json=task_data)
        assert task.status_code == 201, task.text
        sibling_task = f"/api/plantings/{sibling['id']}/tasks/{task.json()['id']}"
        missing_task = await owner.patch(sibling_task, json={"completed": True})
        assert missing_task.status_code == 404
        assert missing_task.json()["detail"] == "Задача не найдена."
        assert (await stranger.get("/api/fields")).json() == []
        for method, url, body in [
            ("PATCH", field_path, {"name": "Чужое поле"}),
            ("POST", f"{field_path}/plantings", payload),
            ("GET", planting_path, None),
            ("PATCH", planting_path, {"finished": True}),
            ("POST", f"{planting_path}/tasks", task_data),
            ("PATCH", f"{planting_path}/tasks/{task.json()['id']}", {"completed": True}),
            ("POST", f"{planting_path}/notes", {"text": "Чужая заметка"}),
        ]:
            assert (await stranger.request(method, url, json=body)).status_code == 404, url


async def test_week_plan_retries_keep_saved_tasks_and_chat_exchanges(calendar_app):
    app, users, wheat_id, _ = calendar_app
    async with client_for(app) as client:
        await register(client, users)
        field = await add_field(client)
        planting = await add_planting(client, field, wheat_id, 2027)
        path = f"/api/plantings/{planting['id']}"
        manual = await client.post(f"{path}/tasks", json={"title": "Осмотр", "due_date": "2026-12-03"})
        assert manual.status_code == 201, manual.text

        from app.field_calendar import store

        pool = await app.state.database.pool()
        args = (pool, users[0], UUID(planting["id"]))
        week = date(2026, 11, 30)
        first_tasks, second_tasks = await asyncio.gather(
            store.save_week_plan(*args, week, [store.TaskCreate(title="Отобрать пробы", due_date=week)]),
            store.save_week_plan(*args, week, [store.TaskCreate(title="Измерить влажность", due_date=week)]),
        )
        assert len(first_tasks) == 1 and first_tasks == second_tasks
        task_path = f"{path}/tasks/{first_tasks[0].id}"
        assert (await client.patch(task_path, json={"completed": True})).status_code == 200
        saved = await store.get_week_plan(*args, week)
        assert saved == await store.save_week_plan(*args, week, [])
        assert saved[0].completed is True

        first_pair = await store.save_exchange(*args, "Как сеять?", "Уточните состояние почвы.")
        second_pair = await store.save_exchange(*args, "Почва влажная", "Проверьте её спелость.")
        assert [(item.role, item.text) for item in second_pair] == [
            ("user", "Почва влажная"), ("assistant", "Проверьте её спелость.")
        ]
        detail = (await client.get(path)).json()
        assert detail["planned_weeks"] == ["2026-11-30"]
        assert detail["messages"] == [item.model_dump(mode="json") for item in first_pair + second_pair]
        assert len(detail["tasks"]) == 2
        assert next(task for task in detail["tasks"] if task["id"] == manual.json()["id"]) == manual.json()


@pytest.mark.parametrize("manual_first", [True, False], ids=["manual-first", "generated-first"])
async def test_matching_manual_and_weekly_tasks_keep_the_first_task(calendar_app, manual_first):
    from app.field_calendar import store

    app, users, wheat_id, _ = calendar_app
    async with client_for(app) as client:
        await register(client, users)
        field = await add_field(client)
        planting = await add_planting(client, field, wheat_id, 2027)
        path = f"/api/plantings/{planting['id']}"
        pool = await app.state.database.pool()
        args = (pool, users[0], UUID(planting["id"]))
        week = date(2026, 11, 30)
        proposal = store.TaskCreate(title="Проверить ВСХОДЫ", due_date=date(2026, 12, 3))
        manual_task = {"title": "Проверить всходы", "due_date": "2026-12-03"}

        if manual_first:
            assert await store.get_week_plan(*args, week) is None
            response = await client.post(f"{path}/tasks", json=manual_task)
            assert response.status_code == 201, response.text
            initial_id = response.json()["id"]
        else:
            [generated] = await store.save_week_plan(*args, week, [proposal])
            initial_id = str(generated.id)

        completed = await client.patch(f"{path}/tasks/{initial_id}", json={"completed": True})
        assert completed.status_code == 200 and completed.json()["completed"] is True

        if manual_first:
            assert await store.save_week_plan(*args, week, [proposal]) == []
            assert await store.get_week_plan(*args, week) == []
        else:
            response = await client.post(f"{path}/tasks", json=manual_task)
            assert response.status_code == 201 and response.json() == completed.json()

        detail = (await client.get(path)).json()
        assert detail["planned_weeks"] == ["2026-11-30"]
        assert detail["tasks"] == [completed.json()]
