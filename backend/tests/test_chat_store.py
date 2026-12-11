"""Persistent, owner-scoped conversations backed by real PostgreSQL and ADK."""

import asyncio
import json
from uuid import uuid4

import asyncpg
import httpx
import pytest
from google.adk.events import Event, EventActions
from google.genai import types

from app.auth import hash_password
from app.chats import repository as chats_repository
from app.chats.service import ChatNotFound, ChatService
from app.db import Database, database_url_from_env
from app.geo import Point
from app.main import create_app


@pytest.fixture
async def store_env():
    database = Database(database_url_from_env(), connection_timeout=10)
    await database.migrate()
    service = ChatService(database)
    users = []
    sessions = []
    try:
        yield database, service, users, sessions
    finally:
        for user_id, session_id in sessions:
            try:
                await service.adk_sessions.delete_session(
                    app_name=service.adk_app_name,
                    user_id=str(user_id),
                    session_id=session_id,
                )
            except Exception:
                pass
        if users:
            pool = await database.pool()
            async with pool.acquire() as connection:
                await connection.execute("DELETE FROM users WHERE id = ANY($1::uuid[])", users)
        await service.close()
        await database.close()


async def add_user(database: Database, users: list, password: str = "test-secret"):
    user_id = uuid4()
    username = f"chat-test-{user_id.hex}"
    pool = await database.pool()
    async with pool.acquire() as connection:
        await connection.execute(
            "INSERT INTO users (id, username, password_hash) VALUES ($1, $2, $3)",
            user_id,
            username,
            hash_password(password),
        )
    users.append(user_id)
    return user_id, username


async def login(client: httpx.AsyncClient, username: str) -> str:
    response = await client.post(
        "/api/auth/login",
        json={"username": username, "password": "test-secret"},
        headers={"Origin": "http://test"},
    )
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


async def close_app(app):
    await app.state.chat_service.close()
    await app.state.database.close()


async def append_history_turn(service, owner_id, chat, run, metadata=True):
    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name, user_id=str(owner_id), session_id=chat.adk_session_id,
    )
    invocation_id = str(uuid4())
    run_metadata = {"chat_run_id": str(run.id)} if metadata else None
    question = Event(
        author="user", invocation_id=invocation_id, custom_metadata=run_metadata,
        content=types.Content(role="user", parts=[types.Part(text=run.question)]),
    )
    reply = Event(
        author="advisor", invocation_id=invocation_id, custom_metadata=run_metadata,
        content=types.Content(role="model", parts=[types.Part(text=f"Ответ: {run.question}")]),
    )
    await service.adk_sessions.append_event(session, question)
    await service.adk_sessions.append_event(session, reply)
    await service.complete_run(owner_id, chat.id, run.id, result={"answer": f"Ответ: {run.question}"})
    return question.id, reply.id


