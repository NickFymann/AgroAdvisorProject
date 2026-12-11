"""Versioned crop snippets and exact cosine retrieval from PostgreSQL."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import asyncpg

from app.crops.embeddings import MODEL_VERSION, embed_passages, embed_query
from app.crops.repository import CropCriterion, CropProfile, _connection, get_active_profiles
from app.db import Database, database_url_from_env


METRIC_LABELS = {
    "temperature": {
        "growing_cycle": "Средняя температура за цикл роста",
        "annual": "Среднегодовая температура",
    },
    "annual_precipitation": {
        "growing_cycle": "Осадки за цикл роста без орошения",
        "annual": "Годовые осадки без орошения",
    },
    "soil_ph": {
        "soil_unspecified": "Реакция почвы (pH; глубина в ECOCROP не указана)",
    },
}


@dataclass(frozen=True)
class CropChunk:
    crop_id: str
    criterion_metric: str
    profile_version: str
    content: str


@dataclass(frozen=True)
class CropSearchHit:
    crop_id: str
    criterion_metric: str
    content: str
    cosine_distance: float


def _range_text(criterion: CropCriterion) -> str:
    return (
        f"оптимум {criterion.optimal_min:g}–{criterion.optimal_max:g} {criterion.unit}; "
        f"допустимый диапазон {criterion.absolute_min:g}–{criterion.absolute_max:g} {criterion.unit}"
    )


def _profile_chunks(profile: CropProfile) -> list[CropChunk]:
    form = f", форма {profile.form}" if profile.form else ""
    return [
        CropChunk(
            crop_id=profile.id,
            criterion_metric=criterion.metric,
            profile_version=profile.version,
            content=(
                f"{profile.name_ru} ({profile.scientific_name}{form}). "
                f"{METRIC_LABELS[criterion.metric][criterion.context]}: {_range_text(criterion)}. "
                "Требования культуры по FAO ECOCROP."
            ),
        )
        for criterion in profile.criteria
    ]


async def index_active_crop_profiles(
    connection_or_pool: asyncpg.Connection | asyncpg.Pool,
) -> int:
    """Embed changed active chunks and discard stale or inactive ones."""
    async with _connection(connection_or_pool) as connection:
        profiles = await get_active_profiles(connection)
        desired = {
            (chunk.crop_id, chunk.criterion_metric): chunk
            for profile in profiles
            for chunk in _profile_chunks(profile)
        }
        existing = {
            (row["crop_id"], row["criterion_metric"]): row
            for row in await connection.fetch(
                "SELECT crop_id, criterion_metric, profile_version, content, embedding_model "
                "FROM crop_search_chunks"
            )
        }
        changed = [
            chunk for key, chunk in desired.items()
            if key not in existing
            or (
                existing[key]["profile_version"],
                existing[key]["content"],
                existing[key]["embedding_model"],
            ) != (
                chunk.profile_version,
                chunk.content,
                MODEL_VERSION,
            )
        ]
        vectors = await asyncio.to_thread(embed_passages, [chunk.content for chunk in changed])
        async with connection.transaction():
            for chunk, vector in zip(changed, vectors, strict=True):
                await connection.execute(
                    """
                    INSERT INTO crop_search_chunks
                        (crop_id, criterion_metric, profile_version, content, embedding_model, embedding)
                    VALUES ($1, $2, $3, $4, $5, $6::vector)
                    ON CONFLICT (crop_id, criterion_metric) DO UPDATE SET
                        profile_version = EXCLUDED.profile_version,
                        content = EXCLUDED.content,
                        embedding_model = EXCLUDED.embedding_model,
                        embedding = EXCLUDED.embedding,
                        indexed_at = now()
                    """,
                    chunk.crop_id,
                    chunk.criterion_metric,
                    chunk.profile_version,
                    chunk.content,
                    MODEL_VERSION,
                    json.dumps(vector, allow_nan=False),
                )
            for crop_id, criterion_metric in existing.keys() - desired.keys():
                await connection.execute(
                    "DELETE FROM crop_search_chunks WHERE crop_id = $1 AND criterion_metric = $2",
                    crop_id,
                    criterion_metric,
                )
        return len(changed)


async def _search(
    connection_or_pool: asyncpg.Connection | asyncpg.Pool,
    vector: list[float],
    limit: int,
) -> list[CropSearchHit]:
    async with _connection(connection_or_pool) as connection:
        rows = await connection.fetch(
            """
            SELECT c.crop_id, c.criterion_metric, c.content,
                   c.embedding <=> $1::vector AS cosine_distance
            FROM crop_search_chunks AS c
            JOIN crop_profiles AS p ON p.id = c.crop_id AND p.version = c.profile_version
            WHERE p.active AND c.embedding_model = $2
            ORDER BY c.embedding <=> $1::vector, c.crop_id, c.criterion_metric
            LIMIT $3
            """,
            json.dumps(vector, allow_nan=False),
            MODEL_VERSION,
            limit,
        )
    return [CropSearchHit(**dict(row)) for row in rows]


async def search_crop_profiles(
    question: str,
    limit: int = 3,
    connection_or_pool: asyncpg.Connection | asyncpg.Pool | None = None,
) -> list[CropSearchHit]:
    """Retrieve sourced snippets; numeric crop comparison still uses the catalogue."""
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise ValueError("question must contain 1–4000 characters")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    vector = await asyncio.to_thread(embed_query, question.strip())
    if connection_or_pool is not None:
        return await _search(connection_or_pool, vector, limit)
    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        return await _search(await database.pool(), vector, limit)
    finally:
        await database.close()
