"""Published regional economic baselines and site context for the calculator."""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.auth import current_user
from app.crops import repository
from app.demo import DEMO_AS_OF, demo_monthly_climate, demo_soil
from app.geo import Point, validate_region
from app.providers.nasa_power import get_monthly_climate
from app.providers.soilgrids import get_soil


router = APIRouter(
    prefix="/api/economics", tags=["economics"], dependencies=[Depends(current_user)]
)
logger = logging.getLogger(__name__)
_SOIL_TIMEOUT_SECONDS = 10.0
_CLIMATE_TIMEOUT_SECONDS = 12.0


class Baseline(BaseModel):
    crop_id: str
    yield_c_ha: float | None = None
    yield_estimated: bool = False
    yield_period: str | None = None
    yield_scope: str | None = None
    price_rub_t: float | None = None
    price_period: str | None = None
    price_scope: str | None = None
    seed_cost_rub_ha: float | None = None
    fertilizer_cost_rub_ha: float | None = None


class SiteContext(BaseModel):
    soil_ph: float | None = None
    annual_precipitation_mm: float | None = None
    mean_temperature_c: float | None = None
    climate_period: str | None = None
    demo_as_of: str | None = None


@router.get("/baselines")
async def baselines(request: Request) -> list[Baseline]:
    pool = await request.app.state.database.pool()
    profiles = await repository.get_active_profiles(pool)
    if not profiles:
        return []
    rows = await pool.fetch(
        """SELECT crop_id, form, yield_c_ha, yield_estimated, yield_period, yield_scope,
                  price_rub_t, price_period, price_scope,
                  seed_cost_rub_ha, fertilizer_cost_rub_ha
           FROM crop_economic_baselines
           WHERE crop_id = ANY($1::text[])""",
        [profile.id for profile in profiles],
    )
    current = {
        (row["crop_id"], row["form"]): Baseline.model_validate(dict(row))
        for row in rows
    }
    return [
        current.get((profile.id, profile.form)) or Baseline(crop_id=profile.id)
        for profile in profiles
    ]


@router.get("/context")
async def context(request: Request, lat: float, lon: float) -> SiteContext:
    try:
        point = validate_region(Point(lat=lat, lon=lon))
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="Выберите корректную точку в Ростовской области"
        ) from exc

    demo_mode = request.app.state.demo_mode
    climate_task = (
        asyncio.to_thread(demo_monthly_climate, point) if demo_mode
        else get_monthly_climate(point)
    )
    climate, soil = await asyncio.gather(
        asyncio.wait_for(climate_task, timeout=_CLIMATE_TIMEOUT_SECONDS),
        asyncio.wait_for(
            asyncio.to_thread(demo_soil if demo_mode else get_soil, point),
            timeout=_SOIL_TIMEOUT_SECONDS,
        ),
        return_exceptions=True,
    )
    if isinstance(climate, Exception):
        logger.warning("Could not read calculator climate", exc_info=climate)
        climate = None
    elif not climate.period_complete:
        climate = None
    if isinstance(soil, Exception):
        logger.warning("Could not read calculator soil", exc_info=soil)
        soil = None

    return SiteContext(
        soil_ph=soil.ph.value if soil and soil.ph else None,
        annual_precipitation_mm=climate.annual_precipitation_mm if climate else None,
        mean_temperature_c=climate.mean_temperature_c if climate else None,
        climate_period=climate.period if climate and climate.available else None,
        demo_as_of=DEMO_AS_OF if demo_mode else None,
    )
