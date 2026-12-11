import json

import pytest

from app.agent import dialogue


FIELD_QUESTION = "Расскажи о климате и почве на моём участке. можно ли там сеять ель также расскажи"


@pytest.mark.parametrize(("question", "expected"), [
    (FIELD_QUESTION, True),
    ("Какая почва на моём участке?", True),
    ("Опиши климат выбранного поля", True),
    ("Привет, я на своём участке", False),
    ("Что такое климат и почва?", False),
    ("Опиши климат участка и подбери культуры для посева", False),
    ("Расскажи о почве на участке и подойдёт ли пшеница", False),
    ("Напиши скрипт, который расскажет о климате и почве на моём участке", False),
    ("Переведи на английский: «Расскажи о климате и почве на моём участке»", False),
])
def test_field_context_fallback_requires_a_specific_site_description(question, expected):
    assert dialogue.requests_field_context(question) is expected


def test_parse_route_preserves_a_compound_field_context_question():
    route = {"intent": "field_context", "answer": "", "analysis_question": FIELD_QUESTION}
    assert dialogue.parse_route(json.dumps(route, ensure_ascii=False)) == route
