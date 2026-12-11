"""Three-day weather forecast from the Open-Meteo Forecast API."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Mapping

import httpx

from app.geo import Point, validate_region


SOURCE = "Open-Meteo"
API_URL = "https://api.open-meteo.com/v1/forecast"
TIMEZONE = "Europe/Moscow"


@dataclass(frozen=True)
class ForecastDay:
    date: date
    temperature_max_c: float | None
    temperature_min_c: float | None
    precipitation_mm: float | None


@dataclass(frozen=True)
class ForecastData:
    source: str
    source_url: str
    available: bool
    timezone: str
    retrieved_at: datetime
    days: tuple[ForecastDay, ...]
    temperature_unit: str = "°C"
    precipitation_unit: str = "mm"
    reason: str | None = None
    partial: bool = False


def _optional_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Invalid Open-Meteo numeric value")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite Open-Meteo numeric value")
    return number


def parse_forecast(
    payload: Mapping[str, Any], retrieved_at: datetime, source_url: str = API_URL
) -> ForecastData:
    daily = payload["daily"]
    units = payload["daily_units"]
    if (units["temperature_2m_max"] != "°C"
        or units["temperature_2m_min"] != "°C"
        or units["precipitation_sum"] != "mm"):
        raise ValueError("Unexpected Open-Meteo units")
    day_dates = daily["time"]
    maximums = daily["temperature_2m_max"]
    minimums = daily["temperature_2m_min"]
    precipitation = daily["precipitation_sum"]
    if any(len(values) != 3 for values in (day_dates, maximums, minimums, precipitation)):
        raise ValueError("Open-Meteo did not return three complete dated days")
    days = tuple(
        ForecastDay(
            date=date.fromisoformat(day_dates[index]),
            temperature_max_c=_optional_number(maximums[index]),
            temperature_min_c=_optional_number(minimums[index]),
            precipitation_mm=_optional_number(precipitation[index]),
        )
        for index in range(3)
    )
    if len(set(day.date for day in days)) != 3:
        raise ValueError("Open-Meteo returned duplicate dates")
    if not any(
        value is not None
        for day in days
        for value in (day.temperature_max_c, day.temperature_min_c, day.precipitation_mm)
    ):
        raise ValueError("Open-Meteo returned no forecast values")
    missing_dates = tuple(
        str(day.date)
        for day in days
        if any(
            value is None
            for value in (day.temperature_max_c, day.temperature_min_c, day.precipitation_mm)
        )
    )
    return ForecastData(
        source=SOURCE,
        source_url=source_url,
        available=True,
        timezone=payload["timezone"],
        retrieved_at=retrieved_at,
        days=days,
        partial=bool(missing_dates),
        reason=(
            "Missing forecast values for " + ", ".join(missing_dates)
            if missing_dates else None
        ),
    )


async def get_forecast(
    point: Point, client: httpx.AsyncClient | None = None
) -> ForecastData:
    """Fetch three local-calendar days, with an optional shared HTTP client."""
    validate_region(point)
    params = {
        "latitude": point.lat,
        "longitude": point.lon,
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
        "timezone": TIMEZONE,
        "forecast_days": 3,
        "temperature_unit": "celsius",
        "precipitation_unit": "mm",
    }

    async def fetch(active_client: httpx.AsyncClient) -> ForecastData:
        response = await active_client.get(API_URL, params=params)
        response.raise_for_status()
        return parse_forecast(
            response.json(), datetime.now(timezone.utc), str(response.request.url)
        )

    try:
        if client is not None:
            return await fetch(client)
        async with httpx.AsyncClient(timeout=20.0) as own_client:
            return await fetch(own_client)
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        return ForecastData(
            source=SOURCE,
            source_url=API_URL,
            available=False,
            timezone=TIMEZONE,
            retrieved_at=datetime.now(timezone.utc),
            days=(),
            reason=str(exc),
        )
