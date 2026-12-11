"""Explicit question constraints must come from the current wording alone."""

import pytest

from app.agent.question_focus import extract_question_focus


CARDS = [
    {"crop_id": "1191", "name_ru": "Подсолнечник"},
    {"crop_id": "2114", "name_ru": "Пшеница мягкая"},
    {"crop_id": "1232", "name_ru": "Ячмень обыкновенный"},
    {"crop_id": "new", "name_ru": "Новая культура"},
]


@pytest.mark.parametrize(("question", "crop_ids", "metrics"), [
    ("Что с подсолнечником?", {"1191"}, None),
    ("Какой pH почвы здесь?", None, {"soil_ph"}),
    ("Какие культуры подходят здесь и почему?", None, None),
    ("Сравни пшеницу и ячмень", {"2114", "1232"}, None),
    ("Как насчёт неизвестного амаранта?", None, None),
    ("Какая кислотность почвы у подсолнечника?", {"1191"}, {"soil_ph"}),
    ("Осадки для пшеницы", {"2114"}, {"annual_precipitation"}),
    ("Температура ячменя", {"1232"}, {"temperature"}),
    ("Новая культура подходит?", {"new"}, None),
])
def test_extracts_only_explicit_crop_and_metric(question, crop_ids, metrics):
    focus = extract_question_focus(question, CARDS)
    assert focus.crop_ids == (frozenset(crop_ids) if crop_ids else None)
    assert focus.metrics == (frozenset(metrics) if metrics else None)


def test_does_not_infer_new_crop_from_part_of_its_name():
    focus = extract_question_focus("Что с новой?", CARDS)
    assert focus.crop_ids is None


def test_ambiguous_crop_name_is_not_treated_as_error_or_constraint():
    ambiguous = [*CARDS, {"crop_id": "other", "name_ru": "Пшеница мягкая"}]
    focus = extract_question_focus("Какой pH у пшеницы?", ambiguous)
    assert focus.crop_ids is None
    assert focus.metrics == frozenset({"soil_ph"})


def test_full_new_crop_name_overrides_embedded_known_crop_alias():
    cards = [*CARDS, {"crop_id": "winter", "name_ru": "Пшеница озимая"}]
    focus = extract_question_focus("Какой pH у Пшеница озимая?", cards)
    assert focus.crop_ids == frozenset({"winter"})
    assert focus.metrics == frozenset({"soil_ph"})


def test_generic_crop_alias_is_ambiguous_with_a_new_variant():
    cards = [*CARDS, {"crop_id": "winter", "name_ru": "Пшеница озимая"}]
    focus = extract_question_focus("Какой pH у пшеницы?", cards)
    assert focus.crop_ids is None
    assert focus.metrics == frozenset({"soil_ph"})


def test_distinct_full_names_can_be_requested_together():
    cards = [*CARDS, {"crop_id": "winter", "name_ru": "Пшеница озимая"}]
    focus = extract_question_focus("Сравни Пшеница мягкая и Пшеница озимая", cards)
    assert focus.crop_ids == frozenset({"2114", "winter"})


@pytest.mark.parametrize("question", [
    "Какая температура пшеницы и pH подсолнечника?",
    "Температура пшеницы. pH подсолнечника.",
    "Температура пшеницы / pH подсолнечника",
    "Температура пшеницы а pH подсолнечника",
    "Температура пшеницы\npH подсолнечника",
    "Температура пшеницы + pH подсолнечника",
    "Не только температуру пшеницы, но и pH подсолнечника",
])
def test_extracts_explicit_crop_metric_pairs_without_crossing_clauses(question):
    focus = extract_question_focus(question, CARDS)
    assert focus.pairs == frozenset({("2114", "temperature"), ("1191", "soil_ph")})


def test_leaves_crop_metric_pairs_unconstrained_when_wording_is_ambiguous():
    focus = extract_question_focus(
        "Сравни пшеницу и подсолнечник по pH и температуре", CARDS
    )
    assert focus.crop_ids == frozenset({"2114", "1191"})
    assert focus.metrics == frozenset({"soil_ph", "temperature"})
    assert focus.pairs is None


def test_does_not_infer_pairs_when_a_clause_has_an_unpaired_crop():
    focus = extract_question_focus(
        "Температура пшеницы и подсолнечника, pH подсолнечника", CARDS
    )
    assert focus.pairs is None


@pytest.mark.parametrize("question", [
    "Я спрашиваю pH подсолнечника, а не температуру пшеницы",
    "Не температуру пшеницы, а pH подсолнечника",
    "pH подсолнечника, но не температуру пшеницы",
])
def test_negated_clause_is_not_a_positive_crop_metric_request(question):
    focus = extract_question_focus(question, CARDS)
    assert focus.crop_ids == frozenset({"1191"})
    assert focus.metrics == frozenset({"soil_ph"})
    assert focus.pairs is None


@pytest.mark.parametrize(("question", "crop_id", "metric"), [
    ("Не температуру пшеницы и pH подсолнечника, а осадки ячменя",
     "1232", "annual_precipitation"),
    ("pH подсолнечника, но не температуру пшеницы и осадки ячменя",
     "1191", "soil_ph"),
])
def test_negation_covers_both_items_joined_by_and(question, crop_id, metric):
    focus = extract_question_focus(question, CARDS)
    assert focus.crop_ids == frozenset({crop_id})
    assert focus.metrics == frozenset({metric})
    assert ("2114", "temperature") in focus.excluded_pairs


@pytest.mark.parametrize(("word", "crop_id"), [
    ("пшеницы", "2114"), ("ячменя", "1232"),
    ("подсолнуха", "1191"), ("кукурузы", "238663"),
    ("рапса", "549"), ("гороха", "1721"), ("сои", "1150"),
    ("соей", "1150"), ("соею", "1150"),
    ("ржи", "1929"), ("проса", "8280"), ("свёклы", "48742"),
])
def test_current_crop_forms_are_mapped_to_active_cards(word, crop_id):
    cards = [*CARDS, *[
        {"crop_id": ident, "name_ru": name} for ident, name in [
            ("238663", "Кукуруза на зерно"), ("549", "Рапс"),
            ("1721", "Горох посевной"), ("1150", "Соя"),
            ("1929", "Рожь"), ("8280", "Просо посевное"),
            ("48742", "Сахарная свёкла"),
        ]
    ]]
    assert extract_question_focus(f"Что с {word}?", cards).crop_ids == frozenset({crop_id})
