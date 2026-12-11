"""Load a dated, auditable economics snapshot into the editable database table."""

import json
from decimal import Decimal
from pathlib import Path

import asyncpg


SNAPSHOT = Path(__file__).resolve().parents[2] / "data" / "economics" / "rostov-2026-12-02.json"

_COLUMNS = (
    "crop_id", "form", "yield_c_ha", "yield_estimated", "yield_period", "yield_scope",
    "yield_source_url", "yield_source_note", "price_rub_t", "price_period",
    "price_scope", "price_source_url", "price_source_note", "seed_cost_rub_ha",
    "seed_cost_source_urls", "fertilizer_cost_rub_ha",
    "fertilizer_cost_source_urls", "cost_note", "snapshot_version",
)
_INSERT = (
    "INSERT INTO crop_economic_baselines (" + ", ".join(_COLUMNS) + ") VALUES ("
    + ", ".join(f"${position}" for position in range(1, len(_COLUMNS) + 1)) + ")"
)
_KEEP_EXISTING = _INSERT + " ON CONFLICT (crop_id, form) DO NOTHING"
_REPLACE = (
    _INSERT + " ON CONFLICT (crop_id, form) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in _COLUMNS[2:])
    + ", loaded_at = now()"
)
_YIELD_COLUMNS = (
    "yield_c_ha", "yield_estimated", "yield_period", "yield_scope",
    "yield_source_url", "yield_source_note",
)
_FILL_MISSING_YIELDS = (
    _INSERT + " ON CONFLICT (crop_id, form) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in _YIELD_COLUMNS)
    + ", loaded_at = now() WHERE crop_economic_baselines.yield_c_ha IS NULL"
)


def _number(row: dict, key: str) -> Decimal | None:
    value = row.get(key)
    return None if value is None else Decimal(str(value))


def _source_reference(row: dict, metric: str, sources: dict[str, str]) -> tuple[str | None, str | None]:
    reference = row.get(f"{metric}_reference")
    if not reference:
        return None, None
    key, _, note = reference.partition(",")
    try:
        resolved_note = note.strip()
        for source_key in sorted(sources, key=len, reverse=True):
            resolved_note = resolved_note.replace(source_key, sources[source_key])
        return sources[key.strip()], resolved_note or None
    except KeyError as exc:
        raise ValueError(f"Unknown {metric} source key {key.strip()!r}") from exc


def _source_urls(row: dict, field: str, sources: dict[str, str]) -> list[str]:
    keys = row.get(field)
    if not isinstance(keys, list) or not keys:
        raise ValueError(f"{row['crop_id']} is missing {field}")
    try:
        return [sources[key] for key in keys]
    except KeyError as exc:
        raise ValueError(f"Unknown source key {exc.args[0]!r} for {row['crop_id']}") from exc


def snapshot_rows(snapshot_path: Path = SNAPSHOT) -> list[tuple]:
    """Resolve references once so every database row carries its own provenance."""
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    sources = snapshot["sources"]
    version = snapshot["version"]
    cost_note = snapshot["cost_example_note"]
    rows = []
    seen = set()
    for row in snapshot["baselines"]:
        key = (row["crop_id"], row["form"])
        if key in seen:
            raise ValueError(f"Duplicate economics baseline for {key}")
        seen.add(key)
        yield_source_url, yield_source_note = _source_reference(row, "yield", sources)
        price_source_url, price_source_note = _source_reference(row, "price", sources)
        rows.append((
            *key,
            _number(row, "yield_c_ha"), bool(row.get("yield_estimated", False)),
            row.get("yield_period"), row.get("yield_scope"),
            yield_source_url, yield_source_note,
            _number(row, "price_rub_t"), row.get("price_period"), row.get("price_scope"),
            price_source_url, price_source_note,
            _number(row, "seed_cost_rub_ha"), _source_urls(row, "seed_cost_source_keys", sources),
            _number(row, "fertilizer_cost_rub_ha"),
            _source_urls(row, "fertilizer_cost_source_keys", sources),
            cost_note, version,
        ))
    return rows


async def import_snapshot(
    connection: asyncpg.Connection, *, overwrite: bool = False, snapshot_path: Path = SNAPSHOT,
    crop_ids: set[str] | None = None, fill_missing_yields: bool = False,
) -> int:
    """Seed rows, replace rows, or fill only missing yields from the checked snapshot."""
    if overwrite and fill_missing_yields:
        raise ValueError("overwrite and fill_missing_yields are mutually exclusive")
    query = _FILL_MISSING_YIELDS if fill_missing_yields else _REPLACE if overwrite else _KEEP_EXISTING
    rows = snapshot_rows(snapshot_path)
    if crop_ids is not None:
        unknown = crop_ids - {row[0] for row in rows}
        if unknown:
            raise ValueError(f"Unknown crop IDs in economics snapshot: {', '.join(sorted(unknown))}")
    changed = 0
    for row in rows:
        if crop_ids is not None and row[0] not in crop_ids:
            continue
        result = await connection.execute(query, *row)
        changed += int(result.rsplit(" ", 1)[-1])
    return changed
