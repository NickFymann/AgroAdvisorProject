"""Provider contracts against fixed responses from the upstream JSON APIs."""

import asyncio
import copy
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.providers import nasa_power
from app.providers.nasa_power import get_climate, parse_climate
from app.providers.open_meteo import get_forecast
from app.db import Database, database_url_from_env
from app.geo import Point


FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_nasa_rainfall_counts_days_and_excludes_fill_values() -> None:
    climate = parse_climate(fixture("nasa_monthly_partial.json"), 2020, 2020)

    assert climate.source == "NASA POWER"
    assert climate.period == "2020-2020"
    assert climate.monthly_precipitation_mm["202002"] == 29.0
    assert climate.monthly_precipitation_mm["202003"] is None
    assert climate.annual_precipitation_mm is None
    assert "202003" in climate.missing_months
    assert climate.period_complete is False
    assert climate.mean_temperature_c == 10.0


def test_nasa_annual_precipitation_uses_complete_years_only() -> None:
    climate = parse_climate(fixture("nasa_monthly_complete.json"), 2020, 2020)

    assert climate.available is True
    assert climate.annual_precipitation_mm == 366.0
    assert climate.mean_temperature_c == 10.0
    assert climate.complete_years == (2020,)
    assert climate.period_complete is True


def test_get_climate_keeps_annual_rainfall_when_monthly_temperature_is_absent() -> None:
    monthly = fixture("demo_nasa_rostov_1991_2020.json")["response"]
    rain = monthly["properties"]["parameter"]["PRECTOTCORR"]
    for month in tuple(rain):
        if month.endswith("13"):
            del rain[month]
    assert len(rain) == 360
    del monthly["properties"]["parameter"]["T2M"]
    del monthly["parameters"]["T2M"]

    def respond(request: httpx.Request) -> httpx.Response:
        if "/monthly/" in request.url.path:
            return httpx.Response(200, json=monthly)
        return httpx.Response(503)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_climate(
                Point(lat=47.235, lon=39.717), client=client, temperature_store=None
            )

    climate = asyncio.run(scenario())

    assert climate.available is True
    assert climate.annual_precipitation_mm == pytest.approx(536.1546666666667)
    assert climate.monthly_precipitation_mm["199101"] is not None
    assert climate.mean_temperature_c is None
    assert climate.temperature_period_complete is False
    assert climate.period_complete is False
    assert climate.daily_temperature is not None
    assert climate.daily_temperature.available is False


def test_nasa_daily_parses_leap_day_and_fill_marker() -> None:
    daily = nasa_power.parse_daily_temperature(
        fixture("nasa_daily_partial.json"), date(2020, 2, 28), date(2020, 3, 1)
    )

    assert daily.values == {
        date(2020, 2, 28): None,
        date(2020, 2, 29): 3.0,
        date(2020, 3, 1): 2.29,
    }
    assert daily.missing_dates == (date(2020, 2, 28),)
    assert daily.coverage_complete is True
    assert daily.period_complete is False
    assert daily.available is True
    assert daily.temperature_unit == "°C"
    assert daily.time_standard == "LST"
    assert daily.data_version == "v2.10.5"


def test_nasa_daily_missing_date_is_incomplete_coverage() -> None:
    payload = fixture("nasa_daily_partial.json")
    del payload["properties"]["parameter"]["T2M"]["20200229"]

    daily = nasa_power.parse_daily_temperature(
        payload, date(2020, 2, 28), date(2020, 3, 1)
    )

    assert daily.coverage_complete is False
    assert daily.missing_dates == (date(2020, 2, 28), date(2020, 2, 29))
    assert date(2020, 2, 29) not in daily.values
    assert daily.reason


def test_nasa_daily_rejects_wrong_units_and_time_standard() -> None:
    payload = fixture("nasa_daily_partial.json")
    payload["parameters"]["T2M"]["units"] = "K"
    with pytest.raises(ValueError, match="units"):
        nasa_power.parse_daily_temperature(
            payload, date(2020, 2, 28), date(2020, 3, 1)
        )

    payload["parameters"]["T2M"]["units"] = "C"
    payload["header"]["time_standard"] = "UTC"
    with pytest.raises(ValueError, match="time standard"):
        nasa_power.parse_daily_temperature(
            payload, date(2020, 2, 28), date(2020, 3, 1)
        )


