"""Historical monthly climate and daily temperature from NASA POWER."""

from __future__ import annotations

import asyncio
import calendar
import math
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Mapping

import asyncpg
import httpx

from app.geo import Point, validate_region

if TYPE_CHECKING:
    from app.providers.temperature_store import TemperatureStore


SOURCE = "NASA POWER"
API_URL = "https://power.larc.nasa.gov/api/temporal/monthly/point"
DAILY_API_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"
BASELINE_START = 1991
BASELINE_END = 2020
DAILY_START = date(1990, 1, 1)
DAILY_END = date(2020, 12, 31)
_MONTHLY_TIMEOUT_SECONDS = 90.0
_DAILY_TIMEOUT_SECONDS = 90.0
STORAGE_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError)


class _AutomaticTemperatureStore:
    """Distinguish the default database cache from explicit HTTP-only calls."""


_AUTO_STORE = _AutomaticTemperatureStore()


@dataclass(frozen=True)
class DailyTemperature:
    source: str
    source_cell: str
    source_url: str
    available: bool
    start_date: date
    end_date: date
    values: Mapping[date, float | None]
    missing_dates: tuple[date, ...]
    coverage_complete: bool
    period_complete: bool
    time_standard: str
    temperature_unit: str
    data_version: str | None
    retrieved_at: datetime | None
    reason: str | None


@dataclass(frozen=True)
class ClimateData:
    source: str
    source_url: str
    available: bool
    period: str
    mean_temperature_c: float | None
    annual_precipitation_mm: float | None
    monthly_precipitation_mm: Mapping[str, float | None]
    missing_months: tuple[str, ...]
    complete_years: tuple[int, ...]
    period_complete: bool
    temperature_period_complete: bool | None = None
    temperature_unit: str = "°C"
    precipitation_unit: str = "mm"
    data_version: str | None = None
    reason: str | None = None
    daily_temperature: DailyTemperature | None = None


def _calendar_days(start_date: date, end_date: date):
    day = start_date
    while day <= end_date:
        yield day
        day += timedelta(days=1)


def source_cell_for_point(point: Point) -> str:
    """Identify the nearest native MERRA-2 temperature grid center.

    MERRA-2 centers are at -90 + j*0.5 latitude and -180 + i*0.625
    longitude. Exact grid boundaries retain a point-specific key because
    the upstream tie rule is not specified.
    """
    latitude_index = (point.lat + 90.0) / 0.5
    longitude_index = (point.lon + 180.0) / 0.625
    for index in (latitude_index, longitude_index):
        if math.isclose(index % 1, 0.5, abs_tol=1e-10):
            return f"MERRA2:point:{point.lat!r}:{point.lon!r}"
    latitude_center = -90.0 + math.floor(latitude_index + 0.5) * 0.5
    longitude_center = -180.0 + math.floor(longitude_index + 0.5) * 0.625
    return f"MERRA2:{latitude_center:.3f}:{longitude_center:.3f}"


def _daily_result(
    values: Mapping[date, float | None],
    start_date: date,
    end_date: date,
    *,
    source_cell: str,
    source_url: str,
    time_standard: str,
    data_version: str | None,
    retrieved_at: datetime | None,
) -> DailyTemperature:
    expected_dates = tuple(_calendar_days(start_date, end_date))
    missing_dates = tuple(day for day in expected_dates if values.get(day) is None)
    coverage_complete = all(day in values for day in expected_dates)
    available = any(value is not None for value in values.values())
    period_complete = coverage_complete and not missing_dates
    if not coverage_complete:
        reason = "Incomplete daily temperature response"
    elif not available:
        reason = "No daily temperature values"
    elif not period_complete:
        reason = "Daily temperature contains missing values"
    else:
        reason = None
    return DailyTemperature(
        source=SOURCE,
        source_cell=source_cell,
        source_url=source_url,
        available=available,
        start_date=start_date,
        end_date=end_date,
        values=values,
        missing_dates=missing_dates,
        coverage_complete=coverage_complete,
        period_complete=period_complete,
        time_standard=time_standard,
        temperature_unit="°C",
        data_version=data_version,
        retrieved_at=retrieved_at,
        reason=reason,
    )


def _unavailable_daily(source_cell: str, exc: Exception) -> DailyTemperature:
    reason = str(exc) or (
        "Daily temperature timed out" if isinstance(exc, TimeoutError) else type(exc).__name__
    )
    return DailyTemperature(
        source=SOURCE,
        source_cell=source_cell,
        source_url=DAILY_API_URL,
        available=False,
        start_date=DAILY_START,
        end_date=DAILY_END,
        values={},
        missing_dates=(),
        coverage_complete=False,
        period_complete=False,
        time_standard="LST",
        temperature_unit="°C",
        data_version=None,
        retrieved_at=None,
        reason=reason,
    )


