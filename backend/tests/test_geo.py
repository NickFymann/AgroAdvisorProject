import math

import pytest
from pydantic import ValidationError

from app.geo import Point, is_in_region, region_geojson, validate_region


def test_region_covers_rostov_and_rejects_outside_point():
    rostov = Point(lat=47.2357, lon=39.7015)
    outside = Point(lat=55.7558, lon=37.6173)
    geometry = region_geojson()["geometry"]
    first_ring = geometry["coordinates"][0][0] if geometry["type"] == "MultiPolygon" else geometry["coordinates"][0]
    border_lon, border_lat = first_ring[0]

    assert is_in_region(rostov)
    assert is_in_region(Point(lat=border_lat, lon=border_lon))
    assert not is_in_region(outside)
    assert validate_region(rostov) == rostov
    with pytest.raises(ValueError, match="outside"):
        validate_region(outside)


@pytest.mark.parametrize(
    "lat,lon",
    [(math.nan, 39.7), (math.inf, 39.7), (-math.inf, 39.7), (91, 39.7), (47.2, 181)],
)
def test_point_rejects_nonfinite_and_out_of_range_coordinates(lat, lon):
    with pytest.raises(ValidationError):
        Point(lat=lat, lon=lon)