def test_get_climate_requests_baseline_and_preserves_source_metadata() -> None:
    seen = {}

    def respond(request: httpx.Request) -> httpx.Response:
        if "/monthly/" in request.url.path:
            seen["monthly"] = dict(request.url.params)
            return httpx.Response(
                200, json=fixture("demo_nasa_rostov_1991_2020.json")["response"]
            )
        seen["daily"] = dict(request.url.params)
        return httpx.Response(200, json=fixture("nasa_daily_partial.json"))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_climate(
                Point(lat=47.235, lon=39.717), client=client, temperature_store=None
            )

    climate = asyncio.run(scenario())

    assert seen["monthly"]["community"] == "AG"
    assert seen["monthly"]["start"] == "1991"
    assert seen["monthly"]["end"] == "2020"
    assert set(seen["monthly"]["parameters"].split(",")) == {"T2M", "PRECTOTCORR"}
    assert seen["daily"]["community"] == "AG"
    assert seen["daily"]["parameters"] == "T2M"
    assert seen["daily"]["start"] == "19900101"
    assert seen["daily"]["end"] == "20201231"
    assert seen["daily"]["time-standard"] == "LST"
    assert climate.source_url.startswith("https://power.larc.nasa.gov/")
    assert climate.period == "1991-2020"
    assert climate.period_complete is True
    assert len(climate.complete_years) == 30
    assert 530 < climate.annual_precipitation_mm < 540
    assert climate.daily_temperature is not None
    assert climate.daily_temperature.values[date(2020, 2, 29)] == 3.0


def test_nasa_daily_reuses_stored_complete_series_for_same_merra2_cell() -> None:
    class MemoryStore:
        saved = None

        async def load_complete(self, source_cell, start_date, end_date, time_standard="LST"):
            if self.saved and self.saved.source_cell == source_cell and self.saved.complete:
                return self.saved
            return None

        async def save_series(self, **record):
            self.saved = SimpleNamespace(**record)

    store = MemoryStore()
    daily_requests = []
    payload = fixture("nasa_daily_partial.json")
    first_day = date(1990, 1, 1)
    total_days = (date(2020, 12, 31) - first_day).days + 1
    payload["properties"]["parameter"]["T2M"] = {
        (first_day + timedelta(days=offset)).strftime("%Y%m%d"): 3.0
        for offset in range(total_days)
    }
    payload["header"]["start"] = "19900101"
    payload["header"]["end"] = "20201231"

    def respond(request: httpx.Request) -> httpx.Response:
        daily_requests.append(request.url)
        return httpx.Response(200, json=payload)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            first = await nasa_power.get_daily_temperature(
                Point(lat=47.235, lon=39.717), client=client, temperature_store=store
            )
            second = await nasa_power.get_daily_temperature(
                Point(lat=47.240, lon=39.720), client=client, temperature_store=store
            )
            return first, second

    first, second = asyncio.run(scenario())

    assert len(daily_requests) == 1
    assert str(daily_requests[0]).endswith("time-standard=LST") or "time-standard=LST" in str(daily_requests[0])
    assert first.coverage_complete is True
    assert first.source_cell == second.source_cell
    assert first.data_version == second.data_version == "v2.10.5"
    assert first.retrieved_at == second.retrieved_at
    assert first.source_url == second.source_url
    assert second.values[date(1990, 1, 1)] == 3.0