def parse_daily_temperature(
    payload: Mapping[str, Any],
    start_date: date = DAILY_START,
    end_date: date = DAILY_END,
) -> DailyTemperature:
    """Parse dated T2M values, retaining fill markers as missing days."""
    if start_date > end_date:
        raise ValueError("Invalid daily temperature period")
    if payload["parameters"]["T2M"]["units"] != "C":
        raise ValueError("Unexpected NASA POWER daily temperature units")
    header = payload["header"]
    if header["time_standard"] != "LST":
        raise ValueError("Unexpected NASA POWER daily time standard")
    raw_values = payload["properties"]["parameter"]["T2M"]
    fill_value = header["fill_value"]
    values: dict[date, float | None] = {}
    for raw_date, raw_value in raw_values.items():
        day = datetime.strptime(raw_date, "%Y%m%d").date()
        if start_date <= day <= end_date:
            values[day] = _valid_number(raw_value, fill_value)
    coordinates = payload["geometry"]["coordinates"]
    point = Point(lat=coordinates[1], lon=coordinates[0])
    return _daily_result(
        values,
        start_date,
        end_date,
        source_cell=source_cell_for_point(point),
        source_url=DAILY_API_URL,
        time_standard="LST",
        data_version=header["api"]["version"],
        retrieved_at=None,
    )


