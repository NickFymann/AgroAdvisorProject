"""Regional calendar and date-boundary rules for growth windows."""

from datetime import date
from pathlib import Path

import pytest
import yaml

from app.crops.growth_windows import (
    GrowthWindow,
    load_growth_windows,
    select_default_windows,
)


CATALOGUE = Path(__file__).resolve().parents[2] / "data" / "crops" / "growth_calendar.yaml"
CROP_IDS = {"2114", "1232", "1191", "238663", "549", "1721", "1150", "1929", "8280", "48742"}
CALENDAR_MONTHS = {
    "2114": (8, 7),
    "1232": (3, 7),
    "1191": (4, 9),
    "238663": (4, 9),
    "549": (8, 7),
    "1721": (3, 7),
    "1150": (4, 9),
    "1929": (8, 7),
    "8280": (4, 8),
    "48742": (3, 11),
}


def window(**changes) -> GrowthWindow:
    data = {
        "crop_id": "2114",
        "form": "озимая",
        "precision": "month",
        "start_month": 10,
        "end_month": 5,
        "version": "2026-11-29",
    }
    data.update(changes)
    return GrowthWindow.model_validate(data)


def test_canonical_catalogue_preserves_ten_month_windows_and_end_bases() -> None:
    windows = load_growth_windows(CATALOGUE)

    assert len(windows) == 10
    assert {item.crop_id for item in windows} == CROP_IDS
    assert all(item.precision == "month" for item in windows)
    assert {item.crop_id: (item.start_month, item.end_month) for item in windows} == CALENDAR_MONTHS
    assert all(item.version == "2026-11-29.10" for item in windows)
    assert all(item.territory == "rostov_oblast" and item.zone is None for item in windows)
    assert {item.crop_id: item.form for item in windows} == {
        crop_id: ("озимая" if crop_id in {"2114", "549", "1929"} else "яровая")
        for crop_id in CROP_IDS
    }
    for item in windows:
        assert item.end_basis == (
            "maturity" if item.crop_id in {"1191", "238663", "549", "1150"} else "harvest"
        )
        assert item.bounds_for_harvest_year(2020) is not None


def test_month_window_uses_complete_month_including_leap_day() -> None:
    month = window(start_month=2, end_month=2)

    assert month.bounds_for_harvest_year(2020) == (date(2020, 2, 1), date(2020, 2, 29))
    assert month.bounds_for_harvest_year(2019) == (date(2019, 2, 1), date(2019, 2, 28))


def test_winter_window_starts_in_previous_calendar_year() -> None:
    winter = window(start_month=10, end_month=5)

    assert winter.bounds_for_harvest_year(1991) == (date(1990, 10, 1), date(1991, 5, 31))


def test_day_window_keeps_exact_inclusive_boundaries() -> None:
    exact = window(
        precision="day", start_month=9, start_day=15, end_month=6, end_day=10
    )

    assert exact.bounds_for_harvest_year(2020) == (date(2019, 9, 15), date(2020, 6, 10))


def test_exact_february_29_is_skipped_in_non_leap_year() -> None:
    exact = window(
        precision="day", start_month=1, start_day=20, end_month=2, end_day=29
    )

    assert exact.bounds_for_harvest_year(2020) == (date(2020, 1, 20), date(2020, 2, 29))
    assert exact.bounds_for_harvest_year(2019) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"start_month": 13},
        {"end_month": 0},
        {"start_day": 10},
        {"precision": "day", "start_month": 4, "start_day": 31, "end_month": 6, "end_day": 1},
        {"precision": "day", "start_day": 1},
    ],
)
def test_known_window_rejects_invalid_dates(changes: dict) -> None:
    with pytest.raises(ValueError):
        window(**changes)


def test_unknown_window_rejects_dates_and_requires_reason() -> None:
    with pytest.raises(ValueError):
        window(precision="unknown", start_month=None, end_month=None, reason=None)
    with pytest.raises(ValueError):
        window(precision="unknown", end_month=None, reason="No calendar found")


def test_ambiguous_forms_have_no_default() -> None:
    winter = window(form="озимая")
    spring = window(form="яровая", start_month=3, end_month=7)
    unknown = window(
        crop_id="1191", form=None, precision="unknown", start_month=None,
        end_month=None,
        reason="No verified local calendar",
    )

    defaults = select_default_windows([winter, spring, unknown])

    assert "2114" not in defaults
    assert defaults["1191"] == unknown


def test_loader_rejects_duplicate_crop_form(tmp_path: Path) -> None:
    source = window().model_dump(mode="json")
    path = tmp_path / "duplicate.yaml"
    path.write_text(
        yaml.safe_dump({"version": "test", "windows": [source, source]}, allow_unicode=True),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate"):
        load_growth_windows(path)