@pytest.mark.parametrize("failing_route", ["daily", "monthly"])
def test_nasa_climate_keeps_independent_source_when_other_fails(failing_route: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        route = "daily" if "/daily/" in request.url.path else "monthly"
        if route == failing_route:
            return httpx.Response(503)
        payload = (
            fixture("nasa_daily_partial.json")
            if route == "daily"
            else fixture("demo_nasa_rostov_1991_2020.json")["response"]
        )
        return httpx.Response(200, json=payload)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_climate(
                Point(lat=47.235, lon=39.717), client=client, temperature_store=None
            )

    climate = asyncio.run(scenario())

    assert climate.daily_temperature is not None
    if failing_route == "daily":
        assert climate.available is True
        assert climate.annual_precipitation_mm is not None
        assert climate.daily_temperature.available is False
        assert climate.daily_temperature.reason
        assert "Daily" in climate.reason
    else:
        assert climate.available is True
        assert climate.annual_precipitation_mm is None
        assert climate.daily_temperature.available is True
        assert climate.daily_temperature.values[date(2020, 2, 29)] == 3.0
        assert "Monthly" in climate.reason


def test_get_climate_overlaps_requests_and_keeps_rainfall_on_daily_timeout() -> None:
    monthly_started = asyncio.Event()
    daily_started = asyncio.Event()
    monthly = fixture("demo_nasa_rostov_1991_2020.json")["response"]

    async def respond(request: httpx.Request) -> httpx.Response:
        if "/monthly/" in request.url.path:
            monthly_started.set()
            try:
                await asyncio.wait_for(daily_started.wait(), timeout=0.5)
            except TimeoutError:
                return httpx.Response(503)
            return httpx.Response(200, json=monthly)

        try:
            await asyncio.wait_for(monthly_started.wait(), timeout=0.5)
        except TimeoutError:
            return httpx.Response(503)
        daily_started.set()
        raise httpx.ReadTimeout("daily timed out", request=request)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_climate(
                Point(lat=47.235, lon=39.717), client=client, temperature_store=None
            )

    climate = asyncio.run(scenario())

    assert climate.available is True
    assert climate.annual_precipitation_mm == pytest.approx(536.1546666666667)
    assert climate.monthly_precipitation_mm["199101"] is not None
    assert climate.daily_temperature is not None
    assert climate.daily_temperature.available is False
    assert climate.daily_temperature.reason == "daily timed out"
    assert climate.reason == "Daily temperature: daily timed out"


@pytest.mark.parametrize("error", [TimeoutError("daily timed out"), RuntimeError("daily failed")])
def test_get_climate_keeps_monthly_when_daily_request_raises(error: Exception) -> None:
    monthly = fixture("demo_nasa_rostov_1991_2020.json")["response"]

    def respond(request: httpx.Request) -> httpx.Response:
        if "/daily/" in request.url.path:
            raise error
        return httpx.Response(200, json=monthly)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_climate(
                Point(lat=47.235, lon=39.717), client=client, temperature_store=None
            )

    climate = asyncio.run(scenario())

    assert climate.annual_precipitation_mm == pytest.approx(536.1546666666667)
    assert climate.daily_temperature is not None
    assert climate.daily_temperature.available is False
    assert climate.daily_temperature.reason == str(error)
    assert climate.reason == f"Daily temperature: {error}"


def test_get_climate_returns_monthly_before_outer_timeout_when_daily_hangs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nasa_power, "_DAILY_TIMEOUT_SECONDS", 0.05, raising=False)
    monthly = fixture("demo_nasa_rostov_1991_2020.json")["response"]

    async def scenario():
        never = asyncio.Event()

        async def respond(request: httpx.Request) -> httpx.Response:
            if "/monthly/" in request.url.path:
                return httpx.Response(200, json=monthly)
            await never.wait()
            raise AssertionError("daily request should be cancelled")

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await asyncio.wait_for(
                get_climate(Point(lat=47.235, lon=39.717), client=client, temperature_store=None),
                timeout=0.5,
            )

    climate = asyncio.run(scenario())

    assert climate.annual_precipitation_mm == pytest.approx(536.1546666666667)
    assert climate.daily_temperature is not None
    assert climate.daily_temperature.available is False
    assert climate.daily_temperature.reason == "Daily temperature timed out"
    assert climate.reason == "Daily temperature: Daily temperature timed out"


def test_get_climate_keeps_daily_before_outer_timeout_when_monthly_hangs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nasa_power, "_MONTHLY_TIMEOUT_SECONDS", 0.05, raising=False)

    async def scenario():
        never = asyncio.Event()

        async def respond(request: httpx.Request) -> httpx.Response:
            if "/monthly/" in request.url.path:
                await never.wait()
                raise AssertionError("monthly request should be cancelled")
            return httpx.Response(200, json=fixture("nasa_daily_partial.json"))

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await asyncio.wait_for(
                get_climate(Point(lat=47.235, lon=39.717), client=client, temperature_store=None),
                timeout=0.5,
            )

    climate = asyncio.run(scenario())
    assert climate.daily_temperature is not None
    assert climate.daily_temperature.available is True
    assert climate.annual_precipitation_mm is None
    assert climate.available is True
    assert "Monthly climate:" in climate.reason


