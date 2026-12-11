"""A shared catalogue of the reference values shown in chat."""

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.auth import current_user
from app.crops.care import default_care
from app.crops.repository import CropProfile, get_active_profiles


router = APIRouter(prefix="/api/crops", tags=["crops"], dependencies=[Depends(current_user)])


class OptimalRanges(BaseModel):
    temperature: tuple[float, float] | None = None
    annual_precipitation: tuple[float, float] | None = None
    soil_ph: tuple[float, float] | None = None


class CropCard(BaseModel):
    id: str
    name: str
    form: str | None
    optimal: OptimalRanges
    care: str


_CARD_CONTEXT = {
    "temperature": "growing_cycle",
    "annual_precipitation": "annual",
    "soil_ph": "soil_unspecified",
}


def _crop_card(profile: CropProfile) -> CropCard:
    ranges = {
        criterion.metric: (criterion.optimal_min, criterion.optimal_max)
        for criterion in profile.criteria
        if criterion.context == _CARD_CONTEXT[criterion.metric]
    }
    return CropCard(
        id=profile.id, name=profile.name_ru, form=profile.form,
        optimal=OptimalRanges(**ranges), care=default_care(profile.id),
    )


@router.get("")
async def crop_directory(request: Request) -> list[CropCard]:
    profiles = await get_active_profiles(await request.app.state.database.pool())
    return [_crop_card(profile) for profile in profiles]
