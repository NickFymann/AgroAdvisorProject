import json

import pytest

from app.agent.recommendation import general_recommendation, grounded_answer, recommendation_facts, selected_care
from app.crops.care import default_care


def _criterion(metric, status):
    return {
        "metric": metric, "status": status, "reason": "Недостаточно данных" if status == "insufficient_data" else "",
        "observed_value": None if status == "insufficient_data" else 7,
        "observed_period": None, "complete_seasons": None, "growth_window": None,
        "observed_source": None, "criterion_unit": "pH" if metric == "soil_ph" else "mm",
        "optimal_min": 6, "optimal_max": 8, "absolute_min": 4, "absolute_max": 9,
    }


def _shortlist(known):
    cards = [{
        "crop_id": crop_id, "name_ru": name, "status": "insufficient_data", "reason": "Ряд осадков неполон",
        "criteria": [_criterion("annual_precipitation", "insufficient_data"), _criterion("soil_ph", known)],
    } for crop_id, name in (("1191", "Подсолнечник"), ("1232", "Ячмень обыкновенный"))]
    return recommendation_facts(cards, "Что посадить?", "Что посадить?", [], {}, [])


def test_missing_shared_source_is_explained_once_with_the_known_factor():
    facts, _ = _shortlist("optimized")
    answer, refs = general_recommendation(facts)
    assert [ref["crop_id"] for ref in refs] == ["1191", "1232"]
    assert answer.casefold().count("осад") == 1
    assert "почв" in answer.casefold()
    assert "подсолнечник" in answer.casefold() and "ячмень" in answer.casefold()


def test_no_comparable_observations_means_no_suggested_crops():
    facts, _ = _shortlist("insufficient_data")
    answer, refs = general_recommendation(facts)
    assert not facts["crops"] and refs == []
    assert "данных" in answer


@pytest.mark.parametrize(("tip", "use_reference"), [
    ("Во время цветения осматривайте корзинки и проверяйте, не появились ли пятна.", False),
    ("Проверяйте растения по инструкции на https://example.org.", True),
    ("Внесите 40 кг удобрения на гектар.", True),
    ("Внесите пять килограммов удобрения.", True),
    ("Обнаружена гниль корзинок. Примените фунгицид.", True),
    ("Ваше поле пересохло. Проверьте влажность почвы.", True),
    ("В начале кущения ячменя осматривайте его побеги.", True),
    ({"source_url": "https://example.org"}, True),
    (None, True),
])
def test_model_tip_is_validated_without_replacing_the_main_answer(tip, use_reference):
    facts, focus = _shortlist("optimized")
    answer = "В предварительный выбор вошёл подсолнечник. Данных об осадках пока недостаточно."
    raw = json.dumps({
        "answer": answer, "focus": [{"crop_id": "1191", "metric": "soil_ph"}],
        "care_advice": {"1191": tip, "1232": "Осмотрите всходы."},
    })
    names = [{"crop_id": crop["crop_id"], "name_ru": crop["crop"]} for crop in facts["crops"]]
    assert grounded_answer(raw, facts, focus, names) == (
        answer, ["1191"], {"1191": default_care("1191") if use_reference else tip}
    )


@pytest.mark.parametrize(("question", "status", "show"), [
    ("Какие культуры для моего поля?", "optimized", True),
    ("Подойдёт ли подсолнечник для поля?", "optimized", True),
    ("Подойдёт ли подсолнечник для поля?", "outside", False),
    ("Подойдёт ли подсолнечник для поля?", "insufficient_data", False),
    ("Какой pH у подсолнечника?", "optimized", False),
    ("Какое окно роста у подсолнечника?", "optimized", False),
])
def test_care_only_for_crop_choice_with_agronomic_support(question, status, show):
    cards = [{"crop_id": "1191", "name_ru": "Подсолнечник", "status": status, "reason": "",
              "criteria": [_criterion("soil_ph", status)]}]
    facts, _ = recommendation_facts(cards, question, question, [], {}, [])
    assert selected_care(facts, ["1191"]) == ({"1191": default_care("1191")} if show else {})
