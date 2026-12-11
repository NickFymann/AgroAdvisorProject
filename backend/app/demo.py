"""Explicit, dated demonstration scenarios for the public API."""

from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import replace
from datetime import date, datetime
from functools import lru_cache

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from app.agent.dialogue import local_route, requests_field_context, requests_selection
from app.agent.question_focus import extract_question_focus
from app.agent.recommendation import general_recommendation
from app.crops.care import default_care
from app.crops.growth_windows import GrowthWindow, load_growth_windows
from app.crops.repository import load_profiles
from app.crops.search import CropSearchHit
from app.geo import PROJECT_ROOT, Point
from app.providers.nasa_power import (
    ClimateData, DailyTemperature, parse_climate,
)
from app.providers.open_meteo import ForecastData, parse_forecast
from app.providers.soilgrids import SoilData


DEMO_AS_OF = "2026-12-01"
_FIXTURES = PROJECT_ROOT / "backend" / "tests" / "fixtures"
_SOIL_FIXTURE = PROJECT_ROOT / "data" / "fixtures" / "soilgrids-2026-11-29.json"
_DAILY_FIXTURE = "demo_daily_temperature_1990_2020.json"
_DAILY_SOURCE_CELL = "DEMO:NASA-POWER:rostov-monthly-expanded:2026-12-01.1"
_DAILY_SOURCE = "DEMO synthetic daily temperature from NASA POWER monthly T2M"
_SCENARIO_TOLERANCE_DEGREES = 0.08
DEMO_SCENARIOS = {
    "west_field": {"lat": 47.25, "lon": 38.5},
    "north_field": {"lat": 49.1, "lon": 41.0},
    "rostov_urban": {"lat": 47.2357, "lon": 39.7015},
    "east_field": {"lat": 47.8, "lon": 42.2},
    "south_field": {"lat": 46.6, "lon": 40.7},
}


def demo_mode_enabled() -> bool:
    value = os.getenv("DEMO_MODE", "").strip()
    if value not in ("", "0", "1"):
        raise ValueError("DEMO_MODE must be 1, 0, or empty")
    return value == "1"


def demo_description(enabled: bool) -> dict:
    if not enabled:
        return {"enabled": False}
    return {
        "enabled": True,
        "as_of": DEMO_AS_OF,
        "scenarios": DEMO_SCENARIOS,
    }


@lru_cache(maxsize=8)
def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _soil_fixture() -> dict:
    return json.loads(_SOIL_FIXTURE.read_text(encoding="utf-8"))


def demo_scenario_for_point(point: Point) -> str | None:
    matches = (
        (name, (point.lat - coords["lat"]) ** 2 + (point.lon - coords["lon"]) ** 2)
        for name, coords in DEMO_SCENARIOS.items()
        if abs(point.lat - coords["lat"]) <= _SCENARIO_TOLERANCE_DEGREES
        and abs(point.lon - coords["lon"]) <= _SCENARIO_TOLERANCE_DEGREES
    )
    closest = min(matches, key=lambda match: match[1], default=None)
    return closest[0] if closest else None


def _unavailable_climate() -> ClimateData:
    return ClimateData(
        source="DEMO fixture / NASA POWER",
        source_url="https://power.larc.nasa.gov/",
        available=False,
        period="1991-2020",
        mean_temperature_c=None,
        annual_precipitation_mm=None,
        monthly_precipitation_mm={},
        missing_months=(),
        complete_years=(),
        period_complete=False,
        temperature_period_complete=False,
        reason="demo_point_not_in_fixture",
    )


def demo_monthly_climate(point: Point) -> ClimateData:
    """Return the captured representative monthly response for a demo point."""
    if demo_scenario_for_point(point) is None:
        return _unavailable_climate()
    monthly_fixture = _fixture("demo_nasa_rostov_1991_2020.json")
    return replace(
        parse_climate(monthly_fixture["response"]),
        source="NASA POWER (DEMO Rostov representative snapshot)",
        source_url=monthly_fixture["source_url"],
    )