def _valid_number(value: Any, fill_value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    number = float(value)
    if not math.isfinite(number) or number == fill_value:
        return None
    return number


def parse_climate(
    payload: Mapping[str, Any], start_year: int = BASELINE_START, end_year: int = BASELINE_END
) -> ClimateData:
    """Convert monthly mean precipitation (mm/day) to complete annual totals."""
    if start_year > end_year:
        raise ValueError("Invalid climate period")
    parameters = payload["properties"]["parameter"]
    units = payload["parameters"]
    if units["PRECTOTCORR"]["units"] != "mm/day":
        raise ValueError("Unexpected NASA POWER units")
    if "T2M" in parameters and units["T2M"]["units"] != "C":
        raise ValueError("Unexpected NASA POWER units")

    temperatures = parameters.get("T2M", {})
    precipitation = parameters["PRECTOTCORR"]
    header = payload.get("header", {})
    fill_value = header.get("fill_value", -999)
    monthly_precipitation: dict[str, float | None] = {}
    missing_months: list[str] = []
    complete_years: list[int] = []
    annual_temperatures: list[float] = []
    annual_precipitation: list[float] = []

    for year in range(start_year, end_year + 1):
        weighted_temperature = 0.0
        temperature_days = 0
        annual_rain = 0.0
        year_temperature_complete = True
        year_precipitation_complete = True
        for month in range(1, 13):
            key = f"{year}{month:02d}"
            days = calendar.monthrange(year, month)[1]
            temperature = _valid_number(temperatures.get(key), fill_value)
            rain_rate = _valid_number(precipitation.get(key), fill_value)
            if rain_rate is not None and rain_rate < 0:
                rain_rate = None
            monthly_precipitation[key] = None if rain_rate is None else rain_rate * days

            if temperature is None:
                year_temperature_complete = False
            else:
                weighted_temperature += temperature * days
                temperature_days += days
            if rain_rate is None:
                year_precipitation_complete = False
            else:
                annual_rain += rain_rate * days
            if temperature is None or rain_rate is None:
                missing_months.append(key)

        if year_temperature_complete:
            annual_temperatures.append(weighted_temperature / temperature_days)
        if year_precipitation_complete:
            annual_precipitation.append(annual_rain)
        if year_temperature_complete and year_precipitation_complete:
            complete_years.append(year)

    mean_temperature = (
        sum(annual_temperatures) / len(annual_temperatures)
        if annual_temperatures else None
    )
    mean_annual_rain = (
        sum(annual_precipitation) / len(annual_precipitation)
        if annual_precipitation else None
    )
    version = header.get("api", {}).get("version")
    return ClimateData(
        source=SOURCE,
        source_url=API_URL,
        available=mean_temperature is not None or mean_annual_rain is not None,
        period=f"{start_year}-{end_year}",
        mean_temperature_c=mean_temperature,
        annual_precipitation_mm=mean_annual_rain,
        monthly_precipitation_mm=monthly_precipitation,
        missing_months=tuple(missing_months),
        complete_years=tuple(complete_years),
        period_complete=not missing_months,
        temperature_period_complete=(
            len(annual_temperatures) == end_year - start_year + 1
        ),
        data_version=version,
        reason=None if (mean_temperature is not None or mean_annual_rain is not None)
        else "No complete annual climate series",
    )


async def get_daily_temperature(
    point: Point,
    client: httpx.AsyncClient | None = None,
    temperature_store: TemperatureStore | None | _AutomaticTemperatureStore = _AUTO_STORE,
) -> DailyTemperature:
    """Fetch T2M with the database cache unless store=None is explicit."""
    validate_region(point)
    if temperature_store is _AUTO_STORE:
        from app.db import Database, database_url_from_env
        from app.providers.temperature_store import TemperatureStore

        database = Database(database_url_from_env(), connection_timeout=10)
        try:
            try:
                store = TemperatureStore(await database.pool())
            except (*STORAGE_ERRORS, ValueError):
                return await get_daily_temperature(
                    point, client=client, temperature_store=None
                )
            return await get_daily_temperature(
                point, client=client, temperature_store=store
            )
        finally:
            await database.close()

    source_cell = source_cell_for_point(point)
    params = {
        "parameters": "T2M",
        "community": "AG",
        "latitude": point.lat,
        "longitude": point.lon,
        "format": "JSON",
        "start": DAILY_START.strftime("%Y%m%d"),
        "end": DAILY_END.strftime("%Y%m%d"),
        "time-standard": "LST",
    }

    async def fetch(active_client: httpx.AsyncClient) -> DailyTemperature:
        active_store = temperature_store
        try:
            if active_store is not None:
                try:
                    stored = await active_store.load_complete(
                        source_cell, DAILY_START, DAILY_END, "LST"
                    )
                except STORAGE_ERRORS:
                    stored = None
                    active_store = None
                if stored is not None:
                    return _daily_result(
                        stored.values,
                        DAILY_START,
                        DAILY_END,
                        source_cell=stored.source_cell,
                        source_url=stored.source_url,
                        time_standard=stored.time_standard,
                        data_version=stored.data_version,
                        retrieved_at=stored.retrieved_at,
                    )

            response = await active_client.get(DAILY_API_URL, params=params)
            response.raise_for_status()
            retrieved_at = datetime.now(timezone.utc)
            parsed = parse_daily_temperature(response.json())
            daily = replace(
                parsed,
                source_cell=source_cell,
                source_url=str(response.request.url),
                retrieved_at=retrieved_at,
            )
            if active_store is not None:
                try:
                    await active_store.save_series(
                        source_cell=source_cell,
                        start_date=DAILY_START,
                        end_date=DAILY_END,
                        time_standard="LST",
                        data_version=daily.data_version,
                        retrieved_at=retrieved_at,
                        values=daily.values,
                        source_url=daily.source_url,
                        complete=daily.coverage_complete,
                    )
                except STORAGE_ERRORS:
                    pass
            return daily
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            return _unavailable_daily(source_cell, exc)

    if client is not None:
        return await fetch(client)
    async with httpx.AsyncClient(timeout=90.0) as own_client:
        return await fetch(own_client)


async def get_monthly_climate(
    point: Point,
    client: httpx.AsyncClient | None = None,
) -> ClimateData:
    """Fetch monthly climate without fetching or storing daily temperatures."""
    validate_region(point)
    params = {
        "parameters": "T2M,PRECTOTCORR",
        "community": "AG",
        "latitude": point.lat,
        "longitude": point.lon,
        "format": "JSON",
        "start": BASELINE_START,
        "end": BASELINE_END,
    }

    async def fetch(active_client: httpx.AsyncClient) -> ClimateData:
        try:
            response = await asyncio.wait_for(
                active_client.get(API_URL, params=params),
                timeout=_MONTHLY_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            return replace(
                parse_climate(response.json()), source_url=str(response.request.url)
            )
        except Exception as exc:
            return ClimateData(
                source=SOURCE,
                source_url=API_URL,
                available=False,
                period=f"{BASELINE_START}-{BASELINE_END}",
                mean_temperature_c=None,
                annual_precipitation_mm=None,
                monthly_precipitation_mm={},
                missing_months=(),
                complete_years=(),
                period_complete=False,
                reason=(
                    "Monthly climate timed out"
                    if isinstance(exc, TimeoutError) else str(exc)
                ),
            )

    if client is not None:
        return await fetch(client)
    async with httpx.AsyncClient(timeout=90.0) as own_client:
        return await fetch(own_client)


async def get_climate(
    point: Point,
    client: httpx.AsyncClient | None = None,
    temperature_store: TemperatureStore | None | _AutomaticTemperatureStore = _AUTO_STORE,
) -> ClimateData:
    """Fetch monthly and daily climate, using PostgreSQL for daily by default."""
    validate_region(point)

    async def fetch(active_client: httpx.AsyncClient) -> ClimateData:
        async def fetch_daily() -> DailyTemperature:
            try:
                return await asyncio.wait_for(
                    get_daily_temperature(
                        point, client=active_client, temperature_store=temperature_store
                    ),
                    timeout=_DAILY_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                return _unavailable_daily(source_cell_for_point(point), exc)

        monthly, daily = await asyncio.gather(
            get_monthly_climate(point, client=active_client),
            fetch_daily(),
        )
        reasons = []
        if monthly.reason:
            reasons.append(f"Monthly climate: {monthly.reason}")
        if daily.reason:
            reasons.append(f"Daily temperature: {daily.reason}")
        return replace(
            monthly,
            available=monthly.available or daily.available,
            reason="; ".join(reasons) or None,
            daily_temperature=daily,
        )

    if client is not None:
        return await fetch(client)
    async with httpx.AsyncClient(timeout=90.0) as own_client:
        return await fetch(own_client)
