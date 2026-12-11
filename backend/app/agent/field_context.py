"""Ground model answers in measured conditions without ranking unrelated crops."""

import json
import math
import re

from app.agent.dialogue import checked_text, prompt_data
from app.agent.recommendation import _WRITTEN_NUMBERS
from app.providers.nasa_power import ClimateData
from app.providers.soilgrids import SoilData


_TOKEN = re.compile(r"\{([a-z_]+)\}")


def _number(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def field_facts(
    question: str, analysis_question: str, history: list[dict], point: dict,
    climate: ClimateData, soil: SoilData,
) -> dict:
    observations: dict[str, str] = {}
    if climate.available:
        for key, value in (
            ("mean_temperature_c", climate.mean_temperature_c),
            ("annual_precipitation_mm", climate.annual_precipitation_mm),
        ):
            if value is not None and math.isfinite(value):
                observations[key] = _number(value)
        if observations and climate.period_complete and re.fullmatch(r"\d{4}-\d{4}", climate.period):
            observations["climate_period"] = climate.period
    if soil.available and soil.ph is not None and math.isfinite(soil.ph.value):
        observations["soil_ph"] = _number(soil.ph.value)
        start, end = soil.ph.depth_cm
        observations["soil_depth_cm"] = f"{start}–{end}"

    return {
        "question": question,
        "analysis_question": analysis_question,
        "recent_history": [{"role": turn["role"], "text": turn["text"]} for turn in history[-6:]],
        "point": point,
        "observations": observations,
        "climate_period_complete": climate.period_complete,
    }


def field_instruction(facts: dict) -> str:
    return (
        "Сведения об участке. Ты агрономический советник. Ответь на русском в одном или двух коротких "
        "абзацах и один раз приведи каждый показатель. Ответь на все части сообщения question. "
        "Используй analysis_question и recent_history для уточнения "
        "смысла, не заменяя ими исходный вопрос и не перенося наблюдения с других участков. "
        "Опиши запрошенные условия участка по observations: mean_temperature_c — среднегодовая "
        "температура в °C, annual_precipitation_mm — среднее количество осадков за год в мм, "
        "climate_period — период климатических наблюдений, soil_ph — pH, soil_depth_cm — глубина "
        "в см, к которой относится оценка pH. Это исторические климатические данные и оценка кислотности верхнего "
        "слоя, а не текущая погода или полный анализ почвы. Если показателя нет, не додумывай его. "
        "При climate_period_complete=false поясни, что климатические данные за базовый период неполны. "
        "Если спрашивают о конкретном растении, прямо назови его и ответь на вопрос о нём. "
        "Расскажи о потребностях растения и свяжи их с данными участка там, где это возможно. "
        "Для растения без рассчитанной оценки отдели общие сведения от наблюдений. "
        "Объясни, чего не хватает для вывода о посадке, если данных недостаточно. "
        "Не давай гарантии пригодности по этим данным и не подменяй обсуждаемое растение другими культурами. "
        "Величины, интервалы и даты в ответе пиши только подстановками, например "
        "«среднегодовая температура {mean_temperature_c} °C, pH верхнего слоя {soil_ph}». "
        "В каждой подстановке используй только существующий ключ observations. "
        "Единицы пиши рядом обычным текстом. Не пиши числовые величины прописью. "
        'Без ссылок. Верни только JSON {"answer":"твой готовый текст"}.'
        + prompt_data(facts)
    )


def grounded_field_answer(raw: str, facts: dict) -> str:
    payload = json.loads(raw)
    if not isinstance(payload, dict) or set(payload) != {"answer"}:
        raise ValueError("invalid_model_output")
    answer = checked_text(payload["answer"])
    prose = _TOKEN.sub("", answer)
    if re.search(r"[\d{}<>]", prose) or _WRITTEN_NUMBERS.search(prose):
        raise ValueError("invalid_model_output")

    def substitute(match: re.Match) -> str:
        value = facts["observations"].get(match.group(1))
        if value is None:
            raise ValueError("invalid_model_output")
        return value

    return _TOKEN.sub(substitute, answer)
