"""Suitability rules against the provider and crop-profile contracts."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import pytest

from app.crops.assessment import compare_active_crops, compare_crops
from app.crops.growth_windows import load_growth_windows
from app.crops.repository import (
    CropCriterion, CropProfile, import_growth_windows, import_profiles, load_profiles,
)
from app.db import Database, database_url_from_env
from app.providers.nasa_power import ClimateData, DailyTemperature, parse_climate
from app.providers.soilgrids import SoilData, SoilMetric


CLIMATE_URL = "https://power.larc.nasa.gov/api/temporal/monthly/point"
SOIL_URL = "https://files.isric.org/soilgrids/latest/data/phh2o/phh2o_0-5cm_mean.vrt"


def criterion(
    metric: str,
    context: str,
    unit: str,
    *,
    absolute: tuple[float, float],
    optimal: tuple[float, float],
) -> CropCriterion:
    return CropCriterion(
        metric=metric,
        unit=unit,
        context=context,
        absolute_min=absolute[0],
        absolute_max=absolute[1],
        optimal_min=optimal[0],
        optimal_max=optimal[1],
    )


def profile(
    *criteria: CropCriterion, id: str = "wheat", active: bool = True,
    form: str | None = None,
) -> CropProfile:
    return CropProfile(
        id=id,
        name_ru="Пшеница мягкая",
        scientific_name="Triticum aestivum",
        version="FAO ECOCROP accessed 2026-11-29",
        form=form,
        active=active,
        criteria=criteria,
    )


def climate(
    *,
    rainfall: float | None = None,
    temperature: float | None = None,
    period: str = "1991-2020",
    period_complete: bool = True,
    daily: DailyTemperature | None = None,
) -> ClimateData:
    return ClimateData(
        source="NASA POWER",
        source_url=CLIMATE_URL,
        available=rainfall is not None or temperature is not None,
        period=period,
        mean_temperature_c=temperature,
        annual_precipitation_mm=rainfall,
        monthly_precipitation_mm={},
        missing_months=() if period_complete else ("202003",),
        complete_years=tuple(range(1991, 2021)) if period_complete else (2020,),
        period_complete=period_complete,
        data_version="2.8.1",
        daily_temperature=daily,
    )


def soil(ph: float | None, *, unit: str = "pH") -> SoilData:
    metric = None
    if ph is not None:
        metric = SoilMetric(
            value=ph,
            unit=unit,
            depth_cm=(0, 5),
            layer_version="SoilGrids250m 2.0",
            resolution_m=250,
            source_url=SOIL_URL,
            raster_crs="EPSG:4326",
        )
    return SoilData(available=metric is not None, ph=metric, reason=None if metric else "nodata")


def daily_temperatures(
    values: dict[date, float | None], *, unit: str = "°C", time_standard: str = "LST"
) -> DailyTemperature:
    return DailyTemperature(
        source="NASA POWER",
        source_cell="MERRA2:47.000:39.375",
        source_url="https://power.larc.nasa.gov/api/temporal/daily/point?parameters=T2M",
        available=any(value is not None for value in values.values()),
        start_date=date(1990, 1, 1),
        end_date=date(2020, 12, 31),
        values=values,
        missing_dates=(),
        coverage_complete=False,
        period_complete=False,
        time_standard=time_standard,
        temperature_unit=unit,
        data_version="daily-v1",
        retrieved_at=datetime(2026, 11, 29, tzinfo=timezone.utc),
        reason=None,
    )


def growth_window(
    *,
    crop_id: str = "wheat",
    form: str | None = None,
    precision: str = "day",
    start_month: int | None = 12,
    start_day: int | None = 31,
    end_month: int | None = 1,
    end_day: int | None = 1,
):
    from app.crops.growth_windows import GrowthWindow

    return GrowthWindow(
        crop_id=crop_id,
        form=form,
        precision=precision,
        start_month=start_month,
        start_day=start_day,
        end_month=end_month,
        end_day=end_day,
        version="test-window-v1",
        reason="no verified growth window" if precision == "unknown" else None,
    )


def test_winter_growth_window_uses_previous_calendar_year_for_temperature() -> None:
    crop = profile(criterion("temperature", "growing_cycle", "°C", absolute=(5, 27), optimal=(15, 23)))
    daily = daily_temperatures({date(1990, 12, 31): 10.0, date(1991, 1, 1): 30.0})
    window = growth_window()

    result = compare_crops(climate(temperature=-5.0, daily=daily), soil(6.5), [crop], {"wheat": window})[0]

    factor = result.criteria[0]
    assert result.status == "optimized"
    assert factor.status == "optimized"
    assert factor.observed_value == 20.0
    assert factor.observed_context == "growing_cycle"
    assert factor.observed_period == "1991-2020"
    assert factor.complete_seasons == 1
    assert factor.expected_seasons == 30
    assert factor.growth_window == window
    assert factor.observed_source_url == daily.source_url
    assert factor.observed_data_version == "daily-v1"
    assert factor.daily_time_standard == "LST"


def test_missing_day_excludes_whole_temperature_season() -> None:
    crop = profile(criterion("temperature", "growing_cycle", "°C", absolute=(0, 40), optimal=(9, 11)))
    values = {
        date(1991, 6, 1): 10.0,
        date(1991, 6, 2): 10.0,
        date(1992, 6, 1): 30.0,
        date(1992, 6, 2): None,
    }
    window = growth_window(form=None, start_month=6, start_day=1, end_month=6, end_day=2)

    result = compare_crops(climate(daily=daily_temperatures(values)), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "optimized"
    assert result.criteria[0].observed_value == 10.0
    assert result.criteria[0].complete_seasons == 1
    assert result.criteria[0].expected_seasons == 30


def test_missing_whole_month_excludes_temperature_season() -> None:
    crop = profile(criterion("temperature", "growing_cycle", "°C", absolute=(0, 40), optimal=(9, 11)))
    values = {
        date(1991, 2, 1) + timedelta(days=offset): 10.0
        for offset in range(59)
    }
    values.update({date(1992, 3, 1) + timedelta(days=offset): 30.0 for offset in range(31)})
    window = growth_window(form=None, precision="month", start_month=2, start_day=None, end_month=3, end_day=None)

    result = compare_crops(climate(daily=daily_temperatures(values)), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "optimized"
    assert result.criteria[0].observed_value == 10.0
    assert result.criteria[0].complete_seasons == 1


def test_month_precision_includes_leap_day_and_weights_all_days() -> None:
    crop = profile(criterion("temperature", "growing_cycle", "°C", absolute=(0, 40), optimal=(15, 16)))
    values = {
        date(1991, 2, 1) + timedelta(days=offset): 10.0
        for offset in range(28)
    }
    values.update({date(1992, 2, 1) + timedelta(days=offset): 20.0 for offset in range(29)})
    window = growth_window(form=None, precision="month", start_month=2, start_day=None, end_month=2, end_day=None)

    result = compare_crops(climate(daily=daily_temperatures(values)), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "optimized"
    assert result.criteria[0].observed_value == pytest.approx(860 / 57)
    assert result.criteria[0].complete_seasons == 2


def test_exact_window_boundaries_include_start_and_end_only() -> None:
    crop = profile(criterion("temperature", "growing_cycle", "°C", absolute=(0, 40), optimal=(10, 10)))
    values = {
        date(1991, 4, 14): 100.0,
        date(1991, 4, 15): 5.0,
        date(1991, 4, 16): 15.0,
        date(1991, 4, 17): 100.0,
    }
    window = growth_window(form=None, start_month=4, start_day=15, end_month=4, end_day=16)

    result = compare_crops(climate(daily=daily_temperatures(values)), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "optimized"
    assert result.criteria[0].observed_value == 10.0
    assert result.criteria[0].complete_seasons == 1


def test_unknown_window_keeps_known_rainfall_and_ph_factors() -> None:
    crop = profile(
        criterion("temperature", "growing_cycle", "°C", absolute=(5, 27), optimal=(15, 23)),
        criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)),
        criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8), optimal=(6, 7)),
    )
    window = growth_window(precision="unknown", start_month=None, start_day=None, end_month=None, end_day=None)

    result = compare_crops(climate(rainfall=535.0), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "insufficient_data"
    assert [factor.status for factor in result.criteria] == ["insufficient_data", "acceptable", "optimized"]
    assert result.criteria[0].growth_window == window
    assert result.criteria[0].complete_seasons == 0
    assert result.criteria[0].expected_seasons == 30
    assert result.criteria[1].observed_value == 535.0
    assert result.criteria[2].observed_value == 6.5


def test_no_complete_temperature_seasons_keeps_incomplete_status() -> None:
    crop = profile(criterion("temperature", "growing_cycle", "°C", absolute=(5, 27), optimal=(15, 23)))
    values = {date(1991, 6, 1): 20.0, date(1991, 6, 2): None}
    window = growth_window(form=None, start_month=6, start_day=1, end_month=6, end_day=2)

    result = compare_crops(climate(daily=daily_temperatures(values)), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "insufficient_data"
    assert result.criteria[0].observed_value is None
    assert result.criteria[0].complete_seasons == 0
    assert result.criteria[0].reason


@pytest.mark.parametrize(
    ("crop_id", "unit", "time_standard"),
    [("barley", "°C", "LST"), ("wheat", "F", "LST"), ("wheat", "°C", "UTC")],
)
def test_incompatible_growth_window_or_daily_metadata_is_not_compared(
    crop_id: str, unit: str, time_standard: str
) -> None:
    crop = profile(criterion("temperature", "growing_cycle", "°C", absolute=(5, 27), optimal=(15, 23)))
    window = growth_window(crop_id=crop_id, form=None, start_month=6, start_day=1, end_month=6, end_day=2)
    daily = daily_temperatures(
        {date(1991, 6, 1): 20.0, date(1991, 6, 2): 20.0},
        unit=unit,
        time_standard=time_standard,
    )

    result = compare_crops(climate(daily=daily), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "insufficient_data"
    assert result.criteria[0].status == "insufficient_data"
    assert result.criteria[0].reason


def test_window_for_other_crop_form_is_not_used_for_temperature() -> None:
    crop = profile(
        criterion("temperature", "growing_cycle", "°C", absolute=(5, 27), optimal=(15, 23)),
        form="озимая",
    )
    window = growth_window(
        form="яровая", start_month=6, start_day=1, end_month=6, end_day=2,
    )
    daily = daily_temperatures({date(1991, 6, 1): 20.0, date(1991, 6, 2): 20.0})

    result = compare_crops(climate(daily=daily), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "insufficient_data"
    assert result.criteria[0].status == "insufficient_data"
    assert result.criteria[0].observed_value is None
    assert "форм" in (result.criteria[0].reason or "")


@pytest.mark.parametrize(
    ("ph", "expected"),
    [(6.0, "optimized"), (5.5, "acceptable"), (8.1, "outside")],
)
def test_assessment_range_boundaries_and_incompatible_data(ph: float, expected: str) -> None:
    crop = profile(criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8.0), optimal=(6.0, 7.0)))

    result = compare_crops(climate(), soil(ph), [crop])[0]

    assert result.status == expected
    factor = result.criteria[0]
    assert factor.status == expected
    assert factor.observed_value == ph
    assert factor.observed_unit == "pH"
    assert factor.observed_depth_cm == (0, 5)
    assert (factor.absolute_min, factor.absolute_max) == (5.5, 8.0)
    assert (factor.optimal_min, factor.optimal_max) == (6.0, 7.0)
    assert factor.observed_source_url == SOIL_URL


def test_missing_ph_marks_incomplete_without_fabricating_observation() -> None:
    crop = profile(criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8.0), optimal=(6.0, 7.0)))

    result = compare_crops(climate(), soil(None), [crop])[0]

    assert result.status == "insufficient_data"
    assert result.criteria[0].status == "insufficient_data"
    assert result.criteria[0].observed_value is None
    assert result.criteria[0].criterion_unit == "pH"
    assert result.criteria[0].reason
    assert result.reason


def test_city_nodata_has_readable_ph_reason_and_keeps_numeric_climate() -> None:
    crop = profile(
        criterion("temperature", "annual", "°C", absolute=(5, 27), optimal=(15, 23)),
        criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)),
        criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8), optimal=(6, 7)),
    )
    city_soil = soil(None)
    card = compare_crops(climate(rainfall=535, temperature=20), city_soil, [crop])[0]
    factors = {item.metric: item for item in card.criteria}

    assert city_soil.reason == "nodata"  # machine-readable source diagnosis
    assert factors["temperature"].observed_value == 20
    assert factors["annual_precipitation"].observed_value == 535
    assert factors["soil_ph"].status == "insufficient_data"
    assert factors["soil_ph"].observed_value is None
    assert "данных о почве" in factors["soil_ph"].reason.lower()
    assert "nodata" not in factors["soil_ph"].reason.lower()
    assert card.reason == "Недостаточно сопоставимых данных: кислотность почвы"
    assert "soil_ph" not in card.reason


def test_card_reason_names_all_missing_factors_without_exposing_metric_codes() -> None:
    crop = profile(
        criterion("temperature", "annual", "°C", absolute=(5, 27), optimal=(15, 23)),
        criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)),
        criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8), optimal=(6, 7)),
    )

    card = compare_crops(climate(), soil(None), [crop])[0]

    assert [factor.metric for factor in card.criteria] == [
        "temperature", "annual_precipitation", "soil_ph",
    ]
    assert card.reason == (
        "Недостаточно сопоставимых данных: температура, годовые осадки, кислотность почвы"
    )


def test_unknown_soil_failure_does_not_expose_technical_reason() -> None:
    crop = profile(criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8), optimal=(6, 7)))
    source = SoilData(available=False, reason="provider_error:PrivateBackendFailure")

    factor = compare_crops(climate(), source, [crop])[0].criteria[0]

    assert factor.status == "insufficient_data"
    assert "почв" in factor.reason.lower()
    assert "provider_error" not in factor.reason
    assert "PrivateBackendFailure" not in factor.reason


def test_temperature_rejects_annual_mean_for_growing_cycle_threshold() -> None:
    crop = profile(criterion("temperature", "growing_cycle", "°C", absolute=(5, 27), optimal=(15, 23)))
    window = growth_window(form=None, start_month=6, start_day=1, end_month=6, end_day=2)

    result = compare_crops(climate(temperature=20.0), soil(6.5), [crop], {"wheat": window})[0]

    assert result.status == "insufficient_data"
    factor = result.criteria[0]
    assert factor.status == "insufficient_data"
    assert factor.observed_value is None
    assert factor.observed_context == "growing_cycle"
    assert factor.observed_period == "1991-2020"
    assert factor.growth_window == window
    assert factor.reason
    assert factor.observed_source_url is None


def test_temperature_uses_annual_mean_for_annual_threshold() -> None:
    crop = profile(criterion("temperature", "annual", "°C", absolute=(5, 27), optimal=(15, 23)))

    result = compare_crops(climate(temperature=20.0), soil(6.5), [crop])[0]

    assert result.status == "optimized"
    assert result.criteria[0].status == "optimized"
    assert result.criteria[0].observed_value == 20.0
    assert result.criteria[0].observed_period == "1991-2020"


@pytest.mark.parametrize(
    ("missing_metric", "expected_status"),
    [("PRECTOTCORR", "optimized"), ("T2M", "insufficient_data")],
)
def test_annual_temperature_completeness_depends_on_t2m_only(
    missing_metric: str, expected_status: str
) -> None:
    months = [f"{year}{month:02d}" for year in range(1991, 2021) for month in range(1, 13)]
    payload = {
        "parameters": {"T2M": {"units": "C"}, "PRECTOTCORR": {"units": "mm/day"}},
        "properties": {"parameter": {
            "T2M": {month: 20.0 for month in months},
            "PRECTOTCORR": {month: 1.0 for month in months},
        }},
        "header": {"fill_value": -999, "api": {"version": "2.8.1"}},
    }
    payload["properties"]["parameter"][missing_metric]["202001"] = -999
    observed = parse_climate(payload)
    crop = profile(criterion("temperature", "annual", "°C", absolute=(5, 27), optimal=(15, 23)))

    result = compare_crops(observed, soil(6.5), [crop])[0]

    assert observed.mean_temperature_c == 20.0
    assert observed.period_complete is False
    assert result.status == expected_status
    assert result.criteria[0].status == expected_status
    assert result.criteria[0].observed_value == 20.0


def test_soil_unit_mismatch_is_not_compared_as_ph() -> None:
    crop = profile(criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8.0), optimal=(6.0, 7.0)))

    result = compare_crops(climate(), soil(6.5, unit="other"), [crop])[0]

    assert result.status == "insufficient_data"
    assert result.criteria[0].status == "insufficient_data"
    assert result.criteria[0].observed_value == 6.5
    assert result.criteria[0].observed_unit == "other"
    assert result.criteria[0].reason


def test_annual_rainfall_uses_annual_total_and_provenance() -> None:
    crop = profile(criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)))

    result = compare_crops(climate(rainfall=535.0, temperature=20.0), soil(6.5), [crop])[0]

    assert result.status == "acceptable"
    factor = result.criteria[0]
    assert factor.status == "acceptable"
    assert factor.observed_value == 535.0
    assert factor.observed_unit == "mm"
    assert factor.observed_context == "annual"
    assert factor.observed_period == "1991-2020"
    assert factor.observed_source_url == CLIMATE_URL


@pytest.mark.parametrize(
    ("metric", "context", "unit"),
    [("annual_precipitation", "annual", "mm"), ("temperature", "annual", "°C")],
)
def test_annual_criterion_rejects_climate_from_other_baseline(
    metric: str, context: str, unit: str
) -> None:
    crop = profile(criterion(metric, context, unit, absolute=(0, 1000), optimal=(10, 100)))
    other_baseline = climate(rainfall=50.0, temperature=20.0, period="1981-2010")

    result = compare_crops(other_baseline, soil(6.5), [crop])[0]

    assert result.status == "insufficient_data"
    assert result.criteria[0].status == "insufficient_data"
    assert result.criteria[0].observed_period == "1981-2010"
    assert result.criteria[0].observed_value is not None


def test_incomplete_climate_period_does_not_use_numeric_rainfall() -> None:
    crop = profile(criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)))

    result = compare_crops(climate(rainfall=800.0, period_complete=False), soil(6.5), [crop])[0]

    assert result.status == "insufficient_data"
    assert result.criteria[0].status == "insufficient_data"
    assert result.criteria[0].observed_value == 800.0
    assert result.criteria[0].reason


def test_temperature_gap_does_not_invalidate_complete_annual_rainfall() -> None:
    payload = json.loads((Path(__file__).parent / "fixtures" / "nasa_monthly_complete.json").read_text(encoding="utf-8"))
    payload["properties"]["parameter"]["T2M"]["202001"] = payload["header"]["fill_value"]
    parsed = parse_climate(payload, 2020, 2020)
    baseline = replace(
        parsed,
        period="1991-2020",
        monthly_precipitation_mm={
            f"{year}{month:02d}": 30.5
            for year in range(1991, 2021)
            for month in range(1, 13)
        },
    )
    crop = profile(criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)))

    result = compare_crops(baseline, soil(6.5), [crop])[0]

    assert parsed.period_complete is False
    assert parsed.annual_precipitation_mm == 366.0
    assert result.status == "acceptable"
    assert result.criteria[0].status == "acceptable"
    assert result.criteria[0].observed_value == 366.0


def test_precipitation_only_monthly_response_keeps_all_ten_rainfall_factors() -> None:
    months = [f"{year}{month:02d}" for year in range(1991, 2021) for month in range(1, 13)]
    payload = {
        "parameters": {"PRECTOTCORR": {"units": "mm/day"}},
        "properties": {"parameter": {
            "PRECTOTCORR": {month: 1.0 for month in months},
        }},
        "header": {"fill_value": -999, "api": {"version": "2.8.1"}},
    }
    parsed = parse_climate(payload)
    profiles = load_profiles(Path(__file__).resolve().parents[2] / "data" / "crops" / "ecocrop.yaml")

    results = compare_crops(parsed, soil(6.5), profiles)
    rainfall = [
        next(factor for factor in result.criteria if factor.metric == "annual_precipitation")
        for result in results
    ]

    assert len(results) == len(rainfall) == 10
    assert parsed.mean_temperature_c is None
    assert parsed.annual_precipitation_mm == pytest.approx(365 + 8 / 30)
    assert all(factor.status != "insufficient_data" for factor in rainfall)
    assert all(factor.observed_value == parsed.annual_precipitation_mm for factor in rainfall)


def test_missing_precipitation_month_invalidates_annual_rainfall() -> None:
    payload = json.loads((Path(__file__).parent / "fixtures" / "nasa_monthly_complete.json").read_text(encoding="utf-8"))
    payload["properties"]["parameter"]["PRECTOTCORR"]["202001"] = payload["header"]["fill_value"]
    parsed = parse_climate(payload, 2020, 2020)
    crop = profile(criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)))

    result = compare_crops(parsed, soil(6.5), [crop])[0]

    assert parsed.annual_precipitation_mm is None
    assert result.status == "insufficient_data"
    assert result.criteria[0].status == "insufficient_data"


def test_worst_applicable_criterion_determines_complete_assessment() -> None:
    crop = profile(
        criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8.0), optimal=(6.0, 7.0)),
        criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)),
    )

    result = compare_crops(climate(rainfall=250.0), soil(6.5), [crop])[0]

    assert result.status == "outside"
    assert [factor.status for factor in result.criteria] == ["optimized", "outside"]
    assert result.reason


def test_missing_factor_preserves_known_outside_factor() -> None:
    crop = profile(
        criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8.0), optimal=(6.0, 7.0)),
        criterion("annual_precipitation", "annual", "mm", absolute=(300, 1600), optimal=(750, 900)),
    )

    result = compare_crops(climate(rainfall=250.0), soil(None), [crop])[0]

    assert result.status == "insufficient_data"
    assert [factor.status for factor in result.criteria] == ["insufficient_data", "outside"]
    assert result.criteria[1].observed_value == 250.0
    assert result.reason


def test_compares_each_active_profile_in_input_order() -> None:
    ph_rule = criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8.0), optimal=(6.0, 7.0))
    crops = [profile(ph_rule, id="barley"), profile(ph_rule, id="wheat", active=False), profile(ph_rule, id="rye")]

    results = compare_crops(climate(), soil(6.5), crops)

    assert [result.crop_id for result in results] == ["barley", "rye"]
    assert [result.status for result in results] == ["optimized", "optimized"]


@pytest.mark.asyncio
async def test_compare_active_crops_includes_newly_imported_eleventh_profile() -> None:
    database_url = database_url_from_env()
    database = Database(database_url, connection_timeout=10)
    try:
        await database.migrate()
    finally:
        await database.close()

    connection = await asyncpg.connect(database_url)
    transaction = connection.transaction()
    await transaction.start()
    try:
        ph_rule = criterion("soil_ph", "soil_unspecified", "pH", absolute=(5.5, 8.0), optimal=(6.0, 7.0))
        crops = [profile(ph_rule, id=f"assessment_test_{index:02d}") for index in range(11)]
        await import_profiles(connection, crops)

        results = await compare_active_crops(climate(), soil(6.5), connection)

        selected = [result for result in results if result.crop_id.startswith("assessment_test_")]
        assert len(selected) == 11
        assert {result.crop_id for result in selected} == {crop.id for crop in crops}
        assert all(result.status == "optimized" for result in selected)
        assert all(result.criteria[0].observed_depth_cm == (0, 5) for result in selected)
    finally:
        await transaction.rollback()
        await connection.close()


@pytest.mark.asyncio
async def test_active_catalogue_uses_imported_window_and_preserves_unknown() -> None:
    database_url = database_url_from_env()
    database = Database(database_url, connection_timeout=10)
    try:
        await database.migrate()
    finally:
        await database.close()

    connection = await asyncpg.connect(database_url)
    transaction = connection.transaction()
    await transaction.start()
    try:
        await connection.execute("DELETE FROM crop_profiles")
        await connection.execute("DELETE FROM crop_growth_windows")
        profiles = load_profiles(Path(__file__).resolve().parents[2] / "data" / "crops" / "ecocrop.yaml")
        await import_profiles(connection, profiles)
        known = growth_window(crop_id="2114", form="озимая", start_month=6, start_day=1, end_month=6, end_day=2)
        unknown = growth_window(
            crop_id="1232", form="яровая", precision="unknown",
            start_month=None, start_day=None, end_month=None, end_day=None,
        )
        await import_growth_windows(connection, [known, unknown])
        daily = daily_temperatures({date(1991, 6, 1): 20.0, date(1991, 6, 2): 20.0})
        evidence = climate(rainfall=800.0, daily=daily)

        results = await compare_active_crops(evidence, soil(6.5), connection)
        assert len(results) == 10
        wheat = next(item for item in results if item.crop_id == "2114")
        barley = next(item for item in results if item.crop_id == "1232")
        assert wheat.status == "optimized"
        assert wheat.criteria[0].growth_window == known
        assert wheat.criteria[0].observed_value == 20.0
        assert wheat.criteria[0].complete_seasons == 1
        assert barley.status == "insufficient_data"
        assert barley.criteria[0].growth_window == unknown
        assert barley.criteria[0].reason == "no verified growth window"
        assert all(item.status == "insufficient_data" for item in results if item.crop_id != "2114")
    finally:
        await transaction.rollback()
        await connection.close()


@pytest.mark.asyncio
async def test_canonical_catalogue_compares_ten_growth_cycle_temperatures() -> None:
    database_url = database_url_from_env()
    database = Database(database_url, connection_timeout=10)
    try:
        await database.migrate()
    finally:
        await database.close()

    connection = await asyncpg.connect(database_url)
    transaction = connection.transaction()
    await transaction.start()
    try:
        await connection.execute("DELETE FROM crop_profiles")
        await connection.execute("DELETE FROM crop_growth_windows")
        profiles = load_profiles(Path(__file__).resolve().parents[2] / "data" / "crops" / "ecocrop.yaml")
        await import_profiles(connection, profiles)
        await import_growth_windows(connection, load_growth_windows())
        first = date(1990, 1, 1)
        last = date(2020, 12, 31)
        series = {
            first + timedelta(days=offset): 20.0
            for offset in range((last - first).days + 1)
        }

        results = await compare_active_crops(
            climate(rainfall=800.0, daily=daily_temperatures(series)),
            soil(6.5), connection,
        )

        assert len(results) == 10
        for result in results:
            temperature = next(item for item in result.criteria if item.metric == "temperature")
            assert temperature.status != "insufficient_data", result.crop_id
            assert temperature.observed_value == 20.0
            assert temperature.complete_seasons == 30
            assert temperature.expected_seasons == 30
            assert temperature.growth_window is not None
            assert temperature.growth_window.form == next(
                profile.form for profile in profiles if profile.id == result.crop_id
            )
    finally:
        await transaction.rollback()
        await connection.close()
