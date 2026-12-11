"""Persistence and selection of versioned regional growth calendars."""

from pathlib import Path

import pytest

from app.crops.assessment import compare_active_crops
from app.crops.growth_windows import GrowthWindow, load_growth_windows
from app.crops.repository import CropProfile, load_profiles
from app.db import Database, database_url_from_env
from app.providers.nasa_power import ClimateData
from app.providers.soilgrids import SoilData


CATALOGUE = Path(__file__).resolve().parents[2] / "data" / "crops" / "growth_calendar.yaml"
PROFILES = CATALOGUE.with_name("ecocrop.yaml")


def profile(form: str | None, *, version: str = "2026-11-29.9") -> CropProfile:
    return CropProfile.model_validate({
        "id": "2114",
        "name_ru": "Пшеница мягкая",
        "scientific_name": "Triticum aestivum",
        "version": version,
        "form": form,
        "criteria": [{
            "metric": "temperature",
            "unit": "°C",
            "context": "growing_cycle",
            "optimal_min": 15.0,
            "optimal_max": 20.0,
            "absolute_min": 10.0,
            "absolute_max": 30.0,
        }],
    })


def window(*, form: str | None, zone: str | None = None,
           version: str = "2026-11-29", start_month: int = 10,
           end_month: int = 5, end_basis: str | None = None) -> GrowthWindow:
    data = {
        "crop_id": "2114",
        "form": form,
        "territory": "rostov_oblast",
        "zone": zone,
        "precision": "month",
        "start_month": start_month,
        "end_month": end_month,
        "version": version,
    }
    if end_basis is not None:
        data["end_basis"] = end_basis
    return GrowthWindow.model_validate(data)


