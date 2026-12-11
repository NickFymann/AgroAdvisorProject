"""Observable TTL and single-flight behavior for provider data."""

import asyncio

import pytest

from app.cache import AsyncTTLCache, climate_cache_key, forecast_cache_key
from app.geo import Point


@pytest.mark.asyncio
async def test_concurrent_calls_share_one_load() -> None:
    cache = AsyncTTLCache(max_size=2)
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return {"source": "NASA POWER"}

    first = asyncio.create_task(cache.get_or_load("climate", load, 60))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
    except TimeoutError:
        first.cancel()
        pytest.fail("the loader was not called")
    second = asyncio.create_task(cache.get_or_load("climate", load, 60))
    await asyncio.sleep(0)
    assert not second.done()
    release.set()

    assert await asyncio.gather(first, second) == [
        {"source": "NASA POWER"},
        {"source": "NASA POWER"},
    ]
    assert await cache.get_or_load("climate", load, 60) == {"source": "NASA POWER"}
    assert calls == 1


@pytest.mark.asyncio
async def test_expired_and_evicted_values_are_reloaded() -> None:
    now = [100.0]
    cache = AsyncTTLCache(max_size=2, clock=lambda: now[0])
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        return calls

    assert await cache.get_or_load("a", load, 10) == 1
    now[0] = 109.0
    assert await cache.get_or_load("a", load, 10) == 1
    now[0] = 110.0
    assert await cache.get_or_load("a", load, 10) == 2
    assert await cache.get_or_load("b", load, 10) == 3
    assert await cache.get_or_load("c", load, 10) == 4
    assert await cache.get_or_load("a", load, 10) == 5


@pytest.mark.asyncio
async def test_failed_load_is_not_cached() -> None:
    cache = AsyncTTLCache()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("provider unavailable")
        return "recovered"

    with pytest.raises(RuntimeError, match="provider unavailable"):
        await cache.get_or_load("forecast", load, 60)
    assert await cache.get_or_load("forecast", load, 60) == "recovered"
    assert calls == 2


@pytest.mark.asyncio
async def test_timeout_of_first_waiter_does_not_cancel_shared_load() -> None:
    cache = AsyncTTLCache()
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return "climate available"

    first = asyncio.create_task(
        asyncio.wait_for(cache.get_or_load("climate", load, 60), timeout=0.05)
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    second = asyncio.create_task(cache.get_or_load("climate", load, 60))
    await asyncio.sleep(0)
    assert not second.done()
    with pytest.raises(TimeoutError):
        await first
    release.set()
    assert await asyncio.wait_for(second, timeout=1) == "climate available"
    assert await cache.get_or_load("climate", load, 60) == "climate available"
    assert calls == 1


@pytest.mark.asyncio
async def test_timeout_of_last_waiter_cancels_load_and_allows_retry() -> None:
    cache = AsyncTTLCache()
    cancelled = asyncio.Event()
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        if calls == 1:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return "retry succeeded"

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(cache.get_or_load("forecast", load, 60), timeout=0.05)
    try:
        await asyncio.wait_for(cancelled.wait(), timeout=1)
    except TimeoutError:
        pytest.fail("orphaned provider load was not cancelled")
    assert await asyncio.wait_for(cache.get_or_load("forecast", load, 60), timeout=1) == "retry succeeded"
    assert calls == 2


def test_provider_keys_separate_period_parameters_and_exact_forecast_point() -> None:
    first = Point(lat=47.2357, lon=39.7015)
    same_cell = Point(lat=47.21, lon=39.69)
    assert climate_cache_key(first) == climate_cache_key(same_cell)
    assert climate_cache_key(first, period="2001-2020") != climate_cache_key(first)
    assert climate_cache_key(first, parameters=("PRECTOTCORR",)) != climate_cache_key(first)
    assert forecast_cache_key(first) != forecast_cache_key(same_cell)
