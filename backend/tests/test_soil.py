from pathlib import Path

import numpy as np
import pytest
import rasterio
import yaml
from rasterio.transform import from_origin
from rasterio.warp import transform

from app.geo import Point
from app.providers.soilgrids import get_soil
from scripts import prepare_soil
from scripts.prepare_soil import prepare_layer


def _soil_fixture(tmp_path: Path):
    lat, lon = 47.2357, 39.7015
    x, y = transform("EPSG:4326", "EPSG:3857", [lon], [lat])
    raster = tmp_path / "phh2o.tif"
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        height=1,
        width=2,
        count=1,
        dtype="int16",
        crs="EPSG:3857",
        transform=from_origin(x[0] - 500, y[0] + 500, 1000, 1000),
        nodata=-32768,
    ) as dst:
        dst.write(np.array([[65, -32768]], dtype="int16"), 1)

    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "soilgrids": {
                    "version": "SoilGrids250m 2.0",
                    "attribution": "ISRIC - World Soil Information",
                    "layers": {
                        "phh2o_0-5cm_mean": {
                            "file": str(raster),
                            "source_url": "https://files.isric.org/soilgrids/latest/data/phh2o/phh2o_0-5cm_mean.vrt",
                            "depth_cm": [0, 5],
                            "conversion_divisor": 10,
                            "unit": "pH",
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    second_lon, second_lat = transform("EPSG:3857", "EPSG:4326", [x[0] + 1000], y)
    return manifest, Point(lat=lat, lon=lon), Point(lat=second_lat[0], lon=second_lon[0])


def test_soil_pixel_units_and_nodata(tmp_path):
    manifest, valid_point, nodata_point = _soil_fixture(tmp_path)

    result = get_soil(valid_point, manifest_path=manifest)
    assert result.available
    assert result.source == "ISRIC SoilGrids"
    assert result.ph is not None
    assert result.ph.value == 6.5
    assert result.ph.unit == "pH"
    assert result.ph.depth_cm == (0, 5)
    assert result.ph.layer_version == "SoilGrids250m 2.0"
    assert result.ph.resolution_m == 1000

    missing = get_soil(nodata_point, manifest_path=manifest)
    assert not missing.available
    assert missing.ph is None
    assert missing.reason == "nodata"


def test_missing_soil_raster_is_explicit(tmp_path):
    manifest, point, _ = _soil_fixture(tmp_path)
    (tmp_path / "phh2o.tif").unlink()

    result = get_soil(point, manifest_path=manifest)
    assert not result.available
    assert result.reason == "raster_unavailable"


def test_prepare_soil_crops_source_to_region_bbox(tmp_path):
    source = tmp_path / "global.tif"
    output = tmp_path / "regional.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=10,
        height=10,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(35, 52, 1, 1),
        nodata=-32768,
    ) as dst:
        dst.write(np.full((10, 10), 65, dtype="int16"), 1)

    prepare_layer(str(source), output)

    with rasterio.open(output) as cropped:
        assert cropped.width < 10
        assert cropped.height < 10
        assert cropped.crs.to_string() == "EPSG:4326"
        assert cropped.nodata == -32768
        assert next(cropped.sample([(39.7015, 47.2357)]))[0] == 65


def test_geographic_raster_uses_manifest_native_resolution(tmp_path):
    lat, lon = 47.25, 38.5
    raster = tmp_path / "geographic.tif"
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        width=1,
        height=1,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(lon - 0.01, lat + 0.01, 0.02, 0.02),
        nodata=-32768,
    ) as dst:
        dst.write(np.array([[65]], dtype="int16"), 1)
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "soilgrids": {
                    "version": "SoilGrids250m 2.0",
                    "attribution": "ISRIC - World Soil Information",
                    "layers": {
                        "phh2o_0-5cm_mean": {
                            "file": str(raster),
                            "source_url": "https://files.isric.org/soilgrids/latest/data/phh2o/phh2o_0-5cm_mean.vrt",
                            "depth_cm": [0, 5],
                            "conversion_divisor": 10,
                            "unit": "pH",
                            "native_resolution_m": 250,
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    result = get_soil(Point(lat=lat, lon=lon), manifest_path=manifest)
    assert result.available
    assert result.ph.resolution_m == 250


def test_prepare_soil_read_failure_preserves_existing_raster(tmp_path, monkeypatch):
    source = tmp_path / "global.tif"
    output = tmp_path / "regional.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=1024,
        height=1024,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(35, 52, 0.01, 0.01),
        nodata=-32768,
    ) as dst:
        dst.write(np.full((1024, 1024), 65, dtype="int16"), 1)
    with rasterio.open(
        output,
        "w",
        driver="GTiff",
        width=1,
        height=1,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(39.7, 47.3, 0.1, 0.1),
        nodata=-32768,
    ) as dst:
        dst.write(np.array([[71]], dtype="int16"), 1)
    original_bytes = output.read_bytes()
    real_open = rasterio.open

    class FailingSource:
        def __init__(self, inner):
            self.inner = inner
            self.read_count = 0

        def __enter__(self):
            self.inner.__enter__()
            return self

        def __exit__(self, *args):
            return self.inner.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def read(self, *args, **kwargs):
            self.read_count += 1
            if self.read_count == 2:
                raise OSError("simulated source read failure")
            return self.inner.read(*args, **kwargs)

    def open_with_failure(path, *args, **kwargs):
        opened = real_open(path, *args, **kwargs)
        return FailingSource(opened) if str(path) == str(source) else opened

    monkeypatch.setattr(prepare_soil.rasterio, "open", open_with_failure)

    with pytest.raises(OSError, match="simulated source read failure"):
        prepare_layer(str(source), output, overwrite=True)

    assert output.read_bytes() == original_bytes
    assert {path.name for path in tmp_path.iterdir()} == {"global.tif", "regional.tif"}