def test_get_climate_keeps_monthly_when_daily_store_times_out() -> None:
    class TimedOutStore:
        async def load_complete(self, *_args):
            raise TimeoutError("daily cache timed out")

    requested = []
    monthly = fixture("demo_nasa_rostov_1991_2020.json")["response"]

    def respond(request: httpx.Request) -> httpx.Response:
        requested.append("daily" if "/daily/" in request.url.path else "monthly")
        if "/daily/" in request.url.path:
            return httpx.Response(503)
        return httpx.Response(200, json=monthly)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_climate(
                Point(lat=47.235, lon=39.717),
                client=client,
                temperature_store=TimedOutStore(),
            )

    climate = asyncio.run(scenario())

    assert climate.annual_precipitation_mm == pytest.approx(536.1546666666667)
    assert climate.daily_temperature is not None
    assert climate.daily_temperature.available is False
    assert "503" in climate.daily_temperature.reason
    assert sorted(requested) == ["daily", "monthly"]


@pytest.mark.parametrize("daily_status", [503, 200])
def test_get_climate_keeps_monthly_when_database_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, daily_status: int
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://unavailable:unavailable@127.0.0.1:1/unavailable"
    )
    requested = []

    def respond(request: httpx.Request) -> httpx.Response:
        requested.append("daily" if "/daily/" in request.url.path else "monthly")
        if "/daily/" in request.url.path:
            if daily_status == 503:
                return httpx.Response(503)
            return httpx.Response(200, json=fixture("nasa_daily_partial.json"))
        return httpx.Response(
            200, json=fixture("demo_nasa_rostov_1991_2020.json")["response"]
        )

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_climate(Point(lat=47.235, lon=39.717), client=client)

    climate = asyncio.run(scenario())

    assert isinstance(climate, nasa_power.ClimateData)
    assert climate.available is True
    assert round(climate.annual_precipitation_mm, 3) == 536.155
    assert climate.daily_temperature.available is (daily_status == 200)
    assert sorted(requested) == ["daily", "monthly"]


@pytest.mark.parametrize("fail_at", ["load", "save"])
def test_storage_failure_does_not_discard_daily_response(fail_at: str) -> None:
    class FailingStore:
        async def load_complete(self, *_args):
            if fail_at == "load":
                raise OSError("Temperature cache unavailable")
            return None

        async def save_series(self, **_record):
            if fail_at == "save":
                raise OSError("Temperature cache unavailable")

    def respond(request: httpx.Request) -> httpx.Response:
        payload = (
            fixture("nasa_daily_partial.json")
            if "/daily/" in request.url.path
            else fixture("demo_nasa_rostov_1991_2020.json")["response"]
        )
        return httpx.Response(200, json=payload)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_climate(
                Point(lat=47.235, lon=39.717), client=client,
                temperature_store=FailingStore(),
            )

    climate = asyncio.run(scenario())

    assert round(climate.annual_precipitation_mm, 3) == 536.155
    assert climate.daily_temperature.available is True
    assert climate.daily_temperature.values[date(2020, 2, 29)] == 3.0


@pytest.mark.asyncio
async def test_default_get_climate_reuses_daily_from_postgres_after_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_cell = f"test-default-temperature-{uuid4()}"
    monkeypatch.setattr(nasa_power, "source_cell_for_point", lambda _: source_cell)
    payload = fixture("nasa_daily_partial.json")
    first_day = date(1990, 1, 1)
    total_days = (date(2020, 12, 31) - first_day).days + 1
    payload["properties"]["parameter"]["T2M"] = {
        (first_day + timedelta(days=offset)).strftime("%Y%m%d"): 3.0
        for offset in range(total_days)
    }
    payload["header"]["start"] = "19900101"
    payload["header"]["end"] = "20201231"
    daily_requests = 0
    monthly_requests = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal daily_requests, monthly_requests
        if "/daily/" in request.url.path:
            daily_requests += 1
            return httpx.Response(200, json=payload)
        monthly_requests += 1
        return httpx.Response(
            200, json=fixture("demo_nasa_rostov_1991_2020.json")["response"]
        )

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            first = await get_climate(Point(lat=47.235, lon=39.717), client=client)
            second = await get_climate(Point(lat=47.235, lon=39.717), client=client)
        assert monthly_requests == 2
        assert daily_requests == 1
        assert first.daily_temperature.coverage_complete
        assert second.daily_temperature.coverage_complete
        assert second.daily_temperature.retrieved_at == first.daily_temperature.retrieved_at
        assert second.daily_temperature.source_url == first.daily_temperature.source_url
    finally:
        pool = await database.pool()
        async with pool.acquire() as connection:
            await connection.execute(
                "DELETE FROM temperature_loads WHERE source_cell = $1", source_cell
            )
            await connection.execute(
                "DELETE FROM temperature_daily WHERE source_cell = $1", source_cell
            )
        await database.close()


