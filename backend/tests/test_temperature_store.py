"""Persistence and cache contracts for NASA POWER daily temperature."""

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.db import Database, database_url_from_env
from app.geo import Point


RETRIEVED_AT = datetime(2026, 11, 29, 12, 30, tzinfo=timezone.utc)
SOURCE_URL = "https://power.larc.nasa.gov/api/temporal/daily/point?parameters=T2M"


def _cell() -> str:
    return f"test-temperature-{uuid4()}"


async def _cleanup(database: Database, source_cell: str) -> None:
    pool = await database.pool()
    async with pool.acquire() as connection:
        if await connection.fetchval("SELECT to_regclass('temperature_loads')"):
            await connection.execute(
                "DELETE FROM temperature_loads WHERE source_cell = $1", source_cell
            )
        if await connection.fetchval("SELECT to_regclass('temperature_daily')"):
            await connection.execute(
                "DELETE FROM temperature_daily WHERE source_cell = $1", source_cell
            )


@pytest.mark.asyncio
async def test_repeated_save_has_one_row_per_day_and_version() -> None:
    """A retry must not create duplicate daily values or load records."""
    database = Database(database_url_from_env(), connection_timeout=10)
    source_cell = _cell()
    try:
        await database.migrate()
        await database.migrate()
        from app.providers.temperature_store import TemperatureStore

        pool = await database.pool()
        store = TemperatureStore(pool)
        values = {
            date(2020, 2, 28): 2.5,
            date(2020, 2, 29): None,
            date(2020, 3, 1): 3.5,
        }
        for _ in range(2):
            await store.save_series(
                source_cell, date(2020, 2, 28), date(2020, 3, 1),
                "LST", "v1", RETRIEVED_AT, values, SOURCE_URL, True,
            )

        async with pool.acquire() as connection:
            assert await connection.fetchval(
                "SELECT count(*) FROM temperature_daily WHERE source_cell = $1",
                source_cell,
            ) == 3
            assert await connection.fetchval(
                "SELECT count(*) FROM temperature_loads WHERE source_cell = $1",
                source_cell,
            ) == 1
            missing = await connection.fetchrow(
                "SELECT t2m_c, is_missing FROM temperature_daily "
                "WHERE source_cell = $1 AND day = $2",
                source_cell, date(2020, 2, 29),
            )
            assert missing["t2m_c"] is None
            assert missing["is_missing"] is True
    finally:
        try:
            await _cleanup(database, source_cell)
        finally:
            await database.close()


@pytest.mark.asyncio
async def test_incomplete_retry_preserves_complete_series_and_metadata() -> None:
    """A later partial retry cannot change successful values or provenance."""
    database = Database(database_url_from_env(), connection_timeout=10)
    source_cell = _cell()
    try:
        await database.migrate()
        from app.providers.temperature_store import TemperatureStore

        store = TemperatureStore(await database.pool())
        await store.save_series(
            source_cell, date(2020, 2, 28), date(2020, 3, 1),
            "LST", "v1", RETRIEVED_AT,
            {
                date(2020, 2, 28): 1.0,
                date(2020, 2, 29): 2.0,
                date(2020, 3, 1): 3.0,
            },
            SOURCE_URL, True,
        )
        await store.save_series(
            source_cell, date(2020, 2, 28), date(2020, 3, 1),
            "LST", "v1", RETRIEVED_AT + timedelta(days=1),
            {date(2020, 2, 29): None}, SOURCE_URL + "&retry=true", False,
        )

        cached = await store.load_complete(
            source_cell, date(2020, 2, 28), date(2020, 3, 1)
        )
        assert cached is not None
        assert dict(cached.values) == {
            date(2020, 2, 28): 1.0,
            date(2020, 2, 29): 2.0,
            date(2020, 3, 1): 3.0,
        }
        assert cached.retrieved_at == RETRIEVED_AT
        assert cached.source_url == SOURCE_URL
    finally:
        try:
            await _cleanup(database, source_cell)
        finally:
            await database.close()


@pytest.mark.asyncio
async def test_saved_series_survives_new_database_connection() -> None:
    """The historical series must be read from PostgreSQL, not process memory."""
    source_cell = _cell()
    first = Database(database_url_from_env(), connection_timeout=10)
    second = Database(database_url_from_env(), connection_timeout=10)
    try:
        await first.migrate()
        from app.providers.temperature_store import TemperatureStore

        store = TemperatureStore(await first.pool())
        await store.save_series(
            source_cell, date(2020, 2, 28), date(2020, 2, 29),
            "LST", "v1", RETRIEVED_AT,
            {date(2020, 2, 28): 2.5, date(2020, 2, 29): None},
            SOURCE_URL, True,
        )
        await first.close()

        restored = await TemperatureStore(await second.pool()).load_complete(
            source_cell, date(2020, 2, 28), date(2020, 2, 29), "LST"
        )
        assert restored is not None
        assert restored.source_cell == source_cell
        assert restored.start_date == date(2020, 2, 28)
        assert restored.end_date == date(2020, 2, 29)
        assert restored.time_standard == "LST"
        assert restored.data_version == "v1"
        assert restored.retrieved_at == RETRIEVED_AT
        assert dict(restored.values) == {
            date(2020, 2, 28): 2.5,
            date(2020, 2, 29): None,
        }
        assert restored.source_url == SOURCE_URL
    finally:
        await first.close()
        try:
            await _cleanup(second, source_cell)
        finally:
            await second.close()