async def demo_climate(point: Point, client, temperature_store) -> ClimateData:
    """Use a captured monthly response and persist its labeled daily expansion."""
    monthly = demo_monthly_climate(point)
    if monthly.reason == "demo_point_not_in_fixture":
        return monthly
    daily_fixture = _fixture(_DAILY_FIXTURE)
    first = date.fromisoformat(daily_fixture["start_date"])
    last = date.fromisoformat(daily_fixture["end_date"])
    version = daily_fixture["data_version"]
    retrieved_at = datetime.fromisoformat(daily_fixture["fixture_created_at"])
    stored = await temperature_store.load_complete(
        _DAILY_SOURCE_CELL, first, last, daily_fixture["time_standard"]
    )
    if stored is not None and stored.data_version == version:
        values = stored.values
        retrieved_at = stored.retrieved_at
    else:
        values = {
            date.fromisoformat(day): float(value)
            for day, value in daily_fixture["values_by_date"].items()
        }
        if (
            len(values) != (last - first).days + 1
            or min(values) != first or max(values) != last
            or any(value is None for value in values.values())
        ):
            raise ValueError("demo daily fixture is incomplete")
        await temperature_store.save_series(
            source_cell=_DAILY_SOURCE_CELL,
            start_date=first,
            end_date=last,
            time_standard=daily_fixture["time_standard"],
            data_version=version,
            retrieved_at=retrieved_at,
            values=values,
            source_url=monthly.source_url,
            complete=True,
        )
    daily = DailyTemperature(
        source=_DAILY_SOURCE,
        source_cell=_DAILY_SOURCE_CELL,
        source_url=monthly.source_url,
        available=True,
        start_date=first,
        end_date=last,
        values=values,
        missing_dates=(),
        coverage_complete=True,
        period_complete=True,
        time_standard=daily_fixture["time_standard"],
        temperature_unit=daily_fixture["unit"],
        data_version=version,
        retrieved_at=retrieved_at,
        reason=None,
    )
    return replace(monthly, daily_temperature=daily)


async def demo_forecast(point: Point, client) -> ForecastData:
    fixture = _fixture("demo_open_meteo_rostov.json")
    retrieved_at = datetime.fromisoformat(fixture["retrieved_at"])
    if demo_scenario_for_point(point) is None:
        return ForecastData(
            source="Open-Meteo (DEMO fixture)",
            source_url=fixture["source_url"],
            available=False,
            timezone="Europe/Moscow",
            retrieved_at=retrieved_at,
            days=(),
            reason="demo_point_not_in_fixture",
        )
    return replace(
        parse_forecast(fixture["response"], retrieved_at, fixture["source_url"]),
        source=(
            "Open-Meteo (ДЕМО: снимок для Ростова-на-Дону, "
            f"{fixture['requested_point']['lat']}, {fixture['requested_point']['lon']}; "
            "выбранная точка может отличаться)"
        ),
    )


def demo_soil(point: Point) -> SoilData:
    scenario = demo_scenario_for_point(point)
    item = next(
        (entry for entry in _soil_fixture()["points"] if entry["name"] == scenario),
        None,
    )
    if item is None:
        return SoilData(available=False, source="ISRIC SoilGrids (DEMO fixture)", reason="demo_point_not_in_fixture")
    fixture_point = item["point"]
    source = (
        "ISRIC SoilGrids (ДЕМО: снимок точки "
        f"{fixture_point['lat']}, {fixture_point['lon']}; "
        "выбранная точка может отличаться)"
    )
    return SoilData.model_validate(item["soil"]).model_copy(
        update={"source": source}
    )


async def demo_search(question: str, pool) -> list[CropSearchHit]:
    """Return a dated explanatory snippet without loading the embedding model."""
    return [CropSearchHit(
        crop_id="2114",
        criterion_metric="temperature",
        content="Демо: климат и почва сравниваются с требованиями мягкой пшеницы FAO ECOCROP.",
        cosine_distance=0.0,
    )]


