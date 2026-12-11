"""PostgreSQL persistence for dated NASA POWER T2M values."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Mapping

import asyncpg


@dataclass(frozen=True)
class StoredTemperatureSeries:
    source_cell: str
    start_date: date
    end_date: date
    time_standard: str
    data_version: str
    retrieved_at: datetime
    values: Mapping[date, float | None]
    source_url: str


class TemperatureStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def load_complete(
        self,
        source_cell: str,
        start_date: date,
        end_date: date,
        time_standard: str = "LST",
    ) -> StoredTemperatureSeries | None:
        """Return a cached interval only when a complete load covers every day."""
        if start_date > end_date:
            raise ValueError("Start date must not follow end date")
        async with self.pool.acquire() as connection:
            load = await connection.fetchrow(
                """SELECT data_version, retrieved_at, source_url
                   FROM temperature_loads
                   WHERE source_cell = $1 AND time_standard = $2
                     AND complete AND start_date <= $3 AND end_date >= $4
                   ORDER BY retrieved_at DESC
                   LIMIT 1""",
                source_cell, time_standard, start_date, end_date,
            )
            if load is None:
                return None

            rows = await connection.fetch(
                """SELECT day, t2m_c
                   FROM temperature_daily
                   WHERE source_cell = $1 AND time_standard = $2
                     AND data_version = $3 AND day BETWEEN $4 AND $5
                   ORDER BY day""",
                source_cell, time_standard, load["data_version"], start_date, end_date,
            )
        if len(rows) != (end_date - start_date).days + 1:
            return None
        return StoredTemperatureSeries(
            source_cell=source_cell,
            start_date=start_date,
            end_date=end_date,
            time_standard=time_standard,
            data_version=load["data_version"],
            retrieved_at=load["retrieved_at"],
            values={row["day"]: row["t2m_c"] for row in rows},
            source_url=load["source_url"],
        )

    async def save_series(
        self,
        source_cell: str,
        start_date: date,
        end_date: date,
        time_standard: str,
        data_version: str,
        retrieved_at: datetime,
        values: Mapping[date, float | None],
        source_url: str,
        complete: bool,
    ) -> None:
        """Upsert a download atomically; absent date keys make it incomplete."""
        if start_date > end_date:
            raise ValueError("Start date must not follow end date")
        if time_standard not in ("LST", "UTC"):
            raise ValueError("Unsupported time standard")
        if not source_cell or not data_version or not source_url:
            raise ValueError("Source cell, version and URL are required")
        if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
            raise ValueError("Retrieved time must have a timezone")

        records = []
        for day, temperature in values.items():
            if type(day) is not date or day < start_date or day > end_date:
                raise ValueError("Temperature day is outside the loaded range")
            if temperature is not None and (
                isinstance(temperature, bool)
                or not isinstance(temperature, (int, float))
                or not math.isfinite(temperature)
            ):
                raise ValueError("Temperature must be a finite number or missing")
            records.append((
                source_cell, day, temperature, temperature is None,
                time_standard, data_version, retrieved_at,
            ))
        covered = complete and len(values) == (end_date - start_date).days + 1

        async with self.pool.acquire() as connection:
            async with connection.transaction():
                # Serialize writes for one source/version before inspecting completed
                # ranges, so a partial retry cannot race with a full download.
                await connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended($1::text, 0))",
                    json.dumps([source_cell, time_standard, data_version]),
                )
                if not covered and records:
                    completed_ranges = await connection.fetch(
                        """SELECT start_date, end_date FROM temperature_loads
                           WHERE source_cell = $1 AND time_standard = $2
                             AND data_version = $3 AND complete
                             AND start_date <= $4 AND end_date >= $5""",
                        source_cell, time_standard, data_version,
                        end_date, start_date,
                    )
                    records = [
                        record for record in records
                        if not any(
                            interval["start_date"] <= record[1] <= interval["end_date"]
                            for interval in completed_ranges
                        )
                    ]
                if records:
                    await connection.executemany(
                        """INSERT INTO temperature_daily
                           (source_cell, day, t2m_c, is_missing, time_standard,
                            data_version, retrieved_at)
                           VALUES ($1, $2, $3, $4, $5, $6, $7)
                           ON CONFLICT (source_cell, day, time_standard, data_version)
                           DO UPDATE SET t2m_c = EXCLUDED.t2m_c,
                               is_missing = EXCLUDED.is_missing,
                               retrieved_at = EXCLUDED.retrieved_at""",
                        records,
                    )
                await connection.execute(
                    """INSERT INTO temperature_loads
                       (source_cell, start_date, end_date, time_standard,
                        data_version, retrieved_at, source_url, complete)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                       ON CONFLICT (source_cell, start_date, end_date,
                                    time_standard, data_version)
                       DO UPDATE SET
                           retrieved_at = CASE
                               WHEN temperature_loads.complete AND NOT EXCLUDED.complete
                               THEN temperature_loads.retrieved_at
                               ELSE EXCLUDED.retrieved_at END,
                           source_url = CASE
                               WHEN temperature_loads.complete AND NOT EXCLUDED.complete
                               THEN temperature_loads.source_url
                               ELSE EXCLUDED.source_url END,
                           complete = temperature_loads.complete OR EXCLUDED.complete""",
                    source_cell, start_date, end_date, time_standard,
                    data_version, retrieved_at, source_url, covered,
                )
