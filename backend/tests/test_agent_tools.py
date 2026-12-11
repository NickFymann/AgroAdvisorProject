"""The ADK tool adapters keep independent provider results available."""

import asyncio
import threading
from dataclasses import replace
from datetime import date, datetime, timezone

import httpx
import pytest

from app.cache import AsyncTTLCache
from app.geo import Point
from app.providers.nasa_power import ClimateData, DailyTemperature
from app.providers.open_meteo import ForecastData, ForecastDay
from app.providers.soilgrids import SoilData, SoilMetric
from app.crops.search import CropSearchHit


POINT = Point(lat=47.2357, lon=39.7015)


def climate_data() -> ClimateData:
    daily = DailyTemperature(
        source="NASA POWER",
        source_cell="MERRA2:47.000:39.375",
        source_url="https://power.larc.nasa.gov/daily/example",
        available=True,
        start_date=date(2020, 1, 1),
        end_date=date(2020, 1, 1),
        values={date(2020, 1, 1): 12.0},
        missing_dates=(),
        coverage_complete=True,
        period_complete=True,
        time_standard="LST",
        temperature_unit="°C",
        data_version="test-daily-1",
        retrieved_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
        reason=None,
    )
    return ClimateData(
        source="NASA POWER",
        source_url="https://power.larc.nasa.gov/example",
        available=True,
        period="1991-2020",
        mean_temperature_c=12.0,
        annual_precipitation_mm=500.0,
        monthly_precipitation_mm={},
        missing_months=(),
        complete_years=tuple(range(1991, 2021)),
        period_complete=True,
        temperature_period_complete=True,
        daily_temperature=daily,
    )


def forecast_data() -> ForecastData:
    return ForecastData(
        source="Open-Meteo",
        source_url="https://api.open-meteo.com/example",
        available=True,
        timezone="Europe/Moscow",
        retrieved_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
        days=(ForecastDay(date(2026, 11, 30), 10.0, 2.0, 0.0),),
    )


def soil_data() -> SoilData:
    return SoilData(
        available=True,
        ph=SoilMetric(
            value=6.8,
            unit="pH",
            depth_cm=(0, 5),
            layer_version="2026-11-29",
            resolution_m=250.0,
            source_url="https://soilgrids.org/example",
            raster_crs="EPSG:4326",
        ),
    )


def search_hit() -> CropSearchHit:
    return CropSearchHit(
        crop_id="2114",
        criterion_metric="soil_ph",
        content="Пшеница, реакция почвы.",
        cosine_distance=0.1,
    )


@pytest.mark.asyncio
async def test_four_tools_share_client_and_soil_runs_off_event_loop():
    from app.agent.tools import AgentToolset

    loop_thread = threading.get_ident()
    seen: dict[str, object] = {}
    pool = object()

    async def climate_provider(point, client, store):
        seen["climate"] = (point, client, store.pool)
        return climate_data()

    async def forecast_provider(point, client):
        seen["forecast"] = (point, client)
        return forecast_data()

    def soil_reader(point):
        seen["soil"] = (point, threading.get_ident())
        return soil_data()

    async def search_provider(question, connection_or_pool):
        seen["search"] = (question, connection_or_pool)
        return [search_hit()]

    async with httpx.AsyncClient() as client:
        tools = AgentToolset(
            point=POINT,
            question="Какая культура?",
            client=client,
            pool=pool,
            climate_cache=AsyncTTLCache(),
            forecast_cache=AsyncTTLCache(),
            semaphore=asyncio.Semaphore(4),
            climate_provider=climate_provider,
            forecast_provider=forecast_provider,
            soil_reader=soil_reader,
            search_provider=search_provider,
        )
        statuses = await asyncio.gather(
            tools.get_climate(), tools.get_forecast(), tools.get_soil(),
            tools.search_crop_profiles(),
        )

    assert [item["name"] for item in statuses] == ["climate", "forecast", "soil", "crop_search"]
    assert all(item["available"] for item in statuses)
    assert seen["climate"] == (POINT, client, pool)
    assert seen["forecast"] == (POINT, client)
    assert seen["soil"][0] == POINT
    assert seen["soil"][1] != loop_thread
    assert seen["search"] == ("Какая культура?", pool)
    assert tools.climate.annual_precipitation_mm == 500.0
    assert tools.forecast.days[0].date == date(2026, 11, 30)
    assert tools.soil.ph.value == 6.8
    assert tools.snippets[0].crop_id == "2114"