@pytest.mark.asyncio
async def test_cache_hit_requires_same_cell_standard_and_covered_range() -> None:
    """Only an entire previously loaded range can suppress a new fetch."""
    database = Database(database_url_from_env(), connection_timeout=10)
    source_cell = _cell()
    try:
        await database.migrate()
        from app.providers.temperature_store import TemperatureStore

        store = TemperatureStore(await database.pool())
        await store.save_series(
            source_cell, date(2020, 2, 28), date(2020, 3, 1),
            "LST", "v1", RETRIEVED_AT,
            {date(2020, 2, 28): 2.5, date(2020, 2, 29): None,
             date(2020, 3, 1): 3.5},
            SOURCE_URL, True,
        )

        cached = await store.load_complete(
            source_cell, date(2020, 2, 29), date(2020, 3, 1)
        )
        assert cached is not None
        assert dict(cached.values) == {
            date(2020, 2, 29): None,
            date(2020, 3, 1): 3.5,
        }
        assert await store.load_complete(
            source_cell, date(2020, 2, 27), date(2020, 3, 1)
        ) is None
        assert await store.load_complete(
            source_cell + "-other", date(2020, 2, 29), date(2020, 3, 1)
        ) is None
        assert await store.load_complete(
            source_cell, date(2020, 2, 29), date(2020, 3, 1), "UTC"
        ) is None
    finally:
        try:
            await _cleanup(database, source_cell)
        finally:
            await database.close()


@pytest.mark.asyncio
async def test_missing_calendar_keys_never_mark_a_load_complete() -> None:
    """An absent day is not a zero or a covered day, even if flagged complete."""
    database = Database(database_url_from_env(), connection_timeout=10)
    source_cell = _cell()
    try:
        await database.migrate()
        from app.providers.temperature_store import TemperatureStore

        store = TemperatureStore(await database.pool())
        await store.save_series(
            source_cell, date(2020, 2, 28), date(2020, 3, 1),
            "LST", "v1", RETRIEVED_AT,
            {date(2020, 2, 28): 2.5, date(2020, 3, 1): 3.5},
            SOURCE_URL, True,
        )
        assert await store.load_complete(
            source_cell, date(2020, 2, 28), date(2020, 3, 1)
        ) is None
        async with (await database.pool()).acquire() as connection:
            assert await connection.fetchval(
                "SELECT complete FROM temperature_loads WHERE source_cell = $1",
                source_cell,
            ) is False
    finally:
        try:
            await _cleanup(database, source_cell)
        finally:
            await database.close()


@pytest.mark.asyncio
async def test_daily_provider_reuses_postgres_series_for_same_cell_after_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second field point in one grid cell must not trigger another HTTP fetch."""
    from app.providers import nasa_power

    first_point = Point(lat=47.235, lon=39.717)
    second_point = Point(lat=47.240, lon=39.720)
    assert nasa_power.source_cell_for_point(first_point) == (
        nasa_power.source_cell_for_point(second_point)
    )
    source_cell = _cell()
    monkeypatch.setattr(nasa_power, "source_cell_for_point", lambda point: source_cell)

    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "nasa_daily_partial.json")
        .read_text(encoding="utf-8")
    )
    start, end = date(1990, 1, 1), date(2020, 12, 31)
    payload["properties"]["parameter"]["T2M"] = {
        (start + timedelta(days=offset)).strftime("%Y%m%d"): 3.0
        for offset in range((end - start).days + 1)
    }
    payload["properties"]["parameter"]["T2M"]["20200229"] = -999.0
    payload["header"]["start"] = "19900101"
    payload["header"]["end"] = "20201231"
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=payload)

    first_database = Database(database_url_from_env(), connection_timeout=10)
    second_database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await first_database.migrate()
        from app.providers.temperature_store import TemperatureStore

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            first = await nasa_power.get_daily_temperature(
                first_point, client=client,
                temperature_store=TemperatureStore(await first_database.pool()),
            )
            assert first.coverage_complete
            await first_database.close()

            second = await nasa_power.get_daily_temperature(
                second_point, client=client,
                temperature_store=TemperatureStore(await second_database.pool()),
            )

        assert len(requests) == 1
        assert second.source_cell == first.source_cell
        assert second.coverage_complete
        assert second.values[date(2020, 2, 29)] is None
        assert second.source_url == first.source_url
        assert second.retrieved_at == first.retrieved_at
    finally:
        await first_database.close()
        try:
            await _cleanup(second_database, source_cell)
        finally:
            await second_database.close()