@pytest.mark.asyncio
async def test_repeated_migration_preserves_growth_window_column_slots() -> None:
    database = Database(database_url_from_env(), connection_timeout=10)
    column_slots = """
        SELECT count(*) FROM pg_attribute
        WHERE attrelid = 'crop_growth_windows'::regclass AND attnum > 0
    """
    try:
        await database.migrate()
        pool = await database.pool()
        before = await pool.fetchval(column_slots)
        await database.migrate()
        assert await pool.fetchval(column_slots) == before
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_profile_form_is_persisted_and_remains_immutable_per_version() -> None:
    from app.crops.repository import get_active_profiles, import_profiles

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_profiles WHERE id = '2114'")
                winter = profile("озимая")
                await import_profiles(connection, [winter])
                await import_profiles(connection, [winter])
                assert await connection.fetchval(
                    "SELECT count(*) FROM crop_profiles WHERE id = '2114'"
                ) == 1
                active = await get_active_profiles(connection)
                assert next(item for item in active if item.id == "2114").form == "озимая"
                spring = profile("яровая", version="2026-11-29.10")
                await import_profiles(connection, [spring])
                await import_profiles(connection, [winter])
                active = await get_active_profiles(connection)
                assert next(item for item in active if item.id == "2114").form == "яровая"
                with pytest.raises(ValueError, match="Conflicting crop snapshot"):
                    await import_profiles(connection, [profile("озимая", version=spring.version)])
            finally:
                await transaction.rollback()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_windows_import_idempotently_and_select_exact_form_with_zone_priority() -> None:
    from app.crops.repository import get_active_growth_windows, import_growth_windows

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_growth_windows WHERE crop_id = '2114'")
                oblast_winter = window(form="озимая")
                zone_winter = window(form="озимая", zone="north", start_month=9)
                oblast_spring = window(form="яровая", start_month=3, end_month=7)
                unknown_form = GrowthWindow.model_validate({
                    "crop_id": "2114",
                    "form": None,
                    "territory": "rostov_oblast",
                    "precision": "unknown",
                    "version": "2026-11-29",
                    "reason": "The general form has no defensible sowing and end bounds",
                })
                windows = [oblast_winter, zone_winter, oblast_spring, unknown_form]
                await import_growth_windows(connection, windows)
                await import_growth_windows(connection, windows)
                assert await connection.fetchval(
                    "SELECT count(*) FROM crop_growth_windows WHERE crop_id = '2114'"
                ) == 4
                assert await get_active_growth_windows(connection, [profile("озимая")]) == {
                    "2114": oblast_winter
                }
                assert await get_active_growth_windows(connection, [profile("озимая")], zone="north") == {
                    "2114": zone_winter
                }
                assert await get_active_growth_windows(connection, [profile("озимая")], zone="south") == {
                    "2114": oblast_winter
                }
                assert await get_active_growth_windows(connection, [profile("яровая")]) == {
                    "2114": oblast_spring
                }
                assert await get_active_growth_windows(connection, [profile(None)]) == {
                    "2114": unknown_form
                }
            finally:
                await transaction.rollback()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_calendar_snapshot_conflict_rolls_back_and_newer_version_wins() -> None:
    from app.crops.repository import get_active_growth_windows, import_growth_windows

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_growth_windows WHERE crop_id = '2114'")
                old = window(form="озимая", version="2026-11-29.9")
                new = window(form="озимая", version="2026-11-29.10", start_month=9)
                await import_growth_windows(connection, [old, new])
                await import_growth_windows(connection, [old])
                assert await get_active_growth_windows(connection, [profile("озимая")]) == {
                    "2114": new
                }
                with pytest.raises(ValueError, match="Conflicting growth-window snapshot"):
                    await import_growth_windows(
                        connection, [window(form="озимая", version="2026-11-29.10", start_month=8)]
                    )
                assert await connection.fetchval(
                    "SELECT count(*) FROM crop_growth_windows WHERE crop_id = '2114'"
                ) == 1
            finally:
                await transaction.rollback()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_old_default_cannot_return_after_a_newer_form_specific_calendar() -> None:
    from app.crops.repository import import_growth_windows, import_profiles

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        async with (await database.pool()).acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_growth_windows WHERE crop_id = '2114'")
                await connection.execute("DELETE FROM crop_profiles WHERE id = '2114'")
                old = window(form=None, version="2026-11-29.2")
                zonal = window(form=None, zone="north", version=old.version)
                current = window(form="озимая", version="2026-11-29.10")
                await import_growth_windows(connection, [old, zonal, current])
                await import_profiles(connection, [profile("озимая")])
                await import_growth_windows(connection, [old, zonal])
                rows = await connection.fetch(
                    "SELECT form, zone, version FROM crop_growth_windows WHERE crop_id='2114'"
                )
                assert {tuple(row) for row in rows} == {
                    ("озимая", None, current.version), (None, "north", zonal.version),
                }
            finally:
                await transaction.rollback()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_harvest_end_basis_survives_calendar_import_and_read() -> None:
    from app.crops.repository import get_active_growth_windows, import_growth_windows

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_growth_windows WHERE crop_id = '2114'")
                sourced = window(form="озимая", end_basis="harvest")
                await import_growth_windows(connection, [sourced])
                selected = await get_active_growth_windows(connection, [profile("озимая")])
                assert selected["2114"].end_basis == "harvest"
            finally:
                await transaction.rollback()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_assessment_retains_calendar_dates_after_import() -> None:
    crop_id = "2114"
    from app.crops.repository import import_growth_windows, import_profiles

    selected_window = next(
        item for item in load_growth_windows(CATALOGUE) if item.crop_id == crop_id
    )
    selected_profile = next(
        item for item in load_profiles(PROFILES) if item.id == crop_id
    )
    climate = ClimateData(
        source="NASA POWER", source_url="https://example.org/climate",
        available=False, period="1991-2020", mean_temperature_c=None,
        annual_precipitation_mm=None, monthly_precipitation_mm={},
        missing_months=(), complete_years=(), period_complete=False,
    )
    soil = SoilData(available=False)
    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_profiles WHERE id = $1", crop_id)
                await connection.execute("DELETE FROM crop_growth_windows WHERE crop_id = $1", crop_id)
                await import_profiles(connection, [selected_profile])
                await import_growth_windows(connection, [selected_window])
                assessments = await compare_active_crops(climate, soil, connection)
                crop = next(item for item in assessments if item.crop_id == crop_id)
                temperature = next(item for item in crop.criteria if item.metric == "temperature")
                assert temperature.growth_window is not None
                assert (temperature.growth_window.start_month, temperature.growth_window.end_month) == (8, 7)
            finally:
                await transaction.rollback()
    finally:
        await database.close()