@pytest.mark.asyncio
async def test_forecast_timeout_keeps_other_results_and_is_not_cached():
    from app.agent.tools import AgentToolset, ToolTimeouts

    attempts = 0

    async def forecast_provider(point, client):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await asyncio.sleep(0.1)
        return forecast_data()

    async def climate_provider(point, client, store):
        return climate_data()

    async def search_provider(question, connection_or_pool):
        return [search_hit()]

    forecast_cache = AsyncTTLCache()
    async with httpx.AsyncClient() as client:
        kwargs = dict(
            point=POINT, question="Что посадить?", client=client, pool=object(),
            climate_cache=AsyncTTLCache(), forecast_cache=forecast_cache,
            semaphore=asyncio.Semaphore(4), climate_provider=climate_provider,
            forecast_provider=forecast_provider, soil_reader=lambda point: soil_data(),
            search_provider=search_provider,
            timeouts=ToolTimeouts(forecast=0.01),
        )
        first = AgentToolset(**kwargs)
        await asyncio.gather(
            first.get_climate(), first.get_forecast(), first.get_soil(),
            first.search_crop_profiles(),
        )
        second = AgentToolset(**kwargs)
        recovered = await second.get_forecast()

    assert first.climate.available and first.soil.available
    assert first.forecast.available is False
    assert "timeout" in first.forecast.reason.lower()
    assert recovered["available"] is True
    assert attempts == 2


@pytest.mark.asyncio
async def test_partial_forecast_reports_incomplete_live_source_status():
    from app.agent.tools import AgentToolset

    forecast = replace(
        forecast_data(), partial=True, reason="Missing forecast values for 2026-11-30"
    )

    async def forecast_provider(point, client):
        return forecast

    async with httpx.AsyncClient() as client:
        tools = AgentToolset(
            point=POINT, question="Что посадить?", client=client, pool=object(),
            climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
            semaphore=asyncio.Semaphore(4), forecast_provider=forecast_provider,
        )
        status = await tools.get_forecast()

    assert tools.forecast == forecast
    assert status == {
        "name": "forecast",
        "source": "Open-Meteo",
        "available": True,
        "partial": True,
        "reason": "Missing forecast values for 2026-11-30",
    }


@pytest.mark.asyncio
async def test_climate_reuses_cell_but_forecast_uses_exact_point():
    from app.agent.tools import AgentToolset

    climate_points: list[Point] = []
    forecast_points: list[Point] = []

    async def climate_provider(point, client, store):
        climate_points.append(point)
        return climate_data()

    async def forecast_provider(point, client):
        forecast_points.append(point)
        return forecast_data()

    climate_cache, forecast_cache = AsyncTTLCache(), AsyncTTLCache()
    async with httpx.AsyncClient() as client:
        for point in (Point(lat=47.1, lon=39.8), Point(lat=47.2, lon=39.9)):
            tools = AgentToolset(
                point=point, question="Пшеница?", client=client, pool=object(),
                climate_cache=climate_cache, forecast_cache=forecast_cache,
                semaphore=asyncio.Semaphore(4), climate_provider=climate_provider,
                forecast_provider=forecast_provider,
                soil_reader=lambda point: soil_data(),
                search_provider=lambda question, pool: asyncio.sleep(0, result=[]),
            )
            await asyncio.gather(tools.get_climate(), tools.get_forecast())

    assert len(climate_points) == 1
    assert len(forecast_points) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "incomplete_field",
    [
        "missing_months",
        "period_complete",
        "temperature_period_complete",
        "daily_temperature_absent",
        "daily_coverage_complete",
        "daily_period_complete",
    ],
)
async def test_incomplete_climate_is_reported_as_partial_and_refetched(
    incomplete_field,
):
    from app.agent.tools import AgentToolset

    complete = climate_data()
    if incomplete_field == "missing_months":
        partial = replace(complete, missing_months=("199103",))
    elif incomplete_field == "period_complete":
        partial = replace(complete, period_complete=False)
    elif incomplete_field == "temperature_period_complete":
        partial = replace(complete, temperature_period_complete=False)
    elif incomplete_field == "daily_temperature_absent":
        partial = replace(complete, daily_temperature=None)
    elif incomplete_field == "daily_coverage_complete":
        partial = replace(
            complete,
            daily_temperature=replace(complete.daily_temperature, coverage_complete=False),
        )
    else:
        partial = replace(
            complete,
            daily_temperature=replace(complete.daily_temperature, period_complete=False),
        )

    calls = 0

    async def climate_provider(point, client, store):
        nonlocal calls
        calls += 1
        return partial if calls == 1 else complete

    climate_cache = AsyncTTLCache()
    async with httpx.AsyncClient() as client:
        def toolset():
            return AgentToolset(
                point=POINT, question="climate", client=client, pool=object(),
                climate_cache=climate_cache, forecast_cache=AsyncTTLCache(),
                semaphore=asyncio.Semaphore(5), climate_provider=climate_provider,
            )

        first = toolset()
        first_status = await first.get_climate()
        second = toolset()
        second_status = await second.get_climate()
        third = toolset()
        third_status = await third.get_climate()

    assert calls == 2
    assert first.climate == partial
    assert first.climate.available is True
    assert first.climate.annual_precipitation_mm == 500.0
    assert first_status["available"] is True
    assert first_status["partial"] is True
    assert "incomplete" in first_status["reason"]
    assert second.climate == complete
    assert third.climate == complete
    assert second_status["partial"] is False
    assert third_status["partial"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["get_soil", "search_crop_profiles"])
