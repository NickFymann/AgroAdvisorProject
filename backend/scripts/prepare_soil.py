"""Crop an ISRIC SoilGrids VRT to a local regional GeoTIFF.

Run from the project root after network access is available:
    docker compose --profile prepare run --rm soil-prep

For a local source, run from the backend directory with
``python -m scripts.prepare_soil --source path/to/source.tif``.
"""

import argparse
import math
import os
import tempfile
from pathlib import Path

import rasterio
from rasterio.windows import Window, from_bounds
from rasterio.warp import transform_bounds
from shapely.geometry import shape

from app.geo import PROJECT_ROOT, REGION_FILE, region_geojson


SOURCE_URL = "https://files.isric.org/soilgrids/latest/data/phh2o/phh2o_0-5cm_mean.vrt"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "soil" / "phh2o_0-5cm_mean.tif"


def _gdal_source(source: str) -> str:
    if source.startswith(("https://", "http://")):
        return f"/vsicurl?max_retry=3&retry_delay=1&list_dir=no&url={source}"
    return source


def prepare_layer(
    source: str = SOURCE_URL,
    output: Path = DEFAULT_OUTPUT,
    *,
    region_path: Path = REGION_FILE,
    overwrite: bool = False,
) -> Path:
    """Keep source pixels and CRS; crop to the region's bounding box."""

    output = Path(output)
    if output.exists() and not overwrite:
        raise FileExistsError(f"{output} exists; pass --overwrite to replace it")
    if Path(region_path) == REGION_FILE:
        geometry = region_geojson()["geometry"]
    else:
        import json

        with Path(region_path).open(encoding="utf-8") as stream:
            geometry = json.load(stream)["geometry"]
    bounds = shape(geometry).bounds
    with rasterio.open(_gdal_source(source)) as src:
        if src.crs is None:
            raise ValueError("source raster has no CRS")
        projected = transform_bounds("EPSG:4326", src.crs, *bounds, densify_pts=41)
        floating = from_bounds(*projected, transform=src.transform)
        col = math.floor(floating.col_off)
        row = math.floor(floating.row_off)
        right = math.ceil(floating.col_off + floating.width)
        bottom = math.ceil(floating.row_off + floating.height)
        window = Window(col, row, right - col, bottom - row)
        window = window.intersection(Window(0, 0, src.width, src.height))
        profile = src.profile.copy()
        profile.update(
            driver="GTiff",
            width=int(window.width),
            height=int(window.height),
            count=1,
            transform=src.window_transform(window),
            compress="deflate",
            predictor=2,
        )
        profile.pop("blockxsize", None)
        profile.pop("blockysize", None)
        if window.width >= 256 and window.height >= 256:
            profile.update(tiled=True, blockxsize=256, blockysize=256)
        else:
            profile.update(tiled=False)
        output.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output.stem}-", suffix=output.suffix, dir=output.parent
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            with rasterio.open(temporary, "w", **profile) as dst:
                for _, dst_window in dst.block_windows(1):
                    src_window = Window(
                        window.col_off + dst_window.col_off,
                        window.row_off + dst_window.row_off,
                        dst_window.width,
                        dst_window.height,
                    )
                    dst.write(src.read(1, window=src_window), 1, window=dst_window)
                dst.update_tags(
                    1, source=source, attribution="ISRIC - World Soil Information"
                )
            if output.exists() and not overwrite:
                raise FileExistsError(f"{output} exists; pass --overwrite to replace it")
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=SOURCE_URL, help="ISRIC VRT URL or local raster")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    output = prepare_layer(args.source, args.output, overwrite=args.overwrite)
    print(output)


if __name__ == "__main__":
    main()