def demo_growth_window_overrides(point: Point) -> dict[str, GrowthWindow] | None:
    if demo_scenario_for_point(point) != "north_field":
        return None
    return {"1191": GrowthWindow(
        crop_id="1191",
        form="яровая",
        precision="unknown",
        version="demo-unknown-2026-12-01.1",
        reason="Демо-сценарий: региональное окно роста не задано",
    )}


class DemoModel(BaseLlm):
    """Local ADK stand-in for both model calls in the dated offline scenarios."""

    def __init__(self) -> None:
        super().__init__(model=_fixture("demo_model_2026-12-01.json")["model_name"])

    async def generate_content_async(self, llm_request, stream=False):
        fixture = _fixture("demo_model_2026-12-01.json")
        instruction = llm_request.config.system_instruction
        if not isinstance(instruction, str):
            instruction = "\n".join(
                part.text for part in instruction.parts if part.text
            )
        facts = json.JSONDecoder().raw_decode(
            instruction.split("Структурированные данные:\n", 1)[1]
        )[0]
        if "crops" in facts:
            response = _demo_recommendation(facts)
            selected = {ref["crop_id"] for ref in response["focus"]}
            response["care_advice"] = {
                crop["crop_id"]: crop["care_reference"].partition(". ")[0].rstrip(".") + "."
                for crop in facts["crops"] if crop["crop_id"] in selected and crop.get("care_reference")
            }
            await asyncio.sleep(fixture["response_delay_ms"] / 1000)
        elif "observations" in facts:
            response = _demo_field_context(facts)
        else:
            response = _demo_dialogue(facts)
        yield LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(response, ensure_ascii=False))],
            )
        )


@lru_cache(maxsize=1)
def _demo_crop_subjects() -> list[dict]:
    windows = {window.crop_id: window for window in load_growth_windows()}
    return [{"crop_id": crop.id, "name_ru": crop.name_ru, "window": windows.get(crop.id)}
            for crop in load_profiles(PROJECT_ROOT / "data" / "crops" / "ecocrop.yaml")]


def _demo_dialogue(facts: dict) -> dict:
    question, history = facts["question"], facts["recent_history"]
    if requests_field_context(question):
        return {"intent": "field_context", "answer": ""}
    route = local_route(question, history)
    q = question.casefold().replace("ё", "е")
    shown = [turn for turn in history if turn.get("care_advice") and turn.get("point") == facts["point"]]
    if not shown or requests_selection(q) or not re.search(
        r"подробнее|расскажи|почему|за что|когда|срок|как насчет|ухажива|по уходу", q
    ) or re.search(r"скрипт|\bкод\b|стих|фильм|песн|анекдот|рецепт", q):
        return route

    subjects = _demo_crop_subjects()
    named = extract_question_focus(q, subjects).crop_ids
    references = {card["crop_id"]: turn for turn in shown for card in turn["care_advice"]}
    if named and not named <= references.keys():
        return route
    if not named:
        if not re.search(r"\b(его|ее|их|он[иа]?|ним|ней|ними)\b|^а?\s*почему", q):
            return route
        named = next((ids for turn in reversed(history) if turn["role"] == "user"
                      and (ids := extract_question_focus(turn["text"], subjects).crop_ids)), None)
        if not named or not named <= references.keys():
            named = {card["crop_id"] for card in shown[-1]["care_advice"]}
    if len(named) != 1:
        return {"intent": "conversation", "answer": "О какой из предложенных культур вы хотите узнать подробнее?"}

    crop_id, = named
    subject = next(crop for crop in subjects if crop["crop_id"] == crop_id)
    window = subject["window"]
    if re.search(r"почему|за что", q):
        previous = references[crop_id]["text"].casefold()
        if re.search(r"(?:кислотност|ph).*?в пределах оптимума", previous):
            answer = "Кислотность участка благоприятна для этой культуры. Это один из факторов, по которым она вошла в подбор."
        elif re.search(r"температур.*?в пределах оптимума", previous):
            answer = "В период роста этой культуре подходит температурный режим участка."
        else:
            answer = "При подборе учитывались доступные данные о климате и почве. Окончательный выбор зависит также от предшественника и запаса влаги перед посевом."
    elif re.search(r"уход|ухажива", q):
        answer = default_care(crop_id).split(". ")[-1]
    elif window and window.start_month and re.search(r"сея|сеять|сеют|сев|посад|подробнее|как насчет", q):
        months = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь")
        answer = (f"По региональному календарю начало посева культуры «{subject['name_ru']}» приходится на {months[window.start_month - 1]}. "
                  "Точный день выбирайте по влажности и готовности почвы к обработке.")
    else:
        answer = "Что вас больше интересует в этой культуре — сроки посева, уход за всходами или уборка?"
    return {"intent": "conversation", "answer": answer}