async def test_timeout_includes_wait_for_shared_semaphore(tool_name):
    from app.agent.tools import AgentToolset, ToolTimeouts

    semaphore = asyncio.Semaphore(1)
    await semaphore.acquire()
    async with httpx.AsyncClient() as client:
        tools = AgentToolset(
            point=POINT, question="Какие культуры?", client=client, pool=object(),
            climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
            semaphore=semaphore, soil_reader=lambda point: soil_data(),
            search_provider=lambda question, pool: asyncio.sleep(0, result=[search_hit()]),
            timeouts=ToolTimeouts(soil=0.01, search=0.01),
        )
        try:
            status = await asyncio.wait_for(getattr(tools, tool_name)(), timeout=0.2)
        finally:
            semaphore.release()

    assert status["available"] is False
    assert status["reason"] == "timeout"


@pytest.mark.asyncio
async def test_timed_out_soil_read_keeps_slot_until_worker_finishes():
    from app.agent.tools import AgentToolset, ToolTimeouts

    semaphore = asyncio.Semaphore(1)
    worker_started = threading.Event()
    worker_release = threading.Event()
    calls = 0

    def slow_soil(point):
        nonlocal calls
        calls += 1
        worker_started.set()
        worker_release.wait(timeout=1.0)
        return soil_data()

    async with httpx.AsyncClient() as client:
        def toolset():
            return AgentToolset(
                point=POINT, question="Почва?", client=client, pool=object(),
                climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
                semaphore=semaphore, soil_reader=slow_soil,
                search_provider=lambda question, pool: asyncio.sleep(0, result=[]),
                timeouts=ToolTimeouts(soil=0.02),
            )

        try:
            first = toolset()
            first_status = await first.get_soil()
            assert worker_started.is_set()
            assert first_status["reason"] == "timeout"

            second = toolset()
            second_status = await asyncio.wait_for(second.get_soil(), timeout=0.2)
            assert second_status["reason"] == "timeout"
            assert calls == 1
        finally:
            worker_release.set()

        async def slot_released():
            await semaphore.acquire()
            semaphore.release()

        await asyncio.wait_for(slot_released(), timeout=0.2)
        third = toolset()
        third_status = await third.get_soil()
        assert third_status["available"] is True
        assert calls == 2


@pytest.mark.asyncio
async def test_five_timed_out_soil_reads_leave_capacity_for_climate_and_forecast():
    from app.agent.tools import AgentToolset, ToolTimeouts

    semaphore = asyncio.Semaphore(5)
    worker_release = threading.Event()
    worker_started = asyncio.Event()
    calls_lock = threading.Lock()
    calls = 0
    loop = asyncio.get_running_loop()

    def stalled_soil(point):
        nonlocal calls
        with calls_lock:
            calls += 1
            if calls == 1:
                loop.call_soon_threadsafe(worker_started.set)
        worker_release.wait(timeout=3.0)
        return soil_data()

    async def climate_provider(point, client, store):
        return climate_data()

    async def forecast_provider(point, client):
        return forecast_data()

    async with httpx.AsyncClient() as client:
        def toolset():
            return AgentToolset(
                point=POINT, question="soil", client=client, pool=object(),
                climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
                semaphore=semaphore, climate_provider=climate_provider,
                forecast_provider=forecast_provider, soil_reader=stalled_soil,
                timeouts=ToolTimeouts(soil=0.1, climate=0.4, forecast=0.4),
            )

        soils = [asyncio.create_task(toolset().get_soil()) for _ in range(5)]
        try:
            await asyncio.wait_for(worker_started.wait(), timeout=1.0)
            soil_statuses = await asyncio.gather(*soils)
            climate_status, forecast_status = await asyncio.gather(
                toolset().get_climate(), toolset().get_forecast()
            )
            assert all(status["reason"] == "timeout" for status in soil_statuses)
            assert climate_status["available"] is True
            assert forecast_status["available"] is True
            assert calls == 1
        finally:
            worker_release.set()
            await asyncio.gather(*soils)


