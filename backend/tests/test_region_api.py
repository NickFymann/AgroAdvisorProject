import httpx
import pytest

from app.geo import region_geojson
from app.main import create_app


@pytest.mark.asyncio
async def test_region_api_uses_shared_boundary():
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/region")
    assert response.status_code == 200
    assert response.json() == region_geojson()
    assert response.json()["properties"]["attribution"] == (
        "© OpenStreetMap contributors; geoBoundaries"
    )
