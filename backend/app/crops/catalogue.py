"""Read a shared catalogue release and its records."""

from pathlib import Path

import yaml


def load_catalogue_rows(path: str | Path, collection: str) -> list[dict]:
    with Path(path).open(encoding="utf-8") as stream:
        document = yaml.safe_load(stream)
    if not isinstance(document, dict) or not isinstance(document.get(collection), list):
        raise ValueError(f"Crop catalogue must contain a {collection} list")
    release = document.get("version")
    if not isinstance(release, str) or not release.strip():
        raise ValueError("Crop catalogue requires a release version")
    rows = document[collection]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"Invalid record in {collection}")
    return [{**row, "version": release} for row in rows]