@pytest.mark.asyncio
async def test_stalled_search_and_soil_leave_two_slots_for_climate_and_forecast(monkeypatch):
    from app.agent.tools import AgentToolset, ToolTimeouts

    semaphore = asyncio.Semaphore(5)
    release_workers = threading.Event()
    searches_started = asyncio.Event()
    soil_started = asyncio.Event()
    sources_started = asyncio.Event()
    calls_lock = threading.Lock()
    search_calls = 0
    soil_calls = 0
    source_calls = 0
    loop = asyncio.get_running_loop()

    def stalled_search():
        nonlocal search_calls
        with calls_lock:
            search_calls += 1
            if search_calls == 2:
                loop.call_soon_threadsafe(searches_started.set)
        release_workers.wait(timeout=3.0)
        return [search_hit()]

    async def thread_search(question, connection_or_pool):
        return await asyncio.to_thread(stalled_search)

    def stalled_soil(point):
        nonlocal soil_calls
        with calls_lock:
            soil_calls += 1
            if soil_calls == 1:
                loop.call_soon_threadsafe(soil_started.set)
        release_workers.wait(timeout=3.0)
        return soil_data()

    async def source_result(value):
        nonlocal source_calls
        source_calls += 1
        if source_calls == 2:
            sources_started.set()
        await sources_started.wait()
        return value

    async def climate_provider(point, client, store):
        return await source_result(climate_data())

    async def forecast_provider(point, client):
        return await source_result(forecast_data())

    monkeypatch.setattr("app.agent.tools.search_profiles", thread_search)
    async with httpx.AsyncClient() as client:
        def toolset():
            return AgentToolset(
                point=POINT, question="What to plant?", client=client, pool=object(),
                climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
                semaphore=semaphore, climate_provider=climate_provider,
                forecast_provider=forecast_provider, soil_reader=stalled_soil,
                timeouts=ToolTimeouts(search=0.1, soil=0.1, climate=0.4, forecast=0.4),
            )

        searches = [asyncio.create_task(toolset().search_crop_profiles()) for _ in range(2)]
        soils = []
        try:
            await asyncio.wait_for(searches_started.wait(), timeout=1.0)
            soils = [asyncio.create_task(toolset().get_soil()) for _ in range(5)]
            await asyncio.wait_for(soil_started.wait(), timeout=1.0)
            search_statuses = await asyncio.gather(*searches)
            soil_statuses = await asyncio.gather(*soils)
            climate_status, forecast_status = await asyncio.gather(
                toolset().get_climate(), toolset().get_forecast()
            )
            assert all(status["reason"] == "timeout" for status in search_statuses)
            assert all(status["reason"] == "timeout" for status in soil_statuses)
            assert climate_status["available"] is True
            assert forecast_status["available"] is True
            assert search_calls == 2
            assert soil_calls == 1
        finally:
            release_workers.set()
            await asyncio.gather(*searches, *soils)


@pytest.mark.asyncio
async def test_timed_out_async_searches_release_slots_for_other_sources():
    from app.agent.tools import AgentToolset, ToolTimeouts

    semaphore = asyncio.Semaphore(5)
    search_release = asyncio.Event()
    two_searches_started = asyncio.Event()
    started = 0

    async def stalled_search(question, pool):
        nonlocal started
        started += 1
        if started == 2:
            two_searches_started.set()
        await search_release.wait()
        return [search_hit()]

    async def climate_provider(point, client, store):
        return climate_data()

    async def forecast_provider(point, client):
        return forecast_data()

    async with httpx.AsyncClient() as client:
        def toolset():
            return AgentToolset(
                point=POINT, question="What to plant?", client=client, pool=object(),
                climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
                semaphore=semaphore, climate_provider=climate_provider,
                forecast_provider=forecast_provider, soil_reader=lambda point: soil_data(),
                search_provider=stalled_search,
                timeouts=ToolTimeouts(search=0.05, climate=0.1),
            )

        searches = [asyncio.create_task(toolset().search_crop_profiles()) for _ in range(5)]
        try:
            await asyncio.wait_for(two_searches_started.wait(), timeout=0.2)
            statuses = await asyncio.gather(*searches)
            assert all(status["reason"] == "timeout" for status in statuses)

            independent = await asyncio.gather(
                toolset().get_climate(), toolset().get_forecast(), toolset().get_soil()
            )
            assert all(status["available"] for status in independent)
            assert started == 2
        finally:
            search_release.set()
            await asyncio.gather(*searches)