@pytest.mark.asyncio
async def test_rollback_preserves_user_message_and_replacement_uses_its_original_point(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    other_owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))

    before = await service.begin_run(owner_id, chat.id, "Первый вопрос")
    before_ids = await append_history_turn(service, owner_id, chat, before)
    target = await service.begin_run(owner_id, chat.id, "Второй вопрос")
    target_user, target_reply = await append_history_turn(service, owner_id, chat, target, metadata=False)
    shown = await service.get_chat(owner_id, chat.id)
    later = await service.begin_run(owner_id, chat.id, "Третий вопрос", Point(lat=47.24, lon=39.7))
    await append_history_turn(service, owner_id, chat, later)

    with pytest.raises(chats_repository.RunConflict, match="chat history has changed"):
        await service.rollback_history(
            owner_id, chat.id, target_user, shown.history_version, expected_updated_at=shown.updated_at,
        )
    with pytest.raises(chats_repository.RunConflict, match="chat history has changed"):
        await service.claim_run(
            owner_id, chat.id, "Исправленный вопрос", None, "stale-key",
            replace_message_id=target_user, history_version=shown.history_version,
            expected_updated_at=shown.updated_at,
        )

    for rejected_owner, rejected_event in [(other_owner_id, target_user), (owner_id, target_reply)]:
        with pytest.raises(ChatNotFound):
            await service.rollback_history(rejected_owner, chat.id, rejected_event, 0)

    rolled_back = await service.rollback_history(owner_id, chat.id, target_user, 0)
    assert rolled_back.history_version == 1
    assert rolled_back.point is None
    assert [message.id for message in rolled_back.messages] == [*before_ids, target_user]
    assert [run.id for run in rolled_back.runs] == [before.id]
    with pytest.raises(ChatNotFound):
        await service.get_run(owner_id, chat.id, later.id)

    with pytest.raises(chats_repository.RunConflict, match="chat history has changed"):
        await service.rollback_history(owner_id, chat.id, target_user, 0)

    replacement, created = await service.claim_run(
        owner_id, chat.id, "Исправленный вопрос", None, "replacement-key",
        replace_message_id=target_user, history_version=1, expected_updated_at=rolled_back.updated_at,
    )
    assert created and replacement.point is None and replacement.history_version == 2
    replay, created = await service.claim_run(
        owner_id, chat.id, "Исправленный вопрос", None, "replacement-key",
        replace_message_id=target_user, history_version=1, expected_updated_at=rolled_back.updated_at,
    )
    assert not created and replay.id == replacement.id
    with pytest.raises(chats_repository.RunConflict, match="active run"):
        await service.rollback_history(owner_id, chat.id, before_ids[0], 2)

    replacement_ids = await append_history_turn(service, owner_id, chat, replacement)
    reread = await service.get_chat(owner_id, chat.id)
    assert reread.history_version == 2
    assert [message.id for message in reread.messages] == [*before_ids, *replacement_ids]
    assert [run.id for run in reread.runs] == [replacement.id, before.id]
    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name, user_id=str(owner_id), session_id=chat.adk_session_id,
    )
    assert [event.id for event in session.events] == [*before_ids, *replacement_ids]


@pytest.mark.asyncio
async def test_replacement_uses_target_point_and_removes_runs_without_messages(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    original_point = Point(lat=47.24, lon=39.7)
    target = await service.begin_run(owner_id, chat.id, "Какая почва?", original_point)
    target_user, _ = await append_history_turn(service, owner_id, chat, target)
    later, _ = await service.claim_run(
        owner_id, chat.id, "Что посеять?", Point(lat=47.25, lon=38.5), "removed-key",
    )
    await service.fail_run(owner_id, chat.id, later.id)

    replacement, created = await service.claim_run(
        owner_id, chat.id, target.question, None, "regenerate-key",
        replace_message_id=target_user, history_version=0,
    )
    detail = await service.get_chat(owner_id, chat.id)
    assert created and replacement.point == original_point == detail.point
    assert detail.history_version == 1
    assert detail.messages == ()
    assert [run.id for run in detail.runs] == [replacement.id]

    with pytest.raises(chats_repository.RunConflict, match="request was removed from chat history"):
        await service.claim_run(owner_id, chat.id, later.question, later.point, "removed-key")

    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name, user_id=str(owner_id), session_id=chat.adk_session_id,
    )
    with pytest.raises(ChatNotFound):
        await service.adk_sessions.append_event(session, Event(
            author="user", invocation_id=str(uuid4()),
            content=types.Content(role="user", parts=[types.Part(text=later.question)]),
            actions=EventActions(state_delta={"temp:run_id": str(later.id), "temp:chat_id": str(chat.id)}),
        ))
    assert (await service.get_chat(owner_id, chat.id)).messages == ()


