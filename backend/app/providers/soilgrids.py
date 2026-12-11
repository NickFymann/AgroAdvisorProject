"""Read SoilGrids values from prepared regional GeoTIFFs."""

import math
from pathlib import Path

import numpy as np
import rasterio
import yaml
from pydantic import BaseModel
from rasterio.errors import RasterioIOError
from rasterio.warp import transform

from app.geo import PROJECT_ROOT, Point, validate_region


DEFAULT_MANIFEST = PROJECT_ROOT / "data" / "manifest.yaml"


class SoilMetric(BaseModel):
    value: float
    unit: str
    depth_cm: tuple[int, int]
    layer_version: str
    resolution_m: float
    source_url: str
    raster_crs: str


class SoilData(BaseModel):
    available: bool
    source: str = "ISRIC SoilGrids"
    attribution: str = "ISRIC - World Soil Information"
    ph: SoilMetric | None = None
    reason: str | None = None


def _unavailable(reason: str, attribution: str) -> SoilData:
    return SoilData(available=False, reason=reason, attribution=attribution)


def get_soil(point: Point, *, manifest_path: Path = DEFAULT_MANIFEST) -> SoilData:
    """Read surface pH, retaining its depth, units, source and resolution."""

    validate_region(point)
    manifest_path = Path(manifest_path)
    if not manifest_path.is_file():
        return _unavailable("manifest_unavailable", "ISRIC - World Soil Information")
    with manifest_path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream)["soilgrids"]
    attribution = config["attribution"]
    layer = config["layers"]["phh2o_0-5cm_mean"]
    raster_path = Path(layer["file"])
    if not raster_path.is_absolute():
        raster_path = manifest_path.parent / raster_path
    if not raster_path.is_file():
        return _unavailable("raster_unavailable", attribution)

    try:
        with rasterio.open(raster_path) as raster:
            if raster.crs is None:
                return _unavailable("raster_crs_missing", attribution)
            x, y = transform("EPSG:4326", raster.crs, [point.lon], [point.lat])
            if not (raster.bounds.left <= x[0] < raster.bounds.right and raster.bounds.bottom < y[0] <= raster.bounds.top):
                return _unavailable("outside_raster", attribution)
            raw = raster.sample([(x[0], y[0])], masked=True)
            value = next(raw)[0]
            if np.ma.is_masked(value) or not math.isfinite(float(value)):
                return _unavailable("nodata", attribution)
            if raster.nodata is not None and float(value) == raster.nodata:
                return _unavailable("nodata", attribution)
            if raster.crs.is_projected:
                resolution_m = float(max(abs(raster.res[0]), abs(raster.res[1])))
            else:
                resolution_m = float(layer["native_resolution_m"])
            ph = SoilMetric(
                value=float(value) / float(layer["conversion_divisor"]),
                unit=layer["unit"],
                depth_cm=tuple(layer["depth_cm"]),
                layer_version=config["version"],
                resolution_m=resolution_m,
                source_url=layer["source_url"],
                raster_crs=raster.crs.to_string(),
            )
            return SoilData(available=True, attribution=attribution, ph=ph)
    except RasterioIOError:
        return _unavailable("raster_unavailable", attribution)
