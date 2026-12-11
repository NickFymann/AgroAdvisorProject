"""Small, bounded, single-flight caches for provider responses."""

from __future__ import annotations

import asyncio
import math
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from time import monotonic
from typing import Any

from app.geo import Point
from app.providers.nasa_power import (
    BASELINE_END,
    BASELINE_START,
    DAILY_END,
    DAILY_START,
    source_cell_for_point,
)


CLIMATE_TTL_SECONDS = 24 * 60 * 60
FORECAST_TTL_SECONDS = 5 * 60
DEFAULT_CLIMATE_PERIOD = (
    f"monthly:{BASELINE_START}-{BASELINE_END};"
    f"daily:{DAILY_START.isoformat()}-{DAILY_END.isoformat()}:LST"
)
DEFAULT_CLIMATE_PARAMETERS = ("T2M", "PRECTOTCORR", "T2M_DAILY_LST")


def climate_cache_key(
    point: Point,
    *,
    period: str = DEFAULT_CLIMATE_PERIOD,
    parameters: tuple[str, ...] = DEFAULT_CLIMATE_PARAMETERS,
) -> tuple[str, str, str, tuple[str, ...]]:
    """Keep the source grid cell, baseline and requested data in the key."""
    return ("climate", source_cell_for_point(point), period, tuple(sorted(parameters)))


def forecast_cache_key(point: Point) -> tuple[str, float, float]:
    """Forecasts are local and short-lived; retain exact request coordinates."""
    return ("forecast", point.lat, point.lon)


class AsyncTTLCache:
    """Cache successful loads with LRU eviction, sharing concurrent loads."""

    def __init__(
        self,
        max_size: int = 64,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if isinstance(max_size, bool) or not isinstance(max_size, int) or max_size < 1:
            raise ValueError("max_size must be a positive integer")
        self.max_size = max_size
        self._clock = clock
        self._lock = asyncio.Lock()
        self._entries: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._inflight: dict[Hashable, asyncio.Task[Any]] = {}
        self._waiters: dict[asyncio.Task[Any], int] = {}

    def _remove_expired(self, now: float) -> None:
        for key, (expires_at, _) in list(self._entries.items()):
            if expires_at <= now:
                del self._entries[key]

    @staticmethod
    def _consume_unobserved_error(task: asyncio.Task[Any]) -> None:
        # The last waiter may have timed out before the provider failed.
        if not task.cancelled():
            task.exception()

    async def _load(
        self,
        key: Hashable,
        loader: Callable[[], Awaitable[Any]],
        ttl_seconds: float,
    ) -> Any:
        task = asyncio.current_task()
        try:
            value = await loader()
            async with self._lock:
                self._remove_expired(self._clock())
                self._entries[key] = (self._clock() + ttl_seconds, value)
                self._entries.move_to_end(key)
                while len(self._entries) > self.max_size:
                    self._entries.popitem(last=False)
            return value
        finally:
            async with self._lock:
                if self._inflight.get(key) is task:
                    del self._inflight[key]

    async def get_or_load(
        self,
        key: Hashable,
        loader: Callable[[], Awaitable[Any]],
        ttl_seconds: float,
    ) -> Any:
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or not math.isfinite(ttl_seconds)
            or ttl_seconds <= 0
        ):
            raise ValueError("ttl_seconds must be positive and finite")

        async with self._lock:
            self._remove_expired(self._clock())
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached[1]
            task = self._inflight.get(key)
            if task is None:
                task = asyncio.create_task(self._load(key, loader, ttl_seconds))
                task.add_done_callback(self._consume_unobserved_error)
                self._inflight[key] = task
            self._waiters[task] = self._waiters.get(task, 0) + 1

        try:
            return await asyncio.shield(task)
        finally:
            async with self._lock:
                remaining = self._waiters[task] - 1
                if remaining:
                    self._waiters[task] = remaining
                else:
                    del self._waiters[task]
                    if not task.done():
                        if self._inflight.get(key) is task:
                            del self._inflight[key]
                        task.cancel()