@pytest.mark.asyncio
async def test_chat_survives_backend_restart(store_env):
    database, _, users, sessions = store_env
    user_id, username = await add_user(database, users)
    question = "Что посадить? Вот моя запись: https://farmer.example/notes"
    old_answer = (
        "Предварительное сравнение для точки 47,2, 39,7 по модельным данным.\n"
        "Культуры: Пшеница — в оптимуме.\n"
        "Пшеница: годовые осадки — 531,920333333333 mm; оптимум 450–700 mm; "
        "допустимый диапазон 300–900 mm; в оптимуме. Период: 1991-2020; "
        "Источник критерия: https://old.example/data."
    )
    saved_answer = "Пшеница: годовые осадки — 531,92 мм — в оптимуме."
    legacy_snapshot = {
        "result": {
            "answer": old_answer,
            "assessments": [{"crop_id": "2114", "name_ru": "Пшеница", "profile_version": "v1"}],
            "snippets": [{"source_url": "https://old.example/data"}],
            "forecast": {"available": True, "days": [], "source_url": "https://old.example/weather"},
        },
        "growth_windows": {"2114": {"version": "v1"}},
        "data_versions": {"crop": "v1"},
    }
    first_app = create_app(database_url=database.database_url)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=first_app), base_url="http://test"
        ) as first_client:
            csrf = await login(first_client, username)
            created = await first_client.post(
                "/api/chats",
                headers={"Origin": "http://test", "X-CSRF-Token": csrf},
            )
            assert created.status_code == 201, created.text
            chat_id = created.json()["id"]
            sessions.append((user_id, created.json()["adk_session_id"]))

            service = first_app.state.chat_service
            session = await service.adk_sessions.get_session(
                app_name=service.adk_app_name,
                user_id=str(user_id),
                session_id=created.json()["adk_session_id"],
            )
            await service.adk_sessions.append_event(
                session,
                Event(
                    author="user",
                    invocation_id=str(uuid4()),
                    content=types.Content(role="user", parts=[types.Part(text=question)]),
                ),
            )
            session = await service.adk_sessions.get_session(
                app_name=service.adk_app_name,
                user_id=str(user_id),
                session_id=created.json()["adk_session_id"],
            )
            await service.adk_sessions.append_event(
                session,
                Event(
                    author="advisor",
                    invocation_id=str(uuid4()),
                    content=types.Content(role="model", parts=[types.Part(text=old_answer)]),
                ),
            )
            run = await service.begin_run(
                user_id,
                chat_id,
                question,
                Point(lat=47.2357, lon=39.7015),
            )
            duplicate = Event(
                author="advisor", invocation_id=str(uuid4()),
                custom_metadata={"kind": "completed", "chat_run_id": str(run.id), "data": legacy_snapshot},
            )
            await service.adk_sessions.append_event(session, duplicate)
            async with (await database.pool()).acquire() as conn:
                await conn.execute(
                    "UPDATE chat_runs SET result_snapshot = $1::jsonb, status = 'completed' WHERE id = $2",
                    json.dumps(legacy_snapshot), run.id,
                )
            # Repeated upgrades retain primary history and remove only generated duplicates.
            await database.migrate()
            await database.migrate()
            async with (await database.pool()).acquire() as conn:
                assert await conn.fetchval(
                    "SELECT event_data#>>'{custom_metadata,kind}' = 'completed' "
                    "AND NOT ((event_data->'custom_metadata') ? 'data') FROM events WHERE id = $1",
                    duplicate.id,
                )
            session_cookie = first_client.cookies
    finally:
        await close_app(first_app)

    second_app = create_app(database_url=database.database_url)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=second_app),
            base_url="http://test",
            cookies=session_cookie,
        ) as second_client:
            response = await second_client.get(f"/api/chats/{chat_id}")
            assert response.status_code == 200, response.text
            detail = response.json()
            assert detail["point"] == {"lat": 47.2357, "lon": 39.7015}
            assert [
                {key: value for key, value in message.items() if key != "id"}
                for message in detail["messages"]
            ] == [
                {"role": "user", "text": question, "run_id": None},
                {"role": "assistant", "text": saved_answer, "run_id": str(run.id)},
            ]
            assert len({message["id"] for message in detail["messages"]}) == 2
            assert len(detail["runs"]) == 1
            assert detail["runs"][0]["status"] == "completed"
            assert detail["runs"][0]["result_snapshot"] == {"result": {
                "kind": "analysis", "answer": saved_answer, "recommendation_ids": ["2114"],
                "forecast": {"available": True, "days": []},
            }}
    finally:
        await close_app(second_app)


