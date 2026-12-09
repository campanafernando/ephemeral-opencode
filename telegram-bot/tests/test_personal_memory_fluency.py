"""Stress tests for conversational memory and intent (offline, no PII)."""

from __future__ import annotations

import pytest

from handlers import _extract_operator_answers
from personal_intent import parse_intent


def test_years_of_experience_are_not_job_targets():
    intent = parse_intent(
        "SE CANDIDATE EU JÁ FALEI QUE EU TENHO 9 ANOS DE PYTHON E 6 DE SOFTWARE"
    )

    assert intent.action == "apply"
    assert intent.targets == ()


def test_essa_ai_uses_cached_job_and_extracts_answers():
    intent = parse_intent(
        "pra essa aí se candidate responda 6 anos de development e 9 de python "
        "ja adicione na memória e use o cv de ref pra responder oq puder bora"
    )

    assert intent.action == "apply"
    assert intent.targets == ("this",)
    answers = _extract_operator_answers(
        "pra essa aí responda 6 anos de development e 9 de python "
        "ja adicione na memória e use o cv de ref pra responder oq puder bora"
    )
    assert answers["years_python"] == "9"
    assert answers["years_development"] == "6"
    assert answers["cv_ref"] == "cv de referencia"


def test_apply_to_all_is_not_confused_by_experience_numbers():
    intent = parse_intent(
        "Se candidate em todas bora eu tenho 9 anos de python e 6 de software"
    )

    assert intent.action == "apply"
    assert intent.targets == ("all",)


def test_apply_numeric_target_still_works():
    intent = parse_intent("aplica 1")

    assert intent.action == "apply"
    assert intent.targets == ("1",)


def test_unknown_followup_does_not_invent_query_or_facts():
    intent = parse_intent("como não?")

    assert intent.query == ""
    assert intent.targets == ()
    assert _extract_operator_answers("como não?") == {}


@pytest.mark.parametrize(
    "text,expected",
    [
        ("9 anos de python e 6 de software", {"years_python": "9", "years_development": "6"}),
        ("6 anos de development e 9 de python", {"years_python": "9", "years_development": "6"}),
        ("9 anos de Python e 6 anos de software", {"years_python": "9", "years_development": "6"}),
    ],
)
def test_operator_answer_variants(text, expected):
    answers = _extract_operator_answers(text)

    for key, value in expected.items():
        assert answers[key] == value


def test_notice_and_salary_are_extracted_and_not_targets():
    text = (
        "notice period é 1 week e salario 5k usd a 7k usd priorize "
        "offshore latam remote. Grave na memória e responda sempre assim"
    )
    intent = parse_intent(text)
    answers = _extract_operator_answers(text)

    assert intent.targets == ()
    assert answers["notice_period"] == "1 week"
    assert answers["salary_expectation"] == "5k usd a 7k usd"
    assert answers["salary_min_usd"] == "5000"
    assert answers["salary_max_usd"] == "7000"


def test_job_intent_preserves_role_and_latam_keywords():
    answers = _extract_operator_answers(
        "continue procurando vagas no linkedin, aba publicações, "
        "pesquisar python backend ai remote latam e filtrar pelas mais recentes"
    )

    assert answers["job_intent"] == "python backend ai remote latam"
