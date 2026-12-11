import json

import pytest

from app.agent.field_context import field_facts, grounded_field_answer
from app.providers.nasa_power import ClimateData
from app.providers.soilgrids import SoilData, SoilMetric


QUESTION = "Расскажи о климате и почве на моём участке. Можно ли там сеять ель?"


def test_field_facts_keep_the_full_question_and_only_compact_observations():
    climate = ClimateData(
        source="NASA POWER", source_url="https://example.test/climate", available=True,
        period="1991-2020", mean_temperature_c=13, annual_precipitation_mm=535,
        monthly_precipitation_mm={"2020-01": 45.0}, missing_months=(), complete_years=(),
        period_complete=True,
    )
    soil = SoilData(available=True, ph=SoilMetric(
        value=6.5, unit="pH", depth_cm=(0, 5), layer_version="test",
        resolution_m=250, source_url="https://example.test/soil", raster_crs="EPSG:4326",
    ))

    facts = field_facts(QUESTION, "Какие условия на участке?", [], {"lat": 47.2, "lon": 39.7}, climate, soil)

    assert facts["question"] == QUESTION
    assert facts["observations"] == {
        "climate_period": "1991-2020",
        "mean_temperature_c": "13",
        "annual_precipitation_mm": "535",
        "soil_ph": "6,5",
        "soil_depth_cm": "0–5",
    }


def test_field_answer_keeps_the_models_prose_and_fills_measured_values():
    answer = "В среднем {mean_temperature_c} °C, pH почвы {soil_ph}. Для ели уточните вид и условия увлажнения."
    facts = {"observations": {"mean_temperature_c": "13", "soil_ph": "6,5"}}
    assert grounded_field_answer(json.dumps({"answer": answer}), facts) == (
        "В среднем 13 °C, pH почвы 6,5. Для ели уточните вид и условия увлажнения."
    )


@pytest.mark.parametrize("answer", [
    "На участке выпадает 999 мм осадков.",
    "pH участка составляет девять.",
    "Осадков за год {annual_precipitation_mm} мм.",
    "В среднем {mean_temperature_c} °C. Подробнее: https://example.test.",
])
def test_field_answer_rejects_unsupplied_values_and_links(answer):
    with pytest.raises(ValueError):
        grounded_field_answer(json.dumps({"answer": answer}), {"observations": {"mean_temperature_c": "13"}})
