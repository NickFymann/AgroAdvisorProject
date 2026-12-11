import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app.auth import current_user
from app import economics
from app.crops import repository
from app.db import Database, database_url_from_env
from app.demo import DEMO_AS_OF
from app.geo import PROJECT_ROOT
from app.main import create_app
from app.providers.nasa_power import API_URL, get_monthly_climate, parse_climate


@pytest.fixture
async def api(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "0")
    app = create_app()
    profiles = repository.load_profiles(PROJECT_ROOT / "data" / "crops" / "ecocrop.yaml")
    pool = AsyncMock()
    snapshot = json.loads((PROJECT_ROOT / "data" / "economics" / "rostov-2026-12-02.json").read_text(encoding="utf-8"))
    pool.fetch.return_value = snapshot["baselines"]
    monkeypatch.setattr(app.state.database, "pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(repository, "get_active_profiles", AsyncMock(return_value=profiles))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, app, profiles
    await app.state.agent_workflow.close()
    await app.state.chat_service.close()
    await app.state.database.close()


@pytest.mark.asyncio
async def test_economics_requires_login(api):
    client, _, _ = api
    assert (await client.get("/api/economics/baselines")).status_code == 401
    assert (await client.get("/api/economics/context?lat=47.25&lon=38.5")).status_code == 401


@pytest.mark.asyncio
async def test_baselines_follow_active_profiles_and_mark_synthesized_yields(api):
    client, app, profiles = api
    app.dependency_overrides[current_user] = lambda: None
    response = await client.get("/api/economics/baselines")
    assert response.status_code == 200
    rows = {row["crop_id"]: row for row in response.json()}
    assert set(rows) == {profile.id for profile in profiles}
    assert rows["2114"]["yield_c_ha"] == 28.08
    assert rows["2114"]["yield_period"] == "2025"
    assert rows["2114"]["price_rub_t"] == 9664.87
    assert rows["2114"]["price_period"] == "2026-09"
    assert rows["1232"]["yield_c_ha"] == 18.0
    assert rows["238663"]["yield_c_ha"] == 30.26
    assert rows["238663"]["yield_period"] == "2025"
    assert rows["1929"]["yield_c_ha"] == 16.85
    assert rows["1929"]["yield_period"] == "2025"
    assert rows["1191"]["yield_c_ha"] == 10.8
    assert rows["1191"]["price_rub_t"] == 29491.17
    assert rows["1191"]["price_period"] == "2026-09"
    assert "Росстат" in rows["1191"]["price_scope"]
    assert rows["1721"]["yield_c_ha"] == 12.0
    assert rows["1721"]["yield_estimated"] is True
    assert rows["1721"]["yield_period"] == "2025"
    assert "зернобобовые" in rows["1721"]["yield_scope"]
    assert rows["549"]["yield_c_ha"] == 23.6
    assert rows["549"]["yield_estimated"] is True
    assert rows["549"]["yield_period"] == "2021–2025"
    assert "рапс всех форм" in rows["549"]["yield_scope"]
    assert rows["2114"]["yield_estimated"] is False
    assert all(row["seed_cost_rub_ha"] > 0 for row in rows.values())
    assert all(row["fertilizer_cost_rub_ha"] > 0 for row in rows.values())
    assert "price_reference" not in rows["1191"]


@pytest.mark.asyncio
async def test_baselines_do_not_reuse_yield_for_a_different_form(api):
    client, app, profiles = api
    app.dependency_overrides[current_user] = lambda: None
    barley = next(profile for profile in profiles if profile.id == "1232")
    repository.get_active_profiles.return_value = [barley.model_copy(update={"form": "озимая"})]
    response = await client.get("/api/economics/baselines")
    assert response.status_code == 200
    [row] = response.json()
    assert row["crop_id"] == barley.id
    assert row["yield_c_ha"] is None
    assert row["seed_cost_rub_ha"] is None
    assert row["fertilizer_cost_rub_ha"] is None


@pytest.mark.asyncio
async def test_baselines_reflect_database_changes_without_reloading_snapshot(api):
    client, app, _ = api
    app.dependency_overrides[current_user] = lambda: None
    pool = await app.state.database.pool()
    rows = pool.fetch.return_value
    changed = [dict(row, yield_c_ha=12.34) if row["crop_id"] == "2114" else row for row in rows]
    pool.fetch.return_value = changed

    response = await client.get("/api/economics/baselines")
    assert response.status_code == 200
    assert next(row for row in response.json() if row["crop_id"] == "2114")["yield_c_ha"] == 12.34
    pool.fetch.assert_awaited_once()


@pytest.mark.asyncio
async def test_seeded_database_is_authoritative_and_seeding_preserves_edits(api, monkeypatch):
    from app.economics_seed import import_snapshot

    client, app, _ = api
    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                assert await connection.fetchval("SELECT count(*) FROM crop_economic_baselines") >= 10
                assert await import_snapshot(connection, overwrite=True) == 10
                await connection.execute(
                    "DELETE FROM crop_economic_baselines WHERE crop_id = '2114' AND form = 'озимая'"
                )
                assert await import_snapshot(connection, overwrite=False) == 1
                row = await connection.fetchrow(
                    "SELECT * FROM crop_economic_baselines WHERE crop_id = '2114' AND form = 'озимая'"
                )
                assert row["yield_source_url"].startswith("https://")
                assert row["yield_source_note"]
                assert "https://rosstat.gov.ru/storage/mediabank/Val1_2025.xlsx" in row["yield_source_note"]
                assert row["seed_cost_source_urls"]
                assert row["fertilizer_cost_source_urls"]
                rapeseed = await connection.fetchrow(
                    "SELECT price_rub_t, price_scope, yield_c_ha, yield_estimated, "
                    "yield_source_url, yield_source_note FROM crop_economic_baselines "
                    "WHERE crop_id = '549' AND form = 'озимая'"
                )
                assert float(rapeseed["price_rub_t"]) == 31767.34
                assert "Россия" in rapeseed["price_scope"]
                assert float(rapeseed["yield_c_ha"]) == 23.6
                assert rapeseed["yield_estimated"] is True
                assert "oilworld.ru" in rapeseed["yield_source_url"]
                assert "без разбивки по формам" in rapeseed["yield_source_note"]
                pea = await connection.fetchrow(
                    "SELECT yield_c_ha, yield_estimated, yield_source_url, yield_source_note "
                    "FROM crop_economic_baselines WHERE crop_id = '1721' AND form = 'яровая'"
                )
                assert float(pea["yield_c_ha"]) == 12.0
                assert pea["yield_estimated"] is True
                assert "roschart.ru" in pea["yield_source_url"]
                assert "зернобобовых" in pea["yield_source_note"]

                await connection.execute(
                    "UPDATE crop_economic_baselines SET yield_c_ha = 12.34 "
                    "WHERE crop_id = '2114' AND form = 'озимая'"
                )
                await connection.execute(
                    "UPDATE crop_economic_baselines SET yield_c_ha = NULL, "
                    "yield_estimated = false, price_rub_t = 12345.67, "
                    "seed_cost_rub_ha = 4321 WHERE crop_id = '1721' AND form = 'яровая'"
                )
                await connection.execute(
                    "UPDATE crop_economic_baselines SET yield_c_ha = NULL, "
                    "yield_estimated = false, price_rub_t = 23456.78, "
                    "fertilizer_cost_rub_ha = 7654 "
                    "WHERE crop_id = '549' AND form = 'озимая'"
                )
                assert await import_snapshot(
                    connection, fill_missing_yields=True, crop_ids={"1721", "549"}
                ) == 2
                assert await import_snapshot(
                    connection, fill_missing_yields=True, crop_ids={"1721", "549"}
                ) == 0
                pea_after = await connection.fetchrow(
                    "SELECT yield_c_ha, yield_estimated, price_rub_t, seed_cost_rub_ha "
                    "FROM crop_economic_baselines WHERE crop_id = '1721' AND form = 'яровая'"
                )
                assert float(pea_after["yield_c_ha"]) == 12.0
                assert pea_after["yield_estimated"] is True
                assert float(pea_after["price_rub_t"]) == 12345.67
                assert float(pea_after["seed_cost_rub_ha"]) == 4321
                rapeseed_after = await connection.fetchrow(
                    "SELECT yield_c_ha, yield_estimated, price_rub_t, fertilizer_cost_rub_ha "
                    "FROM crop_economic_baselines WHERE crop_id = '549' AND form = 'озимая'"
                )
                assert float(rapeseed_after["yield_c_ha"]) == 23.6
                assert rapeseed_after["yield_estimated"] is True
                assert float(rapeseed_after["price_rub_t"]) == 23456.78
                assert float(rapeseed_after["fertilizer_cost_rub_ha"]) == 7654
                assert float(await connection.fetchval(
                    "SELECT yield_c_ha FROM crop_economic_baselines "
                    "WHERE crop_id = '2114' AND form = 'озимая'"
                )) == 12.34
                await import_snapshot(connection, overwrite=False)
                app.dependency_overrides[current_user] = lambda: None
                monkeypatch.setattr(app.state.database, "pool", AsyncMock(return_value=connection))
                response = await client.get("/api/economics/baselines")
                assert response.status_code == 200
                wheat = next(row for row in response.json() if row["crop_id"] == "2114")
                assert wheat["yield_c_ha"] == 12.34
                assert "source_url" not in wheat
                assert "source_note" not in wheat
                assert await import_snapshot(connection, overwrite=True) == 10
                assert float(await connection.fetchval(
                    "SELECT yield_c_ha FROM crop_economic_baselines "
                    "WHERE crop_id = '2114' AND form = 'озимая'"
                )) == 28.08
            finally:
                await transaction.rollback()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_context_rejects_points_outside_region(api):
    client, app, _ = api
    app.dependency_overrides[current_user] = lambda: None
    assert (await client.get("/api/economics/context?lat=0&lon=0")).status_code == 422
    assert (await client.get("/api/economics/context?lat=NaN&lon=39")).status_code == 422


@pytest.mark.asyncio
async def test_demo_context_uses_captured_monthly_data_for_supported_point(api):
    client, app, _ = api
    app.state.demo_mode = True
    app.dependency_overrides[current_user] = lambda: None
    response = await client.get("/api/economics/context?lat=47.25&lon=38.5")
    assert response.status_code == 200
    assert response.json()["climate_period"] == "1991-2020"
    assert response.json()["demo_as_of"] == DEMO_AS_OF
    assert response.json()["mean_temperature_c"] is not None
    assert response.json()["annual_precipitation_mm"] is not None
    assert response.json()["soil_ph"] is not None


@pytest.mark.asyncio
async def test_context_retains_soil_when_the_monthly_request_fails(api, monkeypatch):
    client, app, _ = api
    app.dependency_overrides[current_user] = lambda: None
    monkeypatch.setattr(economics, "get_soil", economics.demo_soil)
    requested_urls = []

    def upstream(request):
        requested_urls.append(str(request.url.copy_with(query=None)))
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as nasa:
        async def monthly_climate(point):
            return await get_monthly_climate(point, client=nasa)

        monkeypatch.setattr(economics, "get_monthly_climate", monthly_climate)
        response = await client.get("/api/economics/context?lat=47.25&lon=38.5")

    assert response.status_code == 200
    assert requested_urls == [API_URL]
    assert response.json() == {
        "soil_ph": economics.demo_soil(economics.Point(lat=47.25, lon=38.5)).ph.value,
        "climate_period": None,
        "mean_temperature_c": None,
        "annual_precipitation_mm": None,
        "demo_as_of": None,
    }


@pytest.mark.asyncio
async def test_context_retains_soil_when_monthly_provider_stalls(api, monkeypatch):
    client, app, _ = api
    app.dependency_overrides[current_user] = lambda: None
    monkeypatch.setattr(economics, "get_soil", economics.demo_soil)
    monkeypatch.setattr(economics, "_CLIMATE_TIMEOUT_SECONDS", 0.05, raising=False)
    provider_cancelled = asyncio.Event()

    async def stalled_climate(point):
        try:
            await asyncio.sleep(10)
        finally:
            provider_cancelled.set()

    monkeypatch.setattr(economics, "get_monthly_climate", stalled_climate)
    response = await asyncio.wait_for(
        client.get("/api/economics/context?lat=47.25&lon=38.5"), timeout=1
    )

    assert response.status_code == 200
    assert response.json()["soil_ph"] is not None
    assert response.json()["climate_period"] is None
    assert provider_cancelled.is_set()


@pytest.mark.asyncio
async def test_context_displays_climate_only_for_complete_baseline(api, monkeypatch):
    client, app, _ = api
    app.dependency_overrides[current_user] = lambda: None
    months = [f"1991{month:02d}" for month in range(1, 13)]
    climate = parse_climate({
        "parameters": {"T2M": {"units": "C"}, "PRECTOTCORR": {"units": "mm/day"}},
        "properties": {"parameter": {
            "T2M": dict.fromkeys(months, 12.0),
            "PRECTOTCORR": dict.fromkeys(months, 1.0),
        }},
    })
    assert climate.available
    assert not climate.period_complete
    monkeypatch.setattr(economics, "get_monthly_climate", AsyncMock(return_value=climate))
    monkeypatch.setattr(economics, "get_soil", economics.demo_soil)

    response = await client.get("/api/economics/context?lat=47.25&lon=38.5")
    assert response.status_code == 200
    assert response.json()["soil_ph"] is not None
    assert response.json()["mean_temperature_c"] is None
    assert response.json()["annual_precipitation_mm"] is None
    assert response.json()["climate_period"] is None
