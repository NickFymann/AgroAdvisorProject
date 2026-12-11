from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from app.auth import current_user
from app.crops import router as crops_router
from app.crops.care import default_care
from app.crops.repository import load_profiles
from app.main import create_app


CATALOGUE = Path(__file__).resolve().parents[2] / "data" / "crops" / "ecocrop.yaml"


@pytest.mark.asyncio
async def test_crop_directory_requires_login_and_displays_only_reference_values(monkeypatch):
    app = create_app()
    pool = AsyncMock()
    profiles = load_profiles(CATALOGUE)
    read_profiles = AsyncMock(return_value=profiles)
    monkeypatch.setattr(app.state.database, "pool", pool)
    monkeypatch.setattr(crops_router, "get_active_profiles", read_profiles)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/api/crops")).status_code == 401
            pool.assert_not_awaited()
            app.dependency_overrides[current_user] = lambda: None
            response = await client.get("/api/crops")
    finally:
        await app.state.agent_workflow.close()
        await app.state.chat_service.close()
        await app.state.database.close()

    assert response.status_code == 200
    read_profiles.assert_awaited_once_with(pool.return_value)
    cards = response.json()
    assert len(cards) == len(profiles)
    assert {card["care"] for card in cards} == {default_care(profile.id) for profile in profiles}
    assert len({card["care"] for card in cards}) == len(cards)
    barley = next(card for card in cards if card["id"] == "1232")
    assert barley == {
        "id": "1232", "name": "Ячмень обыкновенный", "form": "яровая",
        "optimal": {"temperature": [15, 20], "annual_precipitation": [500, 1000], "soil_ph": [6.5, 7.5]},
        "care": default_care("1232"),
    }


def test_missing_or_differently_scoped_ranges_do_not_appear_as_field_requirements():
    original = load_profiles(CATALOGUE)[0]
    profile = original.model_copy(update={
        "id": "other", "form": None, "criteria": tuple(
            criterion.model_copy(update={"context": "annual"}) if criterion.metric == "temperature"
            else criterion.model_copy(update={"context": "growing_cycle"})
            for criterion in original.criteria if criterion.metric != "soil_ph"
        ),
    })
    card = crops_router._crop_card(profile)
    assert card.form is None
    assert card.optimal.model_dump() == {"temperature": None, "annual_precipitation": None, "soil_ph": None}
    assert card.care == default_care("other") and card.care
