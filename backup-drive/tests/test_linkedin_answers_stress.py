"""Stress tests for explicit operator answers in Easy Apply (offline)."""

from __future__ import annotations

import pytest

import linkedin_apply as la


class RecordingBrowser:
    def __init__(self) -> None:
        self.fill_calls: list[tuple[str, str]] = []
        self.select_calls: list[tuple[str, str]] = []
        self.submit_clicks = 0

    def fill(self, selector: str, value: str) -> bool:
        self.fill_calls.append((selector, value))
        return True

    def select_radio(self, selector: str, value: str) -> bool:
        self.select_calls.append((selector, value))
        return True


def test_normalize_answers_preserves_canonical_keys_and_drops_empty():
    normalized = la._normalize_answers(
        {
            "years_python": "9",
            "Years Development": "6",
            "what_is_your_name": "Jane Doe",
            "empty": "",
            "  spaced key  ": "value",
        }
    )

    assert normalized["years_python"] == "9"
    assert normalized["years_development"] == "6"
    assert normalized["what_is_your_name"] == "Jane Doe"
    assert normalized["spaced_key"] == "value"
    assert "empty" not in normalized
    assert la._normalize_answers(None) == {}


def test_normalize_answers_rejects_non_mapping():
    with pytest.raises(TypeError):
        la._normalize_answers(["years_python=9"])


def test_match_answer_exact_multiword_label_and_semantic_keys():
    answers = la._normalize_answers(
        {
            "what_is_your_name": "Jane Doe",
            "years_python": "9",
            "years_development": "6",
        }
    )

    assert (
        la._match_answer(
            la.InputField(name="_r_1_", label="What is your name?"),
            answers,
        )
        == "Jane Doe"
    )
    assert (
        la._match_answer(
            la.InputField(
                name="_r_2_",
                label="How many years of hands-on experience do you have with Python?",
            ),
            answers,
        )
        == "9"
    )
    assert (
        la._match_answer(
            la.InputField(
                name="_r_3_",
                label="How many years of professional software development experience do you have?",
            ),
            answers,
        )
        == "6"
    )
    assert (
        la._match_answer(
            la.InputField(name="_r_4_", label="Do you require visa sponsorship?"),
            answers,
        )
        is None
    )


def test_fill_fields_uses_explicit_answers_without_guessing_or_submit():
    browser = RecordingBrowser()
    engine = la.LinkedInEasyApply(browser)  # type: ignore[arg-type]
    engine._answers = la._normalize_answers(
        {"years_python": "9", "years_development": "6"}
    )
    fields = [
        la.InputField(
            name="_r_2p_",
            label="How many years of professional software development experience do you have?",
            type="text",
            required=True,
            selector="#_r_2p_",
        ),
        la.InputField(
            name="_r_31_",
            label="How many years of hands-on experience do you have with Python?",
            type="text",
            required=True,
            selector="#_r_31_",
        ),
        la.InputField(
            name="_r_99_",
            label="Unknown required field",
            type="text",
            required=True,
            selector="#_r_99_",
        ),
    ]

    unknown, filled = engine._fill_fields(fields, {})

    assert browser.fill_calls == [("#_r_2p_", "6"), ("#_r_31_", "9")]
    assert len(filled) == 2
    assert "Unknown required field" in unknown
    assert browser.submit_clicks == 0


def test_fill_fields_skips_prefilled_and_never_touches_resume():
    browser = RecordingBrowser()
    engine = la.LinkedInEasyApply(browser)  # type: ignore[arg-type]
    engine._answers = la._normalize_answers({"years_python": "9"})
    fields = [
        la.InputField(name="years_python", label="Python years", type="text", value="1", selector="#a"),
        la.InputField(name="resume", label="Currículo", type="radio", selector="#cv"),
        la.InputField(name="years_python", label="Python years", type="text", required=True, selector="#b"),
    ]

    unknown, _filled = engine._fill_fields(fields, {})

    assert unknown == ()
    assert browser.fill_calls == [("#b", "9")]
    assert browser.submit_clicks == 0


def test_match_answer_notice_and_compensation_fields():
    answers = la._normalize_answers(
        {
            "notice_period": "1 week",
            "salary_expectation": "4000-7000 USD/month",
        }
    )

    assert (
        la._match_answer(
            la.InputField(name="_notice", label="What is your notice period?"),
            answers,
        )
        == "1 week"
    )
    assert (
        la._match_answer(
            la.InputField(
                name="_comp",
                label="What is your compensation expectation?",
            ),
            answers,
        )
        == "4000-7000 USD/month"
    )
