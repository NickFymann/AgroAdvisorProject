"""Crop catalogue validation and PostgreSQL import contracts."""

from pathlib import Path

import pytest
import yaml

from app.db import Database, database_url_from_env


DATA_FILE = Path(__file__).resolve().parents[2] / "data" / "crops" / "ecocrop.yaml"
ECOCROP_CARD_IDS = {2114, 1232, 1191, 238663, 549, 1721, 1150, 1929, 8280, 48742}
METRICS = {"temperature", "annual_precipitation", "soil_ph"}
UNITS = {"temperature": "°C", "annual_precipitation": "mm", "soil_ph": "pH"}


def test_canonical_catalogue_has_ten_profiles_and_preserves_ranges() -> None:
    from app.crops.repository import load_profiles

    profiles = load_profiles(DATA_FILE)

    assert len(profiles) == 10
    assert len({profile.id for profile in profiles}) == 10
    assert all(profile.active for profile in profiles)
    assert {int(profile.id) for profile in profiles} == ECOCROP_CARD_IDS
    for profile in profiles:
        assert profile.name_ru
        assert profile.scientific_name
        assert profile.version == "2026-11-29.1"
        assert profile.form == ("озимая" if profile.id in {"2114", "549", "1929"} else "яровая")
        assert {criterion.metric for criterion in profile.criteria} == METRICS
        for criterion in profile.criteria:
            assert criterion.unit == UNITS[criterion.metric]
            assert criterion.context in {"growing_cycle", "annual", "soil_unspecified"}
            assert {"source_url", "version"}.isdisjoint(criterion.model_dump())
            assert criterion.absolute_min <= criterion.optimal_min
            assert criterion.optimal_min <= criterion.optimal_max
            assert criterion.optimal_max <= criterion.absolute_max


def _profile_data(profile_id: str = "trial-crop", version: str = "2026-11-29") -> dict:
    return {
        "id": profile_id,
        "name_ru": "Пробная культура",
        "scientific_name": "Species testii",
        "version": version,
        "active": True,
        "criteria": [
            {
                "metric": "soil_ph",
                "unit": "pH",
                "context": "soil_unspecified",
                "optimal_min": 6.0,
                "optimal_max": 7.0,
                "absolute_min": 5.5,
                "absolute_max": 8.0,
            }
        ],
    }


@pytest.mark.parametrize(
    "invalid_change",
    ["reversed_bounds", "unknown_metric", "wrong_unit", "wrong_context", "duplicate_metric"],
)
def test_catalogue_rejects_invalid_criteria(tmp_path: Path, invalid_change: str) -> None:
    from app.crops.repository import load_profiles

    profile = _profile_data()
    criterion = profile["criteria"][0]
    if invalid_change == "reversed_bounds":
        criterion["optimal_min"] = 8.1
    elif invalid_change == "unknown_metric":
        criterion["metric"] = "sunlight"
    elif invalid_change == "wrong_unit":
        criterion["unit"] = "mm"
    elif invalid_change == "wrong_context":
        criterion["context"] = "annual"
    else:
        profile["criteria"].append(dict(criterion))
    path = tmp_path / "invalid.yaml"
    path.write_text(yaml.safe_dump({"version": "test", "profiles": [profile]}, allow_unicode=True), encoding="utf-8")

    with pytest.raises(ValueError):
        load_profiles(path)