def _demo_field_context(facts: dict) -> dict[str, str]:
    """Provide deterministic output for the offline field-context fixture."""
    observations = facts["observations"]
    climate = []
    if "mean_temperature_c" in observations:
        climate.append("среднегодовая температура — {mean_temperature_c} °C")
    if "annual_precipitation_mm" in observations:
        climate.append("средние годовые осадки — {annual_precipitation_mm} мм")
    lines = []
    if climate:
        prefix = "За {climate_period} годы " if "climate_period" in observations else "По данным о климате "
        lines.append(prefix + ", ".join(climate) + ".")
    if "soil_ph" in observations:
        depth = " на глубине {soil_depth_cm} см" if "soil_depth_cm" in observations else ""
        lines.append(f"Кислотность почвы{depth} — pH {{soil_ph}}.")

    question = facts["question"].casefold()
    if re.search(r"\bел(?:ь|и|ью|ям|ями|ей)\b", question):
        lines.append(
            "Для ели нужен отдельный осмотр участка. Прежде чем решать, стоит ли её сеять, "
            "уточните вид ели и проверьте влажность и дренаж почвы."
        )
    elif re.search(r"\b(?:посеять|сеять|посадить|сажать|выращивать)\b", question):
        lines.append(
            "Чтобы оценить, подойдёт ли это растение участку, уточните его вид и проверьте "
            "влажность и дренаж почвы."
        )
    return {"answer": " ".join(lines) or "По этой точке нет демоданных о климате и почве."}


def _demo_recommendation(facts: dict) -> dict:
    if facts["general_selection"]:
        answer, refs = general_recommendation(facts)
        return {"answer": answer, "focus": refs}
    focus, lines = [], []
    question = facts["question"].casefold()
    status_text = {
        "optimized": "Условия для этой культуры оптимальны.",
        "acceptable": "Эту культуру можно рассмотреть для участка.",
        "outside": "Условия участка выходят за допустимые для этой культуры пределы.",
        "insufficient_data": "Полностью оценить пригодность этой культуры пока нельзя.",
    }
    for crop in facts["crops"][:2]:
        ranked = sorted(crop["criteria"], key=lambda item: (
            0 if item["status"] == "insufficient_data" else
            1 if item["status"] == "outside" else 2 if item["status"] == "acceptable" else 3
        ))
        factor = next((item for item in ranked if item["metric"] == "temperature" and
                       any(word in question for word in ("окно", "период", "источник"))), ranked[0])
        crop_id, metric = crop["crop_id"], factor["metric"]
        focus.append({"crop_id": crop_id, "metric": metric})
        ref = f"{crop_id}:{metric}"
        if "окно" in question and "window" in factor["fields"]:
            detail = f"период роста — {{window:{ref}}}"
        elif factor["status"] == "insufficient_data":
            detail = factor["reason"].split(": Демо-сценарий")[0].lower()
        else:
            unit = "" if metric == "soil_ph" else f" {factor['unit']}"
            detail = f"{factor['label']} — {{value:{ref}}}{unit}"
        lines.append(f"{crop['crop']}: {detail}. {status_text[crop['status']]}")
    return {"answer": " ".join(lines), "focus": focus}
