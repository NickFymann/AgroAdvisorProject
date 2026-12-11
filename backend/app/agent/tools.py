"""Per-invocation adapters for the four ADK Python tools."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable, TypeVar
from weakref import WeakKeyDictionary

import asyncpg
import httpx

from app.cache import (
    CLIMATE_TTL_SECONDS,
    FORECAST_TTL_SECONDS,
    AsyncTTLCache,
    climate_cache_key,
    forecast_cache_key,
)
from app.crops.search import CropSearchHit, search_crop_profiles as search_profiles
from app.geo import Point, validate_region
from app.providers.nasa_power import (
    API_URL as CLIMATE_URL,
    BASELINE_END,
    BASELINE_START,
    ClimateData,
    get_climate as fetch_climate,
)
from app.providers.open_meteo import (
    API_URL as FORECAST_URL,
    TIMEZONE,
    ForecastData,
    get_forecast as fetch_forecast,
)
from app.providers.soilgrids import SoilData, get_soil as read_soil
from app.providers.temperature_store import TemperatureStore


ClimateProvider = Callable[
    [Point, httpx.AsyncClient, TemperatureStore], Awaitable[ClimateData]
]
ForecastProvider = Callable[[Point, httpx.AsyncClient], Awaitable[ForecastData]]
SoilReader = Callable[[Point], SoilData]
SearchProvider = Callable[[str, asyncpg.Pool], Awaitable[list[CropSearchHit]]]
_Result = TypeVar("_Result")
_SEARCH_SEMAPHORES: WeakKeyDictionary[asyncio.Semaphore, asyncio.Semaphore] = (
    WeakKeyDictionary()
)
_SOIL_SEMAPHORES: WeakKeyDictionary[asyncio.Semaphore, asyncio.Semaphore] = (
    WeakKeyDictionary()
)


def _search_semaphore_for(shared: asyncio.Semaphore) -> asyncio.Semaphore:
    gate = _SEARCH_SEMAPHORES.get(shared)
    if gate is None:
        gate = asyncio.Semaphore(2)
        _SEARCH_SEMAPHORES[shared] = gate
    return gate


def _soil_semaphore_for(shared: asyncio.Semaphore) -> asyncio.Semaphore:
    gate = _SOIL_SEMAPHORES.get(shared)
    if gate is None:
        gate = asyncio.Semaphore(1)
        _SOIL_SEMAPHORES[shared] = gate
    return gate


@dataclass(frozen=True)
class ToolTimeouts:
    climate: float = 120.0
    forecast: float = 25.0
    soil: float = 10.0
    search: float = 60.0

    def __post_init__(self) -> None:
        for value in (self.climate, self.forecast, self.soil, self.search):
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError("tool timeouts must be positive and finite")


class _Uncacheable(Exception):
    def __init__(self, result: ClimateData | ForecastData) -> None:
        self.result = result
        super().__init__(result.reason or "provider data is incomplete")


def _finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _climate_complete(result: ClimateData) -> bool:
    daily = result.daily_temperature
    return (
        result.available
        and _finite_number(result.mean_temperature_c)
        and _finite_number(result.annual_precipitation_mm)
        and not result.reason
        and not result.missing_months
        and result.period_complete
        and result.temperature_period_complete is True
        and daily is not None
        and daily.available
        and daily.coverage_complete
        and daily.period_complete
        and bool(daily.values)
        and all(_finite_number(value) for value in daily.values.values())
        and not daily.missing_dates
        and not daily.reason
    )


async def _default_climate(
    point: Point, client: httpx.AsyncClient, store: TemperatureStore
) -> ClimateData:
    return await fetch_climate(point, client=client, temperature_store=store)


async def _default_forecast(point: Point, client: httpx.AsyncClient) -> ForecastData:
    return await fetch_forecast(point, client=client)


async def _default_search(question: str, pool: asyncpg.Pool) -> list[CropSearchHit]:
    return await search_profiles(question, connection_or_pool=pool)


def _failure_reason(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "timeout"
    return f"provider_error:{type(exc).__name__}"


class AgentToolset:
    """Keep typed values for Python assessment and return small ADK tool statuses."""

    def __init__(
        self,
        *,
        point: Point,
        question: str,
        client: httpx.AsyncClient,
        pool: asyncpg.Pool,
        climate_cache: AsyncTTLCache,
        forecast_cache: AsyncTTLCache,
        semaphore: asyncio.Semaphore,
        search_semaphore: asyncio.Semaphore | None = None,
        climate_provider: ClimateProvider | None = None,
        forecast_provider: ForecastProvider | None = None,
        soil_reader: SoilReader | None = None,
        search_provider: SearchProvider | None = None,
        search_source: str = "pgvector / ECOCROP",
        timeouts: ToolTimeouts | None = None,
    ) -> None:
        self.point = validate_region(point)
        self.question = question
        self.client = client
        self.pool = pool
        self.climate_cache = climate_cache
        self.forecast_cache = forecast_cache
        self.semaphore = semaphore
        self.search_semaphore = search_semaphore or _search_semaphore_for(semaphore)
        self.soil_semaphore = _soil_semaphore_for(semaphore)
        self.climate_provider = climate_provider or _default_climate
        self.forecast_provider = forecast_provider or _default_forecast
        self.soil_reader = soil_reader or read_soil
        self.search_provider = search_provider or _default_search
        self.search_source = search_source
        self.timeouts = timeouts or ToolTimeouts()
        self.climate: ClimateData | None = None
        self.forecast: ForecastData | None = None
        self.soil: SoilData | None = None
        self.snippets: list[CropSearchHit] | None = None

    async def _with_held_slot(
        self, work: Callable[[], Awaitable[_Result]], timeout: float, *,
        cancel_on_timeout: bool = False,
        extra_semaphore: asyncio.Semaphore | None = None,
    ) -> _Result:
        """Time out queue and work; retain the slot while uncancellable work runs."""

        async def run() -> _Result:
            slots = (
                (extra_semaphore, self.semaphore)
                if extra_semaphore is not None else (self.semaphore,)
            )
            acquired: list[asyncio.Semaphore] = []
            try:
                for slot in slots:
                    await slot.acquire()
                    acquired.append(slot)
                task = asyncio.create_task(work())
            except BaseException:
                for slot in reversed(acquired):
                    slot.release()
                raise

            def release_when_finished(done: asyncio.Task[_Result]) -> None:
                for slot in reversed(acquired):
                    slot.release()
                if not done.cancelled():
                    done.exception()  # Retrieve a late error after caller timeout.

            task.add_done_callback(release_when_finished)
            if cancel_on_timeout:
                return await task
            return await asyncio.shield(task)

        return await asyncio.wait_for(run(), timeout=timeout)

    async def get_climate(self) -> dict:
        """Read NASA climate with a cell- and period-specific successful cache."""

        async def load() -> ClimateData:
            await asyncio.wait_for(
                self.semaphore.acquire(), timeout=min(30.0, self.timeouts.climate)
            )
            try:
                result = await asyncio.wait_for(
                    self.climate_provider(
                        self.point, self.client, TemperatureStore(self.pool)
                    ),
                    timeout=self.timeouts.climate,
                )
            finally:
                self.semaphore.release()
            if not _climate_complete(result):
                raise _Uncacheable(result)
            return result

        try:
            self.climate = await self.climate_cache.get_or_load(
                climate_cache_key(self.point), load, CLIMATE_TTL_SECONDS
            )
        except _Uncacheable as exc:
            self.climate = exc.result
        except Exception as exc:
            reason = _failure_reason(exc)
            self.climate = ClimateData(
                source="NASA POWER",
                source_url=CLIMATE_URL,
                available=False,
                period=f"{BASELINE_START}-{BASELINE_END}",
                mean_temperature_c=None,
                annual_precipitation_mm=None,
                monthly_precipitation_mm={},
                missing_months=(),
                complete_years=(),
                period_complete=False,
                temperature_period_complete=False,
                reason=reason,
            )
        partial = self.climate.available and not _climate_complete(self.climate)
        reason = self.climate.reason
        if partial:
            reason = (
                f"incomplete_climate_data: {reason}"
                if reason else "incomplete_climate_data"
            )
        return {
            "name": "climate",
            "source": self.climate.source,
            "available": self.climate.available,
            "partial": partial,
            "reason": reason,
        }

    async def get_forecast(self) -> dict:
        """Read a short-lived, exact-point weather forecast."""

        async def load() -> ForecastData:
            async with self.semaphore:
                result = await self.forecast_provider(self.point, self.client)
            if not result.available or result.partial:
                raise _Uncacheable(result)
            return result

        try:
            self.forecast = await asyncio.wait_for(
                self.forecast_cache.get_or_load(
                    forecast_cache_key(self.point), load, FORECAST_TTL_SECONDS
                ),
                timeout=self.timeouts.forecast,
            )
        except _Uncacheable as exc:
            self.forecast = exc.result
        except Exception as exc:
            self.forecast = ForecastData(
                source="Open-Meteo",
                source_url=FORECAST_URL,
                available=False,
                timezone=TIMEZONE,
                retrieved_at=datetime.now(timezone.utc),
                days=(),
                reason=_failure_reason(exc),
            )
        return {
            "name": "forecast",
            "source": self.forecast.source,
            "available": self.forecast.available,
            "partial": self.forecast.partial,
            "reason": self.forecast.reason,
        }

    async def get_soil(self) -> dict:
        """Read the raster from a worker thread so it cannot block the loop."""
        try:
            self.soil = await self._with_held_slot(
                lambda: asyncio.to_thread(self.soil_reader, self.point),
                self.timeouts.soil,
                extra_semaphore=self.soil_semaphore,
            )
        except Exception as exc:
            self.soil = SoilData(available=False, reason=_failure_reason(exc))
        return {
            "name": "soil",
            "source": self.soil.source,
            "available": self.soil.available,
            "reason": self.soil.reason,
        }

    async def search_crop_profiles(self) -> dict:
        """Retrieve explanatory snippets without affecting the profile set."""
        try:
            # The built-in search starts an embedding thread, which keeps its slot
            # after timeout; injected async providers can be cancelled promptly.
            self.snippets = await self._with_held_slot(
                lambda: self.search_provider(self.question, self.pool),
                self.timeouts.search,
                cancel_on_timeout=self.search_provider is not _default_search,
                extra_semaphore=self.search_semaphore,
            )
            reason = None if self.snippets else "no_matching_profiles"
        except Exception as exc:
            self.snippets = []
            reason = _failure_reason(exc)
        return {
            "name": "crop_search",
            "source": self.search_source,
            "available": bool(self.snippets),
            "reason": reason,
        }
