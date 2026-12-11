"""Real E5 embeddings and pgvector retrieval over the crop catalogue."""

import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from app.db import Database, database_url_from_env


DATA_FILE = Path(__file__).resolve().parents[2] / "data" / "crops" / "ecocrop.yaml"
CASES_FILE = Path(__file__).parent / "fixtures" / "search_cases.json"


@asynccontextmanager
async def rollback_changes(connection):
    transaction = connection.transaction()
    await transaction.start()
    try:
        yield
    finally:
        await transaction.rollback()


@pytest.mark.asyncio
async def test_paraphrase_retrieves_expected_profile_in_top_three() -> None:
    from app.crops.repository import import_profiles, load_profiles
    from app.crops.search import index_active_crop_profiles, search_crop_profiles

    database = Database(database_url_from_env(), connection_timeout=30)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            async with rollback_changes(connection):
                await connection.execute("DELETE FROM crop_profiles")
                await import_profiles(connection, load_profiles(DATA_FILE))
                indexed = await index_active_crop_profiles(connection)
                assert indexed == 30
                assert await connection.fetchval(
                    "SELECT count(*) FROM crop_search_chunks WHERE vector_dims(embedding) = 384"
                ) == 30

                cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
                for case in cases:
                    hits = await search_crop_profiles(case["question"], connection_or_pool=connection)
                    assert len(hits) == 3
                    assert any(
                        hit.crop_id in case["expected_crop_ids"]
                        and hit.criterion_metric == case["expected_metric"]
                        for hit in hits
                    ), (case["question"], [(hit.crop_id, hit.criterion_metric) for hit in hits])
                    assert all(hit.content for hit in hits)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_reindex_changes_only_updated_profiles_and_hides_stale_chunks() -> None:
    from app.crops.repository import import_profiles, load_profiles
    from app.crops.search import index_active_crop_profiles, search_crop_profiles

    database = Database(database_url_from_env(), connection_timeout=30)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            async with rollback_changes(connection):
                await connection.execute("DELETE FROM crop_profiles")
                profiles = load_profiles(DATA_FILE)
                await import_profiles(connection, profiles)
                assert await index_active_crop_profiles(connection) == 30
                assert await index_active_crop_profiles(connection) == 0

                wheat = next(profile for profile in profiles if profile.id == "2114")
                newer = wheat.model_copy(update={
                    "version": "2026-11-30",
                    "name_ru": "Пшеница нового профиля",
                })
                await import_profiles(connection, [newer])

                stale_hits = await search_crop_profiles(
                    "пшеница", limit=30, connection_or_pool=connection
                )
                assert all(hit.crop_id != wheat.id for hit in stale_hits)

                assert await index_active_crop_profiles(connection) == 3
                rows = await connection.fetch(
                    "SELECT profile_version, content FROM crop_search_chunks WHERE crop_id = $1",
                    wheat.id,
                )
                assert len(rows) == 3
                assert all(row["profile_version"] == newer.version for row in rows)
                assert all("Пшеница нового профиля" in row["content"] for row in rows)
                assert await connection.fetchval("SELECT count(*) FROM crop_search_chunks") == 30

                inactive = newer.model_copy(update={
                    "version": "2026-12-01",
                    "active": False,
                })
                await import_profiles(connection, [inactive])
                assert await index_active_crop_profiles(connection) == 0
                assert await connection.fetchval(
                    "SELECT count(*) FROM crop_search_chunks WHERE crop_id = $1", wheat.id
                ) == 0
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_search_rejects_blank_question_and_invalid_limit() -> None:
    from app.crops.search import search_crop_profiles

    with pytest.raises(ValueError, match="question"):
        await search_crop_profiles("  ")
    with pytest.raises(ValueError, match="limit"):
        await search_crop_profiles("почва", limit=0)
    with pytest.raises(ValueError, match="question"):
        await search_crop_profiles("п" * 4001)
    with pytest.raises(ValueError, match="limit"):
        await search_crop_profiles("почва", limit=101)


def test_snippet_period_follows_criterion_context() -> None:
    from app.crops.repository import CropProfile
    from app.crops.search import _profile_chunks

    profile = CropProfile.model_validate({
        "id": "context-example",
        "name_ru": "Пробная культура",
        "scientific_name": "Species example",
        "version": "1",
        "criteria": [
            {
                "metric": "temperature", "unit": "°C", "context": "annual",
                "optimal_min": 10, "optimal_max": 20,
                "absolute_min": 5, "absolute_max": 25,
            },
            {
                "metric": "annual_precipitation", "unit": "mm", "context": "growing_cycle",
                "optimal_min": 400, "optimal_max": 600,
                "absolute_min": 200, "absolute_max": 800,
            },
        ],
    })

    chunks = {chunk.criterion_metric: chunk.content for chunk in _profile_chunks(profile)}
    assert "Среднегодовая температура" in chunks["temperature"]
    assert "Осадки за цикл роста" in chunks["annual_precipitation"]