def test_catalogue_rejects_duplicate_profile_ids(tmp_path: Path) -> None:
    from app.crops.repository import load_profiles

    path = tmp_path / "duplicates.yaml"
    path.write_text(
        yaml.safe_dump({"version": "test", "profiles": [_profile_data(), _profile_data()]}, allow_unicode=True),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate"):
        load_profiles(path)


@pytest.mark.asyncio
async def test_import_is_idempotent_and_eleventh_profile_joins_active_catalogue() -> None:
    from app.crops.assessment import compare_active_crops
    from app.crops.repository import CropProfile, get_active_profiles, import_profiles, load_profiles
    from app.providers.nasa_power import ClimateData
    from app.providers.soilgrids import SoilData, SoilMetric

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_profiles")
                profiles = load_profiles(DATA_FILE)
                await import_profiles(connection, profiles)
                await import_profiles(connection, profiles)
                assert await connection.fetchval("SELECT count(*) FROM crop_profiles") == 10

                extra = CropProfile.model_validate(_profile_data(profile_id="eleventh-crop"))
                await import_profiles(connection, [extra])
                active = await get_active_profiles(connection)
                assert len(active) == 11
                assert {profile.id for profile in active} == {
                    *(profile.id for profile in profiles),
                    "eleventh-crop",
                }
                assert await connection.fetchval("SELECT count(*) FROM crop_profiles") == 11

                climate = ClimateData(
                    source="NASA POWER",
                    source_url="https://power.larc.nasa.gov/",
                    available=False,
                    period="1991-2020",
                    mean_temperature_c=None,
                    annual_precipitation_mm=None,
                    monthly_precipitation_mm={},
                    missing_months=(),
                    complete_years=(),
                    period_complete=False,
                )
                soil = SoilData(
                    available=True,
                    ph=SoilMetric(
                        value=6.5,
                        unit="pH",
                        depth_cm=(0, 5),
                        layer_version="fixture",
                        resolution_m=250,
                        source_url="https://files.isric.org/soilgrids/",
                        raster_crs="EPSG:4326",
                    ),
                )
                assessments = await compare_active_crops(climate, soil, connection)
                assert len(assessments) == 11
                eleventh = next(item for item in assessments if item.crop_id == "eleventh-crop")
                assert eleventh.status == "optimized"
            finally:
                await transaction.rollback()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_new_version_replaces_profile_and_older_import_cannot_restore_it() -> None:
    from app.crops.repository import CropProfile, get_active_profiles, import_profiles

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_profiles")
                first = CropProfile.model_validate(_profile_data())
                newer_data = _profile_data(version="2026-12-01")
                newer_data["name_ru"] = "Обновлённая культура"
                newer = CropProfile.model_validate(newer_data)
                older = CropProfile.model_validate(_profile_data(version="2026-11-01"))
                await import_profiles(connection, [first])
                await import_profiles(connection, [newer])
                await import_profiles(connection, [first])
                await import_profiles(connection, [older])

                active = await get_active_profiles(connection)
                assert [(profile.id, profile.version, profile.name_ru) for profile in active] == [
                    ("trial-crop", "2026-12-01", "Обновлённая культура")
                ]
                assert await connection.fetchval("SELECT count(*) FROM crop_profiles") == 1
            finally:
                await transaction.rollback()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_same_version_reimport_is_immutable_and_conflicting_batch_rolls_back() -> None:
    from app.crops.repository import CropProfile, import_profiles

    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                await connection.execute("DELETE FROM crop_profiles")
                original = CropProfile.model_validate(_profile_data())
                await import_profiles(connection, [original])
                stored = dict(await connection.fetchrow(
                    "SELECT revision, name_ru, scientific_name, active, "
                    "criteria, imported_at FROM crop_profiles WHERE id=$1 AND version=$2",
                    original.id,
                    original.version,
                ))

                await import_profiles(connection, [original])
                assert await connection.fetchval("SELECT count(*) FROM crop_profiles") == 1
                assert dict(await connection.fetchrow(
                    "SELECT revision, name_ru, scientific_name, active, "
                    "criteria, imported_at FROM crop_profiles WHERE id=$1 AND version=$2",
                    original.id,
                    original.version,
                )) == stored

                changed_data = _profile_data()
                changed_data["criteria"][0]["optimal_min"] = 8.0
                changed_data["criteria"][0]["optimal_max"] = 8.0
                changed = CropProfile.model_validate(changed_data)
                with pytest.raises(ValueError, match="snapshot"):
                    await import_profiles(connection, [changed])

                extra = CropProfile.model_validate(_profile_data(profile_id="new-crop"))
                with pytest.raises(ValueError, match="snapshot"):
                    await import_profiles(connection, [extra, changed])
                assert await connection.fetchval("SELECT count(*) FROM crop_profiles") == 1
                assert dict(await connection.fetchrow(
                    "SELECT revision, name_ru, scientific_name, active, "
                    "criteria, imported_at FROM crop_profiles WHERE id=$1 AND version=$2",
                    original.id,
                    original.version,
                )) == stored
            finally:
                await transaction.rollback()
    finally:
        await database.close()
