"""The application factory exposes the authentication and chat entry points."""

import httpx
import pytest

from app.main import create_app


@pytest.mark.asyncio
async def test_application_registers_auth_routes():
    app = create_app()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/api/auth/me")
        assert response.status_code == 401
    finally:
        await app.state.database.close()


@pytest.mark.asyncio
async def test_application_registers_chat_routes():
    app = create_app()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/api/chats")
        assert response.status_code == 401
    finally:
        await app.state.database.close()
