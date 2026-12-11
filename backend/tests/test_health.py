import asyncpg
import httpx
import pytest

from app.db import database_url_from_env
from app.main import create_app


def test_database_url_encodes_credentials(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_HOST", "db")
    monkeypatch.setenv("DB_PORT", "5432")
    monkeypatch.setenv("DB_USER", "farm/user")
    monkeypatch.setenv("DB_PASSWORD", "a/b#c?")
    monkeypatch.setenv("DB_NAME", "agro nom")

    assert database_url_from_env() == (
        "postgresql://farm%2Fuser:a%2Fb%23c%3F@db:5432/agro%20nom"
    )


@pytest.mark.asyncio
async def test_health_reports_503_when_database_is_down():
    app = create_app(
        database_url="postgresql://invalid:invalid@127.0.0.1:1/invalid",
        connection_timeout=0.2,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/health")
    assert response.status_code == 503
    assert response.json()["database"] == "unavailable"
    await app.state.database.close()


@pytest.mark.asyncio
async def test_health_reports_503_when_database_url_is_invalid():
    app = create_app(database_url="postgresql://x:y@127.0.0.1:notaport/db")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/health")
    assert response.status_code == 503
    assert response.json()["database"] == "unavailable"


@pytest.mark.asyncio
async def test_health_reports_ready_with_pgvector():
    database_url = database_url_from_env()
    connection = await asyncpg.connect(database_url)
    try:
        extension = await connection.fetchval(
            "SELECT extname FROM pg_extension WHERE extname = 'vector'"
        )
    finally:
        await connection.close()
    assert extension == "vector"

    ready_app = create_app(database_url=database_url)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ready_app), base_url="http://test"
    ) as client:
        response = await client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ready", "vector": "ready"}
    await ready_app.state.database.close()

    unavailable_app = create_app(
        database_url="postgresql://invalid:invalid@127.0.0.1:1/invalid",
        connection_timeout=0.2,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=unavailable_app), base_url="http://test"
    ) as client:
        response = await client.get("/api/health")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "unavailable", "vector": "unavailable"}
    await unavailable_app.state.database.close()