def test_forecast_returns_three_dated_days() -> None:
    seen = {}

    def respond(request: httpx.Request) -> httpx.Response:
        seen.update(request.url.params)
        return httpx.Response(200, json=fixture("open_meteo_three_days.json"))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_forecast(Point(lat=47.235, lon=39.717), client=client)

    before = datetime.now(timezone.utc)
    forecast = asyncio.run(scenario())
    after = datetime.now(timezone.utc)

    assert seen["forecast_days"] == "3"
    assert seen["timezone"] == "Europe/Moscow"
    assert forecast.available is True
    assert forecast.partial is False
    assert forecast.reason is None
    assert forecast.source == "Open-Meteo"
    assert forecast.timezone == "Europe/Moscow"
    assert before <= forecast.retrieved_at <= after
    assert [day.date for day in forecast.days] == [
        date(2026, 11, 29), date(2026, 11, 30), date(2026, 12, 1)
    ]
    assert [day.precipitation_mm for day in forecast.days] == [0.0, 1.2, 3.4]
    assert forecast.temperature_unit == "°C"
    assert forecast.precipitation_unit == "mm"


def test_forecast_http_failure_is_reported_as_unavailable() -> None:
    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(503))
        ) as client:
            return await get_forecast(Point(lat=47.235, lon=39.717), client=client)

    forecast = asyncio.run(scenario())

    assert forecast.available is False
    assert forecast.days == ()
    assert forecast.reason


def test_forecast_retrieval_time_is_after_response_arrives() -> None:
    response_time = None

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal response_time
        time.sleep(0.05)
        response_time = datetime.now(timezone.utc)
        return httpx.Response(200, json=fixture("open_meteo_three_days.json"))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await get_forecast(Point(lat=47.235, lon=39.717), client=client)

    forecast = asyncio.run(scenario())

    assert response_time is not None
    assert forecast.retrieved_at >= response_time


def test_forecast_with_no_values_is_unavailable() -> None:
    payload = copy.deepcopy(fixture("open_meteo_three_days.json"))
    for variable in ("temperature_2m_max", "temperature_2m_min", "precipitation_sum"):
        payload["daily"][variable] = [None, None, None]

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        ) as client:
            return await get_forecast(Point(lat=47.235, lon=39.717), client=client)

    forecast = asyncio.run(scenario())

    assert forecast.available is False
    assert forecast.days == ()
    assert forecast.reason


def test_forecast_with_empty_middle_day_is_partial() -> None:
    payload = copy.deepcopy(fixture("open_meteo_three_days.json"))
    for variable in ("temperature_2m_max", "temperature_2m_min", "precipitation_sum"):
        payload["daily"][variable][1] = None

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        ) as client:
            return await get_forecast(Point(lat=47.235, lon=39.717), client=client)

    forecast = asyncio.run(scenario())

    assert forecast.available is True
    assert forecast.partial is True
    assert "2026-11-30" in forecast.reason
    assert [day.date for day in forecast.days] == [
        date(2026, 11, 29), date(2026, 11, 30), date(2026, 12, 1)
    ]
    assert forecast.days[0].temperature_max_c is not None
    assert forecast.days[1].temperature_max_c is None
    assert forecast.days[1].temperature_min_c is None
    assert forecast.days[1].precipitation_mm is None
    assert forecast.days[2].precipitation_mm is not None


@pytest.mark.parametrize("provider", [get_climate, get_forecast])
def test_outside_region_is_rejected_before_http(provider) -> None:
    def forbidden_request(_: httpx.Request) -> httpx.Response:
        raise AssertionError("Outside-region point reached the external API")

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(forbidden_request)
        ) as client:
            await provider(Point(lat=55.7558, lon=37.6173), client=client)

    with pytest.raises(ValueError, match="outside Rostov Oblast"):
        asyncio.run(scenario())