@pytest.mark.asyncio
async def test_timed_out_default_search_keeps_slot_until_embedding_thread_finishes(monkeypatch):
    from app.agent.tools import AgentToolset, ToolTimeouts

    semaphore = asyncio.Semaphore(1)
    worker_started = threading.Event()
    worker_release = threading.Event()
    calls = 0

    def slow_embedding():
        nonlocal calls
        calls += 1
        worker_started.set()
        worker_release.wait(timeout=1.0)
        return [search_hit()]

    async def thread_search(question, connection_or_pool):
        return await asyncio.to_thread(slow_embedding)

    monkeypatch.setattr("app.agent.tools.search_profiles", thread_search)

    async with httpx.AsyncClient() as client:
        def toolset():
            return AgentToolset(
                point=POINT, question="What to plant?", client=client, pool=object(),
                climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
                semaphore=semaphore,
                timeouts=ToolTimeouts(search=0.02),
            )

        try:
            first = await toolset().search_crop_profiles()
            assert worker_started.is_set()
            assert first["reason"] == "timeout"

            second = await asyncio.wait_for(toolset().search_crop_profiles(), timeout=0.2)
            assert second["reason"] == "timeout"
            assert calls == 1
        finally:
            worker_release.set()

        async def slot_released():
            await semaphore.acquire()
            semaphore.release()

        await asyncio.wait_for(slot_released(), timeout=0.2)
        third = await toolset().search_crop_profiles()
        assert third["available"] is True
        assert calls == 2


@pytest.mark.asyncio
async def test_timed_out_default_searches_leave_other_sources_capacity_and_bound_threads(monkeypatch):
    from app.agent.tools import AgentToolset, ToolTimeouts

    semaphore = asyncio.Semaphore(5)
    worker_release = threading.Event()
    two_workers_started = asyncio.Event()
    calls_lock = threading.Lock()
    calls = 0
    loop = asyncio.get_running_loop()

    def slow_embedding():
        nonlocal calls
        with calls_lock:
            calls += 1
            if calls == 2:
                loop.call_soon_threadsafe(two_workers_started.set)
        worker_release.wait(timeout=1.0)
        return [search_hit()]

    async def thread_search(question, connection_or_pool):
        return await asyncio.to_thread(slow_embedding)

    async def climate_provider(point, client, store):
        return climate_data()

    async def forecast_provider(point, client):
        return forecast_data()

    monkeypatch.setattr("app.agent.tools.search_profiles", thread_search)

    async with httpx.AsyncClient() as client:
        def toolset():
            return AgentToolset(
                point=POINT, question="What to plant?", client=client, pool=object(),
                climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
                semaphore=semaphore, climate_provider=climate_provider,
                forecast_provider=forecast_provider, soil_reader=lambda point: soil_data(),
                timeouts=ToolTimeouts(search=0.05, climate=0.1),
            )

        searches = [asyncio.create_task(toolset().search_crop_profiles()) for _ in range(5)]
        try:
            await asyncio.wait_for(two_workers_started.wait(), timeout=0.2)
            statuses = await asyncio.gather(*searches)
            assert all(status["reason"] == "timeout" for status in statuses)

            independent = await asyncio.gather(
                toolset().get_climate(), toolset().get_forecast(), toolset().get_soil()
            )
            assert all(status["available"] for status in independent)
            assert calls == 2
        finally:
            worker_release.set()
            await asyncio.gather(*searches)


@pytest.mark.asyncio
async def test_climate_queue_does_not_consume_provider_timeout():
    from app.agent.tools import AgentToolset, ToolTimeouts

    semaphore = asyncio.Semaphore(1)
    await semaphore.acquire()

    async def slow_climate(point, client, store):
        await asyncio.sleep(0.07)
        return climate_data()

    async with httpx.AsyncClient() as client:
        tools = AgentToolset(
            point=POINT, question="Климат?", client=client, pool=object(),
            climate_cache=AsyncTTLCache(), forecast_cache=AsyncTTLCache(),
            semaphore=semaphore, climate_provider=slow_climate,
            timeouts=ToolTimeouts(climate=0.1),
        )
        pending = asyncio.create_task(tools.get_climate())
        await asyncio.sleep(0.07)
        semaphore.release()
        status = await pending

    assert status["available"] is True
    assert tools.climate.annual_precipitation_mm == 500.0
