"""Authentication behavior against the real PostgreSQL session store."""

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.db import Database, database_url_from_env


@pytest.fixture
async def database():
    db = Database(database_url_from_env(), connection_timeout=10)
    await db.migrate()
    db._test_usernames = []
    try:
        yield db
    finally:
        if db._test_usernames:
            async with (await db.pool()).acquire() as connection:
                await connection.execute(
                    "DELETE FROM users WHERE username = ANY($1::text[])",
                    db._test_usernames,
                )
        await db.close()


def auth_app(db: Database) -> FastAPI:
    from app.auth import router

    app = FastAPI()
    app.state.database = db
    app.include_router(router)
    return app


async def seed_user(db: Database, password: str) -> str:
    from app.auth import hash_password

    username = f"farmer-{uuid4().hex}"
    db._test_usernames.append(username)
    async with (await db.pool()).acquire() as connection:
        await connection.execute(
            "INSERT INTO users (username, password_hash) VALUES ($1, $2)",
            username,
            hash_password(password),
        )
    return username


def test_password_hash_is_salted_and_rejects_wrong_password():
    from app.auth import hash_password, verify_password

    first = hash_password("correct horse battery staple")
    second = hash_password("correct horse battery staple")
    assert first != second
    assert "correct horse battery staple" not in first
    assert verify_password("correct horse battery staple", first)
    assert not verify_password("wrong", first)
    assert not verify_password("correct horse battery staple", "broken-hash")


@pytest.mark.asyncio
async def test_login_creates_hashed_server_session_and_http_only_cookie(database):
    username = await seed_user(database, "secret-123")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app(database)), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/login",
            json={"username": username, "password": "secret-123"},
            headers={"Origin": "http://test"},
        )
        assert response.status_code == 200
        assert response.json()["username"] == username
        assert response.json()["csrf_token"]
        cookie = response.headers["set-cookie"]
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie
        assert "Path=/api" in cookie
        token = client.cookies.get("agronom_session")
        assert token
        async with (await database.pool()).acquire() as connection:
            stored = await connection.fetchval(
                "SELECT token_hash FROM auth_sessions WHERE user_id = "
                "(SELECT id FROM users WHERE username = $1)",
                username,
            )
        assert stored and stored != token
        me = await client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["username"] == username
        assert me.json()["csrf_token"] == response.json()["csrf_token"]


@pytest.mark.asyncio
async def test_login_rejects_cross_site_missing_origin_and_wrong_password(database):
    username = await seed_user(database, "secret-123")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app(database)), base_url="http://test"
    ) as client:
        for headers, password, expected in (
            ({}, "secret-123", 403),
            ({"Origin": "https://evil.example"}, "secret-123", 403),
            ({"Origin": "http://test"}, "wrong", 401),
        ):
            response = await client.post(
                "/api/auth/login",
                json={"username": username, "password": password},
                headers=headers,
            )
            assert response.status_code == expected
            assert client.cookies.get("agronom_session") is None


@pytest.mark.asyncio
async def test_logout_requires_csrf_and_revokes_session(database):
    username = await seed_user(database, "secret-123")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app(database)), base_url="http://test"
    ) as client:
        login = await client.post(
            "/api/auth/login",
            json={"username": username, "password": "secret-123"},
            headers={"Origin": "http://test"},
        )
        csrf = login.json()["csrf_token"]
        assert (await client.post("/api/auth/logout")).status_code == 403
        assert (await client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": "wrong"}
        )).status_code == 403
        assert (await client.get("/api/auth/me")).status_code == 200
        assert (await client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": csrf}
        )).status_code == 204
        assert (await client.get("/api/auth/me")).status_code == 401


@pytest.mark.asyncio
async def test_logout_rejects_non_ascii_csrf_token(database):
    username = await seed_user(database, "secret-123")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app(database)), base_url="http://test"
    ) as client:
        login = await client.post(
            "/api/auth/login",
            json={"username": username, "password": "secret-123"},
            headers={"Origin": "http://test"},
        )
        assert login.status_code == 200
        response = await client.post(
            "/api/auth/logout", headers={b"X-CSRF-Token": b"\xe9"}
        )
        assert response.status_code == 403


@pytest.mark.asyncio
async def test_session_survives_new_application_instance(database):
    username = await seed_user(database, "secret-123")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app(database)), base_url="http://test"
    ) as first:
        login = await first.post(
            "/api/auth/login",
            json={"username": username, "password": "secret-123"},
            headers={"Origin": "http://test"},
        )
        token = first.cookies.get("agronom_session")
        assert login.status_code == 200 and token
    restarted_db = Database(database_url_from_env(), connection_timeout=10)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=auth_app(restarted_db)),
            base_url="http://test",
            cookies={"agronom_session": token},
        ) as second:
            me = await second.get("/api/auth/me")
            assert me.status_code == 200
            assert me.json()["username"] == username
    finally:
        await restarted_db.close()


@pytest.mark.asyncio
async def test_https_login_marks_cookie_secure(database):
    username = await seed_user(database, "secret-123")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app(database)), base_url="https://test"
    ) as client:
        response = await client.post(
            "/api/auth/login",
            json={"username": username, "password": "secret-123"},
            headers={"Origin": "https://test"},
        )
        assert response.status_code == 200
        assert "Secure" in response.headers["set-cookie"]


@pytest.mark.asyncio
async def test_register_persists_email_and_password_hash_then_allows_login(database):
    from app.auth import verify_password

    email = f"Farmer-{uuid4().hex}@Example.COM"
    normalized = email.casefold()
    database._test_usernames.append(normalized)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app(database)), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/register",
            json={"email": email, "password": "strong-password-123"},
            headers={"Origin": "http://test"},
        )
        assert response.status_code == 201
        assert response.json()["username"] == normalized
        assert "HttpOnly" in response.headers["set-cookie"]
        async with (await database.pool()).acquire() as connection:
            row = await connection.fetchrow(
                "SELECT email, username, password_hash FROM users WHERE email = $1",
                normalized,
            )
        assert row["email"] == normalized and row["username"] == normalized
        assert "strong-password-123" not in row["password_hash"]
        assert verify_password("strong-password-123", row["password_hash"])

        duplicate = await client.post(
            "/api/auth/register",
            json={"email": normalized, "password": "another-password"},
            headers={"Origin": "http://test"},
        )
        assert duplicate.status_code == 409
        csrf = response.json()["csrf_token"]
        assert (await client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": csrf}
        )).status_code == 204
        wrong = await client.post(
            "/api/auth/login",
            json={"email": normalized, "password": "wrong-password"},
            headers={"Origin": "http://test"},
        )
        assert wrong.status_code == 401
        login = await client.post(
            "/api/auth/login",
            json={"email": email, "password": "strong-password-123"},
            headers={"Origin": "http://test"},
        )
        assert login.status_code == 200
        assert (await client.get("/api/auth/me")).json()["username"] == normalized


@pytest.mark.asyncio
async def test_register_rejects_bad_email_short_password_and_cross_site(database):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app(database)), base_url="http://test"
    ) as client:
        for email, password, origin, status in (
            ("bad-address", "strong-password", "http://test", 422),
            ("missing-at.example", "strong-password", "http://test", 422),
            ("valid@example.com", "short", "http://test", 422),
            ("valid@example.com", "strong-password", "https://evil.example", 403),
        ):
            response = await client.post(
                "/api/auth/register",
                json={"email": email, "password": password},
                headers={"Origin": origin},
            )
            assert response.status_code == status
        assert client.cookies.get("agronom_session") is None