@pytest.mark.asyncio
async def test_chat_detail_excludes_adk_thought_parts(store_env):
    database, _, users, sessions = store_env
    user_id, username = await add_user(database, users)
    app = create_app(database_url=database.database_url)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            csrf = await login(client, username)
            created = await client.post(
                "/api/chats", headers={"Origin": "http://test", "X-CSRF-Token": csrf}
            )
            assert created.status_code == 201, created.text
            chat_id = created.json()["id"]
            session_id = created.json()["adk_session_id"]
            sessions.append((user_id, session_id))
            service = app.state.chat_service
            session = await service.adk_sessions.get_session(
                app_name=service.adk_app_name,
                user_id=str(user_id),
                session_id=session_id,
            )
            await service.adk_sessions.append_event(
                session,
                Event(
                    author="advisor",
                    invocation_id=str(uuid4()),
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(text="draft", thought=True),
                            types.Part(text="final"),
                        ],
                    ),
                ),
            )

            detail = await client.get(f"/api/chats/{chat_id}")
            assert detail.status_code == 200, detail.text
            message, = detail.json()["messages"]
            assert message["id"]
            assert {key: value for key, value in message.items() if key != "id"} == {
                "role": "assistant", "text": "final", "run_id": None,
            }
    finally:
        await close_app(app)


@pytest.mark.asyncio
async def test_chat_detail_hides_answer_from_failed_run(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    failed = await service.begin_run(
        owner_id, chat.id, "Failed question", Point(lat=47.2357, lon=39.7015)
    )
    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name,
        user_id=str(owner_id),
        session_id=chat.adk_session_id,
    )
    await service.adk_sessions.append_event(
        session,
        Event(
            author="advisor",
            invocation_id=str(uuid4()),
            content=types.Content(role="model", parts=[types.Part(text="Failed answer")]),
            custom_metadata={"chat_run_id": str(failed.id)},
        ),
    )
    await service.fail_run(owner_id, chat.id, failed.id)

    completed = await service.begin_run(owner_id, chat.id, "Completed question")
    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name,
        user_id=str(owner_id),
        session_id=chat.adk_session_id,
    )
    await service.adk_sessions.append_event(
        session,
        Event(
            author="advisor",
            invocation_id=str(uuid4()),
            content=types.Content(role="model", parts=[types.Part(text="Completed answer")]),
            custom_metadata={"chat_run_id": str(completed.id)},
        ),
    )
    before_completion = await service.get_chat(owner_id, chat.id)
    assert before_completion.messages == ()
    await service.complete_run(
        owner_id, chat.id, completed.id,
        result={},
    )

    detail = await service.get_chat(owner_id, chat.id)
    assert [message.text for message in detail.messages] == ["Completed answer"]
    assert [message.run_id for message in detail.messages] == [str(completed.id)]
    assert {run.status for run in detail.runs} == {"failed", "completed"}


