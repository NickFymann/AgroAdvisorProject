"""Versioned crop profiles and their PostgreSQL catalogue."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Literal, Sequence

import asyncpg
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.crops.catalogue import load_catalogue_rows
from app.crops.growth_windows import GrowthWindow


Metric = Literal["temperature", "annual_precipitation", "soil_ph"]
Context = Literal["growing_cycle", "annual", "soil_unspecified"]
METRIC_UNITS = {"temperature": "°C", "annual_precipitation": "mm", "soil_ph": "pH"}
METRIC_CONTEXTS = {
    "temperature": {"growing_cycle", "annual"},
    "annual_precipitation": {"growing_cycle", "annual"},
    "soil_ph": {"soil_unspecified"},
}
_UPDATE_IF_NEWER = """
    WHERE (split_part(EXCLUDED.version, '.', 1), crop_catalog_revision(EXCLUDED.version))
        > (split_part(stored.version, '.', 1), crop_catalog_revision(stored.version))
"""

# The two catalogue imports can introduce or supersede an unspecified-form
# calendar for the same crop. Serialize these infrequent writes, keeping reads open.
_LOCK_CATALOGUE = "LOCK TABLE crop_growth_windows IN SHARE ROW EXCLUSIVE MODE"


def _nonempty(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("value must not be empty")
    return value


class CropCriterion(BaseModel):
    """One requirement with inclusive optimal and absolute ranges."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: Metric
    unit: str
    context: Context
    optimal_min: float = Field(allow_inf_nan=False)
    optimal_max: float = Field(allow_inf_nan=False)
    absolute_min: float = Field(allow_inf_nan=False)
    absolute_max: float = Field(allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_range_and_unit(self) -> CropCriterion:
        if self.unit != METRIC_UNITS[self.metric]:
            raise ValueError(f"{self.metric} requires unit {METRIC_UNITS[self.metric]}")
        if self.context not in METRIC_CONTEXTS[self.metric]:
            raise ValueError(f"{self.metric} cannot use context {self.context}")
        if not (
            self.absolute_min <= self.optimal_min
            <= self.optimal_max <= self.absolute_max
        ):
            raise ValueError("absolute and optimal bounds are out of order")
        return self


class CropProfile(BaseModel):
    """One species-level ECOCROP profile and its criteria."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name_ru: str
    scientific_name: str
    version: str
    form: str | None = None
    active: bool = True
    criteria: tuple[CropCriterion, ...] = Field(min_length=1)

    @field_validator("id", "name_ru", "scientific_name", "version")
    @classmethod
    def nonempty(cls, value: str) -> str:
        return _nonempty(value)

    @field_validator("form")
    @classmethod
    def valid_form(cls, value: str | None) -> str | None:
        return _nonempty(value) if value is not None else None

    @model_validator(mode="after")
    def unique_metrics(self) -> CropProfile:
        metrics = [criterion.metric for criterion in self.criteria]
        if len(metrics) != len(set(metrics)):
            raise ValueError(f"duplicate criterion metric in crop {self.id}")
        return self


def load_profiles(path: str | Path) -> list[CropProfile]:
    """Read and validate the complete YAML catalogue before it reaches the DB."""

    profiles = [CropProfile.model_validate(item) for item in load_catalogue_rows(path, "profiles")]
    ids = [profile.id for profile in profiles]
    if len(ids) != len(set(ids)):
        raise ValueError("Crop catalogue contains duplicate profile IDs")
    return profiles


@asynccontextmanager
async def _connection(
    connection_or_pool: asyncpg.Connection | asyncpg.Pool,
) -> AsyncIterator[asyncpg.Connection]:
    if isinstance(connection_or_pool, asyncpg.Pool):
        async with connection_or_pool.acquire() as connection:
            yield connection
    elif isinstance(connection_or_pool, asyncpg.Connection):
        yield connection_or_pool
    else:
        raise TypeError("Expected an asyncpg connection or pool")


async def import_profiles(
    connection_or_pool: asyncpg.Connection | asyncpg.Pool,
    profiles: Sequence[CropProfile],
) -> None:
    """Keep the current release per crop; identical or older imports do not replace it."""

    keys = [(profile.id, profile.version) for profile in profiles]
    if len(keys) != len(set(keys)):
        raise ValueError("Import contains duplicate crop ID/version pairs")
    rows = [
        (
            profile.id,
            profile.version,
            profile.form,
            profile.name_ru,
            profile.scientific_name,
            profile.active,
            json.dumps([criterion.model_dump(mode="json") for criterion in profile.criteria]),
        )
        for profile in profiles
    ]
    if not rows:
        return
    async with _connection(connection_or_pool) as connection:
        async with connection.transaction():
            await connection.execute(_LOCK_CATALOGUE)
            await connection.executemany(
                """
                INSERT INTO crop_profiles AS stored
                    (id, version, form, name_ru, scientific_name, active, criteria)
                VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
                ON CONFLICT (id) DO UPDATE SET
                    version = EXCLUDED.version, form = EXCLUDED.form, name_ru = EXCLUDED.name_ru,
                    scientific_name = EXCLUDED.scientific_name, active = EXCLUDED.active,
                    criteria = EXCLUDED.criteria, imported_at = now()
                """ + _UPDATE_IF_NEWER,
                rows,
            )
            for row in rows:
                stored = await connection.fetchrow(
                    """
                    SELECT form, name_ru, scientific_name, active, criteria
                    FROM crop_profiles
                    WHERE id = $1 AND version = $2
                    FOR UPDATE
                    """,
                    row[0],
                    row[1],
                )
                if stored is not None and (
                    stored["form"],
                    stored["name_ru"],
                    stored["scientific_name"],
                    stored["active"],
                    json.loads(stored["criteria"]),
                ) != (
                    row[2],
                    row[3],
                    row[4],
                    row[5],
                    json.loads(row[6]),
                ):
                    raise ValueError(
                        f"Conflicting crop snapshot for id={row[0]} version={row[1]}"
                    )
            await connection.execute("SELECT crop_catalog_prune_old_defaults()")


async def get_active_profiles(
    connection_or_pool: asyncpg.Connection | asyncpg.Pool,
) -> list[CropProfile]:
    """Return each crop's highest dated snapshot version."""

    async with _connection(connection_or_pool) as connection:
        records = await connection.fetch(
            """
            SELECT id, version, form, name_ru, scientific_name, active, criteria
            FROM crop_profiles
            WHERE active
            ORDER BY id
            """
        )
    return [
        CropProfile.model_validate({
            "id": record["id"],
            "version": record["version"],
            "form": record["form"],
            "name_ru": record["name_ru"],
            "scientific_name": record["scientific_name"],
            "active": record["active"],
            "criteria": json.loads(record["criteria"]),
        })
        for record in records
    ]


async def import_growth_windows(
    connection_or_pool: asyncpg.Connection | asyncpg.Pool,
    windows: Sequence[GrowthWindow],
) -> None:
    """Keep the latest calendar release for each crop, form, territory and zone."""
    keys = [
        (item.crop_id, item.form, item.territory, item.zone, item.version)
        for item in windows
    ]
    if len(keys) != len(set(keys)):
        raise ValueError("Import contains duplicate growth-window snapshots")
    rows = [
        (
            item.crop_id,
            item.form,
            item.territory,
            item.zone,
            item.version,
            item.precision,
            item.end_basis,
            item.start_month,
            item.start_day,
            item.end_month,
            item.end_day,
            item.reason,
        )
        for item in windows
    ]
    if not rows:
        return
    async with _connection(connection_or_pool) as connection:
        async with connection.transaction():
            await connection.execute(_LOCK_CATALOGUE)
            await connection.executemany(
                """
                INSERT INTO crop_growth_windows AS stored
                    (crop_id, form, territory, zone, version, precision, end_basis,
                     start_month, start_day, end_month, end_day,
                     reason)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                ON CONFLICT (crop_id, form, territory, zone) DO UPDATE SET
                    version = EXCLUDED.version, precision = EXCLUDED.precision, end_basis = EXCLUDED.end_basis,
                    start_month = EXCLUDED.start_month, start_day = EXCLUDED.start_day,
                    end_month = EXCLUDED.end_month, end_day = EXCLUDED.end_day,
                    reason = EXCLUDED.reason, imported_at = now()
                """ + _UPDATE_IF_NEWER,
                rows,
            )
            for row in rows:
                stored = await connection.fetchrow(
                    """
                    SELECT precision, end_basis, start_month, start_day, end_month, end_day,
                           reason
                    FROM crop_growth_windows
                    WHERE crop_id = $1 AND form IS NOT DISTINCT FROM $2
                      AND territory = $3 AND zone IS NOT DISTINCT FROM $4
                      AND version = $5
                    FOR UPDATE
                    """,
                    *row[:5],
                )
                if stored is not None and tuple(stored.values()) != row[5:]:
                    raise ValueError(
                        "Conflicting growth-window snapshot for "
                        f"crop_id={row[0]} form={row[1]} version={row[4]}"
                    )
            await connection.execute("SELECT crop_catalog_prune_old_defaults()")


async def get_active_growth_windows(
    connection_or_pool: asyncpg.Connection | asyncpg.Pool,
    profiles: Sequence[CropProfile],
    zone: str | None = None,
    territory: str = "rostov_oblast",
) -> dict[str, GrowthWindow]:
    """Select the highest exact-form version, preferring a known zone."""
    if not profiles:
        return {}
    ids = list({profile.id for profile in profiles})
    async with _connection(connection_or_pool) as connection:
        records = await connection.fetch(
            """
            SELECT crop_id, form, territory, zone, version, precision, end_basis,
                   start_month, start_day, end_month, end_day,
                   reason
            FROM crop_growth_windows
            WHERE crop_id = ANY($1::text[]) AND territory = $2
              AND (zone IS NULL OR zone = $3)
            """,
            ids,
            territory,
            zone,
        )
    by_key = {
        (record["crop_id"], record["form"], record["zone"]): GrowthWindow.model_validate(dict(record))
        for record in records
    }
    selected: dict[str, GrowthWindow] = {}
    for profile in profiles:
        match = by_key.get((profile.id, profile.form, zone)) if zone is not None else None
        if match is None:
            match = by_key.get((profile.id, profile.form, None))
        if match is not None:
            selected[profile.id] = match
    return selected
