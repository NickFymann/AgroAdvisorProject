"""Deterministic, provenance-preserving crop suitability assessment."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Iterable, Literal, Mapping

import asyncpg

from app.providers.nasa_power import (
    BASELINE_END,
    BASELINE_START,
    ClimateData,
    DailyTemperature,
)
from app.providers.soilgrids import SoilData

if TYPE_CHECKING:
    from app.crops.repository import CropCriterion, CropProfile
    from app.crops.growth_windows import GrowthWindow


Status = Literal["optimized", "acceptable", "outside", "insufficient_data"]
BASELINE_PERIOD = f"{BASELINE_START}-{BASELINE_END}"
_SOIL_UNAVAILABLE_REASONS = {
    "nodata": "Данных о почве для этой точки нет",
    "outside_raster": "Данных о почве для этой точки нет",
    "timeout": "Время ожидания данных о почве истекло",
    "provider_unavailable": "Источник данных о почве сейчас недоступен",
    "demo_point_not_in_fixture": "Для этой точки нет сохранённых демонстрационных данных о почве",
    "manifest_unavailable": "Почвенные данные сейчас недоступны",
    "raster_unavailable": "Почвенные данные сейчас недоступны",
    "raster_crs_missing": "Почвенные данные сейчас недоступны",
}
_METRIC_NAMES = {
    "temperature": "температура",
    "annual_precipitation": "годовые осадки",
    "soil_ph": "кислотность почвы",
}


@dataclass(frozen=True)
class CriterionAssessment:
    metric: str
    status: Status
    criterion_unit: str
    observed_value: float | None
    observed_unit: str | None
    observed_context: str | None
    observed_period: str | None
    observed_depth_cm: tuple[int, int] | None
    observed_source: str | None
    observed_source_url: str | None
    observed_data_version: str | None
    context: str
    optimal_min: float
    optimal_max: float
    absolute_min: float
    absolute_max: float
    reason: str
    growth_window: GrowthWindow | None = None
    baseline_period: str | None = None
    complete_seasons: int | None = None
    expected_seasons: int | None = None
    daily_time_standard: str | None = None


@dataclass(frozen=True)
class CropAssessment:
    crop_id: str
    name_ru: str
    scientific_name: str
    status: Status
    criteria: tuple[CriterionAssessment, ...]
    reason: str


def _classify(value: float, criterion: CropCriterion) -> Status:
    if criterion.optimal_min <= value <= criterion.optimal_max:
        return "optimized"
    if criterion.absolute_min <= value <= criterion.absolute_max:
        return "acceptable"
    return "outside"


def _precipitation_period_complete(climate: ClimateData) -> bool:
    """Check the rainfall series itself; a temperature gap is independent."""
    monthly = climate.monthly_precipitation_mm
    if not monthly:
        return climate.period_complete
    try:
        start, end = (int(year) for year in climate.period.split("-"))
    except ValueError:
        return False
    if start > end:
        return False
    return all(
        (value := monthly.get(f"{year}{month:02d}")) is not None
        and math.isfinite(value)
        for year in range(start, end + 1)
        for month in range(1, 13)
    )


def _temperature_period_complete(climate: ClimateData) -> bool:
    """Use T2M coverage when available; retain legacy manual climate fixtures."""
    temperature_complete = climate.temperature_period_complete
    return climate.period_complete if temperature_complete is None else temperature_complete


def _season_temperature(
    daily: DailyTemperature, window: GrowthWindow
) -> tuple[float | None, int]:
    """Average all days from complete harvest-year seasons only."""
    total = 0.0
    total_days = 0
    complete_seasons = 0
    for harvest_year in range(BASELINE_START, BASELINE_END + 1):
        bounds = window.bounds_for_harvest_year(harvest_year)
        if bounds is None:
            continue
        start, end = bounds
        if start < daily.start_date or end > daily.end_date:
            continue
        season_total = 0.0
        season_days = 0
        day = start
        while day <= end:
            value = daily.values.get(day)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                break
            season_total += value
            season_days += 1
            day += timedelta(days=1)
        if day <= end:
            continue
        complete_seasons += 1
        total += season_total
        total_days += season_days
    return (total / total_days if total_days else None, complete_seasons)


def _criterion_result(
    criterion: CropCriterion,
    climate: ClimateData,
    soil: SoilData,
    crop_id: str,
    crop_form: str | None,
    growth_window: GrowthWindow | None,
) -> CriterionAssessment:
    value: float | None = None
    unit: str | None = None
    observed_context: str | None = None
    period: str | None = None
    depth: tuple[int, int] | None = None
    observed_source: str | None = None
    observed_source_url: str | None = None
    observed_version: str | None = None
    unavailable: str | None = None
    baseline_period: str | None = None
    complete_seasons: int | None = None
    expected_seasons: int | None = None
    daily_time_standard: str | None = None

    if criterion.metric == "soil_ph":
        observed_source = soil.source
        if soil.ph is None or not soil.available:
            unavailable = _SOIL_UNAVAILABLE_REASONS.get(
                soil.reason, "Почвенные данные сейчас недоступны"
            )
        else:
            value = soil.ph.value
            unit = soil.ph.unit
            observed_context = "soil"
            depth = soil.ph.depth_cm
            observed_source_url = soil.ph.source_url
            observed_version = soil.ph.layer_version
            if criterion.context != "soil_unspecified":
                unavailable = "Глубина почвенного показателя несовместима с критерием"
    elif criterion.metric == "annual_precipitation":
        value = climate.annual_precipitation_mm
        unit = climate.precipitation_unit
        observed_context = "annual"
        period = climate.period
        observed_source = climate.source
        observed_source_url = climate.source_url
        observed_version = climate.data_version
        if criterion.context != "annual":
            unavailable = "Период осадков несовместим с критерием"
        elif climate.period != BASELINE_PERIOD:
            unavailable = f"Период осадков не совпадает с базовым периодом {BASELINE_PERIOD}"
        elif not _precipitation_period_complete(climate):
            unavailable = "Ряд осадков за заявленный период неполон"
        elif not climate.available or value is None:
            unavailable = "Годовые осадки недоступны"
    elif criterion.metric == "temperature":
        if criterion.context == "growing_cycle":
            observed_context = "growing_cycle"
            baseline_period = BASELINE_PERIOD
            period = baseline_period
            expected_seasons = BASELINE_END - BASELINE_START + 1
            complete_seasons = 0
            daily = climate.daily_temperature
            if daily is not None:
                unit = daily.temperature_unit
                observed_source = daily.source
                observed_source_url = daily.source_url
                observed_version = daily.data_version
                daily_time_standard = daily.time_standard
            if growth_window is None:
                unavailable = "Период роста культуры не задан"
            elif growth_window.crop_id != crop_id:
                unavailable = "Окно роста относится к другой культуре"
            elif growth_window.form != crop_form:
                unavailable = "Окно роста относится к другой форме культуры"
            elif growth_window.precision == "unknown":
                unavailable = growth_window.reason or "Период роста культуры неизвестен"
            elif daily is None or not daily.available:
                unavailable = "Суточная температура недоступна"
            elif daily.time_standard != "LST":
                unavailable = "Стандарт времени суточной температуры несовместим"
            elif daily.temperature_unit != criterion.unit:
                unavailable = "Единицы суточной температуры несовместимы с критерием"
            else:
                value, complete_seasons = _season_temperature(daily, growth_window)
                if value is None:
                    unavailable = "Нет полных сезонов с суточной температурой"
        else:
            value = climate.mean_temperature_c
            unit = climate.temperature_unit
            observed_context = "annual"
            period = climate.period
            observed_source = climate.source
            observed_source_url = climate.source_url
            observed_version = climate.data_version
            if climate.period != BASELINE_PERIOD:
                unavailable = f"Период температуры не совпадает с базовым периодом {BASELINE_PERIOD}"
            elif not _temperature_period_complete(climate):
                unavailable = "Ряд температуры за заявленный период неполон"
            elif not climate.available or value is None:
                unavailable = "Среднегодовая температура недоступна"
    else:
        unavailable = f"Показатель {criterion.metric} не поддерживается"

    if unavailable is None and value is not None and not math.isfinite(value):
        unavailable = "Измеренное значение не является конечным числом"
    if unavailable is None and unit != criterion.unit:
        unavailable = f"Единицы не совпадают: {unit} и {criterion.unit}"
    if unavailable is None and value is None:
        unavailable = "Измеренное значение отсутствует"

    if unavailable is not None:
        status: Status = "insufficient_data"
        reason = unavailable
    else:
        assert value is not None
        status = _classify(value, criterion)
        if status == "optimized":
            reason = "Значение находится в оптимальном диапазоне"
        elif status == "acceptable":
            reason = "Значение допустимо, но вне оптимального диапазона"
        else:
            reason = "Значение за пределами допустимого диапазона"

    return CriterionAssessment(
        metric=criterion.metric,
        status=status,
        criterion_unit=criterion.unit,
        observed_value=value,
        observed_unit=unit,
        observed_context=observed_context,
        observed_period=period,
        observed_depth_cm=depth,
        observed_source=observed_source,
        observed_source_url=observed_source_url,
        observed_data_version=observed_version,
        context=criterion.context,
        optimal_min=criterion.optimal_min,
        optimal_max=criterion.optimal_max,
        absolute_min=criterion.absolute_min,
        absolute_max=criterion.absolute_max,
        reason=reason,
        growth_window=(
            growth_window
            if criterion.metric == "temperature" and criterion.context == "growing_cycle"
            else None
        ),
        baseline_period=baseline_period,
        complete_seasons=complete_seasons,
        expected_seasons=expected_seasons,
        daily_time_standard=daily_time_standard,
    )


def compare_crops(
    climate: ClimateData,
    soil: SoilData,
    profiles: Iterable[CropProfile],
    growth_windows: Mapping[str, GrowthWindow] | None = None,
) -> list[CropAssessment]:
    """Compare every active profile in input order, retaining incomplete factors."""
    results: list[CropAssessment] = []
    for profile in profiles:
        if not profile.active:
            continue
        window = growth_windows.get(profile.id) if growth_windows is not None else None
        criteria = tuple(
            _criterion_result(rule, climate, soil, profile.id, profile.form, window)
            for rule in profile.criteria
        )
        if not criteria or any(item.status == "insufficient_data" for item in criteria):
            status: Status = "insufficient_data"
            missing = [
                _METRIC_NAMES.get(item.metric, "неизвестный показатель")
                for item in criteria if item.status == "insufficient_data"
            ]
            reason = "Недостаточно сопоставимых данных: " + (", ".join(missing) or "нет критериев")
        elif any(item.status == "outside" for item in criteria):
            status = "outside"
            reason = "Один или несколько показателей за допустимыми пределами"
        elif any(item.status == "acceptable" for item in criteria):
            status = "acceptable"
            reason = "Все показатели допустимы, часть вне оптимального диапазона"
        else:
            status = "optimized"
            reason = "Все показатели в оптимальных диапазонах"
        results.append(
            CropAssessment(
                crop_id=profile.id,
                name_ru=profile.name_ru,
                scientific_name=profile.scientific_name,
                status=status,
                criteria=criteria,
                reason=reason,
            )
        )
    return results


async def compare_active_crops(
    climate: ClimateData,
    soil: SoilData,
    connection_or_pool: asyncpg.Connection | asyncpg.Pool,
    growth_windows: Mapping[str, GrowthWindow] | None = None,
    zone: str | None = None,
) -> list[CropAssessment]:
    """Assess the active profiles against their imported regional calendars."""
    from app.crops.repository import get_active_growth_windows, get_active_profiles

    profiles = await get_active_profiles(connection_or_pool)
    selected_windows = await get_active_growth_windows(
        connection_or_pool, profiles, zone=zone
    )
    if growth_windows is not None:
        selected_windows.update(growth_windows)
    return compare_crops(climate, soil, profiles, selected_windows)