@pytest.mark.asyncio
async def test_chat_detail_filters_answers_older_than_run_list_limit(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    old_run = await service.begin_run(
        owner_id, chat.id, "Old question", Point(lat=47.2357, lon=39.7015)
    )
    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name,
        user_id=str(owner_id),
        session_id=chat.adk_session_id,
    )
    await service.adk_sessions.append_event(
        session,
        Event(
            author="advisor",
            invocation_id=str(uuid4()),
            content=types.Content(role="model", parts=[types.Part(text="Old answer")]),
            custom_metadata={"chat_run_id": str(old_run.id)},
        ),
    )
    await service.complete_run(
        owner_id, chat.id, old_run.id,
        result={"kind": "analysis", "recommendation_ids": ["1232"],
                "care_advice": {"1232": "Осмотрите всходы ячменя."}},
    )
    old_failed = await service.begin_run(owner_id, chat.id, "Old failed question")
    session = await service.adk_sessions.get_session(
        app_name=service.adk_app_name,
        user_id=str(owner_id),
        session_id=chat.adk_session_id,
    )
    await service.adk_sessions.append_event(
        session,
        Event(
            author="advisor",
            invocation_id=str(uuid4()),
            content=types.Content(role="model", parts=[types.Part(text="Old failed answer")]),
            custom_metadata={"chat_run_id": str(old_failed.id)},
        ),
    )
    await service.fail_run(owner_id, chat.id, old_failed.id)
    for index in range(20):
        run = await service.begin_run(owner_id, chat.id, f"New question {index}")
        await service.fail_run(owner_id, chat.id, run.id)

    detail = await service.get_chat(owner_id, chat.id)
    assert len(detail.runs) == 20
    assert all(run.id != old_run.id for run in detail.runs)
    assert all(run.id != old_failed.id for run in detail.runs)
    assert [message.text for message in detail.messages] == ["Old answer"]
    assert detail.messages[0].recommendation_ids == ["1232"]
    assert detail.messages[0].care_advice == {"1232": "Осмотрите всходы ячменя."}
    assert detail.messages[0].point == {"lat": 47.2357, "lon": 39.7015}


@pytest.mark.asyncio
async def test_cannot_read_another_users_chat_or_run(store_env):
    database, service, users, sessions = store_env
    owner_id, owner_name = await add_user(database, users)
    outsider_id, outsider_name = await add_user(database, users)
    app = create_app(database_url=database.database_url)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as owner_client, httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as outsider_client:
            csrf = await login(owner_client, owner_name)
            await login(outsider_client, outsider_name)
            created = await owner_client.post(
                "/api/chats",
                headers={"Origin": "http://test", "X-CSRF-Token": csrf},
            )
            assert created.status_code == 201, created.text
            chat_id = created.json()["id"]
            sessions.append((owner_id, created.json()["adk_session_id"]))
            run = await service.begin_run(
                owner_id, chat_id, "Сравни культуры", Point(lat=47.2357, lon=39.7015)
            )

            response = await outsider_client.get(f"/api/chats/{chat_id}")
            assert response.status_code == 404
            assert (await outsider_client.get("/api/chats")).json() == []
            with pytest.raises(ChatNotFound):
                await service.get_run(outsider_id, chat_id, run.id)
    finally:
        await close_app(app)


@pytest.mark.asyncio
async def test_follow_up_uses_saved_point_and_invalid_point_does_not_replace_it(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    point = Point(lat=47.2357, lon=39.7015)
    first = await service.begin_run(owner_id, chat.id, "Оцени пшеницу", point)
    assert first.point == point
    await service.complete_run(
        owner_id, chat.id, first.id,
        result={},
    )
    second = await service.begin_run(owner_id, chat.id, "А ячмень?")
    assert second.point == point
    with pytest.raises(ValueError, match="outside"):
        await service.begin_run(
            owner_id, chat.id, "А в Москве?", Point(lat=55.7558, lon=37.6173)
        )
    detail = await service.get_chat(owner_id, chat.id)
    assert detail.point == point
    assert len(detail.runs) == 2


@pytest.mark.asyncio
async def test_location_free_run_survives_selection_and_replay(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))

    greeting, created = await service.claim_run(owner_id, chat.id, "Привет", None, "hello")
    assert created and greeting.point is None
    assert (await service.get_chat(owner_id, chat.id)).point is None
    await service.complete_run(
        owner_id, chat.id, greeting.id, result={"kind": "conversation", "answer": "Здравствуйте!"},
    )
    point = Point(lat=47.2357, lon=39.7015)
    analysis = await service.begin_run(owner_id, chat.id, "Что посадить здесь?", point)
    assert analysis.point == point

    replay, created = await service.claim_run(owner_id, chat.id, "Привет", None, "hello")
    assert not created and replay.id == greeting.id and replay.point is None
    assert (await service.get_chat(owner_id, chat.id)).point == point
    with pytest.raises(chats_repository.RunConflict):
        await service.claim_run(owner_id, chat.id, "Привет", point, "hello")
    async with (await database.pool()).acquire() as connection:
        with pytest.raises(asyncpg.CheckViolationError):
            await connection.execute(
                "UPDATE chat_runs SET original_lat = 47 WHERE id = $1", greeting.id
            )


