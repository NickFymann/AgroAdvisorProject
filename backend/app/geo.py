"""WGS84 coordinates and the shared Rostov Oblast boundary."""

import json
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import shape


PROJECT_ROOT = Path(__file__).resolve().parents[2]
REGION_FILE = PROJECT_ROOT / "data" / "region" / "rostov.geojson"


class Point(BaseModel):
    """A latitude/longitude point in EPSG:4326, in that field order."""

    model_config = ConfigDict(allow_inf_nan=False, frozen=True)

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


@lru_cache(maxsize=1)
def region_geojson() -> dict:
    """Return the same boundary feature used by the server and the map."""

    with REGION_FILE.open(encoding="utf-8") as stream:
        return json.load(stream)


@lru_cache(maxsize=1)
def _region_shape():
    return shape(region_geojson()["geometry"])


def is_in_region(point: Point) -> bool:
    """Include the boundary itself, as well as its interior."""

    return bool(_region_shape().covers(ShapelyPoint(point.lon, point.lat)))


def validate_region(point: Point) -> Point:
    if not is_in_region(point):
        raise ValueError("point outside Rostov Oblast")
    return point
