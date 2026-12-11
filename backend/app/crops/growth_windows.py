"""Regional growth windows for temperature assessment."""

from __future__ import annotations

import calendar
from datetime import date
from pathlib import Path
from typing import Iterable, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from app.crops.catalogue import load_catalogue_rows
from app.geo import PROJECT_ROOT


DEFAULT_PATH = PROJECT_ROOT / "data" / "crops" / "growth_calendar.yaml"


class GrowthWindow(BaseModel):
    """Calendar boundaries, independent of the ECOCROP threshold snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    crop_id: str
    form: str | None = None
    territory: str = "rostov_oblast"
    zone: str | None = None
    precision: Literal["month", "day", "unknown"]
    end_basis: Literal["maturity", "harvest"] | None = None
    start_month: int | None = None
    start_day: int | None = None
    end_month: int | None = None
    end_day: int | None = None
    version: str
    reason: str | None = None

    @model_validator(mode="after")
    def validate_window(self) -> GrowthWindow:
        if not all(value.strip() for value in (self.crop_id, self.territory, self.version)):
            raise ValueError("crop_id, territory and version are required")
        if self.form is not None and not self.form.strip():
            raise ValueError("form must not be empty")
        if self.zone is not None and not self.zone.strip():
            raise ValueError("zone must not be empty")
        dates = (self.start_month, self.start_day, self.end_month, self.end_day)
        if self.precision == "unknown":
            if any(value is not None for value in dates):
                raise ValueError("unknown window must not contain dates")
            if self.end_basis is not None:
                raise ValueError("unknown window must not have an end basis")
            if not self.reason or not self.reason.strip():
                raise ValueError("unknown window requires a reason")
            return self

        if self.reason is not None:
            raise ValueError("only an unknown window takes a reason")
        if self.start_month is None or self.end_month is None:
            raise ValueError("known window requires start and end months")
        for month in (self.start_month, self.end_month):
            if not 1 <= month <= 12:
                raise ValueError("month must be between 1 and 12")
        if self.precision == "month":
            if self.start_day is not None or self.end_day is not None:
                raise ValueError("month-precision window must not specify days")
        else:
            if self.start_day is None or self.end_day is None:
                raise ValueError("day-precision window requires start and end days")
            try:
                date(2000, self.start_month, self.start_day)
                date(2000, self.end_month, self.end_day)
            except ValueError as exc:
                raise ValueError("day is invalid for its month") from exc
        return self

    def bounds_for_harvest_year(self, year: int) -> tuple[date, date] | None:
        """Return inclusive dates; February 29 exact dates skip non-leap years."""
        if self.precision == "unknown":
            return None
        assert self.start_month is not None and self.end_month is not None
        start_day = 1 if self.precision == "month" else self.start_day
        end_day = (
            calendar.monthrange(year, self.end_month)[1]
            if self.precision == "month"
            else self.end_day
        )
        assert start_day is not None and end_day is not None
        start_year = year - int(
            (self.start_month, start_day) > (self.end_month, end_day)
        )
        try:
            return date(start_year, self.start_month, start_day), date(
                year, self.end_month, end_day
            )
        except ValueError:
            return None


def load_growth_windows(path: str | Path = DEFAULT_PATH) -> list[GrowthWindow]:
    """Read and validate a separately versioned crop calendar snapshot."""
    windows = [GrowthWindow.model_validate(item) for item in load_catalogue_rows(path, "windows")]
    keys = [(window.crop_id, window.form, window.territory, window.zone) for window in windows]
    if len(keys) != len(set(keys)):
        raise ValueError("Growth-window catalogue contains duplicate crop/form entries")
    return windows


def select_default_windows(windows: Iterable[GrowthWindow]) -> dict[str, GrowthWindow]:
    """Choose only crops with one unambiguous calendar record."""
    groups: dict[str, list[GrowthWindow]] = {}
    for window in windows:
        groups.setdefault(window.crop_id, []).append(window)
    return {
        crop_id: matches[0]
        for crop_id, matches in groups.items()
        if len(matches) == 1
    }