@pytest.mark.asyncio
async def test_follow_up_moves_chat_to_front_of_list(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    first_chat = await service.create_chat(owner_id)
    sessions.append((owner_id, first_chat.adk_session_id))
    first_run = await service.begin_run(
        owner_id, first_chat.id, "Начальный вопрос", Point(lat=47.2357, lon=39.7015)
    )
    await service.fail_run(owner_id, first_chat.id, first_run.id)
    second_chat = await service.create_chat(owner_id)
    sessions.append((owner_id, second_chat.adk_session_id))
    async with (await database.pool()).acquire() as connection:
        await connection.execute(
            "UPDATE chats SET updated_at = '2000-01-01' WHERE id = $1", first_chat.id
        )

    assert (await service.list_chats(owner_id))[0].id == second_chat.id
    await service.begin_run(owner_id, first_chat.id, "А ячмень?")
    assert (await service.list_chats(owner_id))[0].id == first_chat.id


@pytest.mark.asyncio
async def test_completed_run_moves_chat_to_front_of_list(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    first_chat = await service.create_chat(owner_id)
    sessions.append((owner_id, first_chat.adk_session_id))
    run = await service.begin_run(
        owner_id, first_chat.id, "Начальный вопрос", Point(lat=47.2357, lon=39.7015)
    )
    second_chat = await service.create_chat(owner_id)
    sessions.append((owner_id, second_chat.adk_session_id))
    async with (await database.pool()).acquire() as connection:
        await connection.execute(
            "UPDATE chats SET updated_at = '2000-01-01' WHERE id = $1", first_chat.id
        )

    assert (await service.list_chats(owner_id))[0].id == second_chat.id
    await service.complete_run(
        owner_id, first_chat.id, run.id,
        result={},
    )
    assert (await service.list_chats(owner_id))[0].id == first_chat.id


@pytest.mark.asyncio
async def test_claim_run_reuses_key_without_creating_another_run(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    point = Point(lat=47.2357, lon=39.7015)

    first, created = await service.claim_run(
        owner_id, chat.id, "Что посадить?", point, "request-1"
    )
    repeated, repeated_created = await service.claim_run(
        owner_id, chat.id, "Что посадить?", point, "request-1"
    )

    assert created is True
    assert repeated_created is False
    assert repeated.id == first.id
    assert first.idempotency_key == "request-1"
    assert [run.id for run in (await service.get_chat(owner_id, chat.id)).runs] == [first.id]
    with pytest.raises(chats_repository.RunConflict):
        await service.claim_run(owner_id, chat.id, "А как насчёт ячменя?", point, "request-1")
    with pytest.raises(chats_repository.RunConflict):
        await service.claim_run(
            owner_id, chat.id, "Что посадить?", Point(lat=47.2500, lon=39.7200), "request-1"
        )


@pytest.mark.asyncio
async def test_omitted_point_replay_rejects_key_after_chat_moves(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    point_a = Point(lat=47.2357, lon=39.7015)
    point_b = Point(lat=47.2500, lon=39.7200)

    first, _ = await service.claim_run(
        owner_id, chat.id, "Что посадить?", point_a, "request-a"
    )
    same_point, created = await service.claim_run(
        owner_id, chat.id, "Что посадить?", None, "request-a"
    )
    assert created is False
    assert same_point.id == first.id

    await service.complete_run(
        owner_id, chat.id, first.id,
        result={"answer": "Первая точка"},
    )
    moved, _ = await service.claim_run(
        owner_id, chat.id, "Новый участок", point_b, "request-b"
    )
    await service.complete_run(
        owner_id, chat.id, moved.id,
        result={"answer": "Вторая точка"},
    )

    with pytest.raises(chats_repository.RunConflict, match="idempotency key"):
        await service.claim_run(owner_id, chat.id, "Что посадить?", None, "request-a")
    explicit_replay, created = await service.claim_run(
        owner_id, chat.id, "Что посадить?", point_a, "request-a"
    )
    assert created is False
    assert explicit_replay.id == first.id
    assert (await service.get_chat(owner_id, chat.id)).point == point_b


@pytest.mark.asyncio
async def test_claim_run_allows_only_one_active_request_per_chat(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    point = Point(lat=47.2357, lon=39.7015)

    outcomes = await asyncio.gather(
        service.claim_run(owner_id, chat.id, "Первый вопрос", point, "request-a"),
        service.claim_run(owner_id, chat.id, "Второй вопрос", point, "request-b"),
        return_exceptions=True,
    )

    accepted = [outcome for outcome in outcomes if isinstance(outcome, tuple)]
    rejected = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
    assert len(accepted) == 1
    assert len(rejected) == 1
    assert isinstance(rejected[0], chats_repository.RunConflict)
    await service.fail_run(owner_id, chat.id, accepted[0][0].id)
    next_run, created = await service.claim_run(
        owner_id, chat.id, "Следующий вопрос", None, "request-c"
    )
    assert created is True
    assert next_run.point == point
    assert next_run.id != accepted[0][0].id


@pytest.mark.asyncio
async def test_database_enforces_idempotency_and_one_active_run(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    first, _ = await service.claim_run(
        owner_id, chat.id, "Вопрос", Point(lat=47.2357, lon=39.7015), "request-a"
    )
    pool = await database.pool()
    async with pool.acquire() as connection:
        with pytest.raises(asyncpg.UniqueViolationError):
            await connection.execute(
                "INSERT INTO chat_runs (id, chat_id, question, original_lat, original_lon, status, idempotency_key) "
                "VALUES ($1, $2, 'Другой вопрос', 47.2357, 39.7015, 'pending', 'request-b')",
                uuid4(), chat.id,
            )
    await service.fail_run(owner_id, chat.id, first.id)
    async with pool.acquire() as connection:
        with pytest.raises(asyncpg.UniqueViolationError):
            await connection.execute(
                "INSERT INTO chat_runs (id, chat_id, question, original_lat, original_lon, status, idempotency_key) "
                "VALUES ($1, $2, 'Вопрос', 47.2357, 39.7015, 'failed', 'request-a')",
                uuid4(), chat.id,
            )


@pytest.mark.asyncio
async def test_stale_run_expires_and_frees_chat(store_env):
    database, service, users, sessions = store_env
    owner_id, _ = await add_user(database, users)
    chat = await service.create_chat(owner_id)
    sessions.append((owner_id, chat.adk_session_id))
    first, _ = await service.claim_run(
        owner_id, chat.id, "Первый вопрос", Point(lat=47.2357, lon=39.7015), "request-a"
    )
    pool = await database.pool()
    async with pool.acquire() as connection:
        await connection.execute(
            "UPDATE chat_runs SET updated_at = now() - interval '10 minutes' WHERE id = $1",
            first.id,
        )

    second, created = await service.claim_run(
        owner_id, chat.id, "Второй вопрос", None, "request-b"
    )
    assert created is True
    assert (await service.get_run(owner_id, chat.id, first.id)).status == "failed"
    assert (await service.get_run(owner_id, chat.id, second.id)).status == "pending"

    async with pool.acquire() as connection:
        await connection.execute(
            "UPDATE chat_runs SET updated_at = now() - interval '10 minutes' WHERE id = $1",
            second.id,
        )
    assert await service.expire_stale_runs() == 1
    assert (await service.get_run(owner_id, chat.id, second.id)).status == "failed"
    third, _ = await service.claim_run(owner_id, chat.id, "Третий вопрос", None, "request-c")
    assert third.status == "pending"
