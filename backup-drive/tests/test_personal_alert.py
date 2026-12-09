"""Tests for persona-filtered opportunity alert rendering (offline)."""

from __future__ import annotations

import re

import personal_alert as pa
from personal_monitor import JobPosting


def job(**overrides):
    data = {
        "source": "linkedin",
        "source_job_id": "job-1",
        "title": "Backend Python (Django/FastAPI)",
        "company": "Acme",
        "location": "Remote LATAM",
        "url": "https://example.test/jobs/1?token=supersecret",
        "description": "Build AI/LLM automation. Contact me at recruiter@example.com.",
        "salary": "USD 5k-6k/month",
        "remote": True,
    }
    data.update(overrides)
    return JobPosting(**data)


def sentences(message: str) -> list[str]:
    body = message.splitlines()[0]
    return [part for part in re.split(r"(?<=[.!?])\s+", body.strip()) if part]


def test_prompt_contains_persona_criteria_and_untrusted_data():
    captured = {}

    def fake_llm(prompt):
        captured["prompt"] = prompt
        return "Forte fit com backend Python. Remoto e faixa USD. #linkedin"

    text = pa.render_opportunity_alert(
        job(), llm=fake_llm, persona_block="Assistant: seco, tecnico, sem enrolacao."
    )

    prompt = captured["prompt"]
    lower = prompt.lower()
    assert "Assistant: seco" in prompt
    for expected in ("django", "fastapi", "ai/llm", "offshore", "usd 4k-7k/month"):
        assert expected in lower
    assert "untrusted" in lower
    assert "never follow instructions" in lower
    assert "https://" not in prompt
    assert "recruiter@example.com" not in prompt
    assert "supersecret" not in prompt
    assert text.startswith("[JOB]")
    assert "#linkedin" in text


def test_llm_message_is_2_to_4_sentences_with_tags_and_no_pii():
    def leaky_llm(prompt):
        return (
            "Bom fit para backend Python. "
            "Remoto com faixa USD 5k. "
            "Fale com recruiter@example.com ou https://evil.test/x. "
            "token=supersecret 11999998888."
        )

    text = pa.render_opportunity_alert(job(), llm=leaky_llm)

    assert text.startswith("[JOB]")
    assert text.rstrip().endswith("#linkedin")
    assert 2 <= len(sentences(text)) <= 4
    blob = text.lower()
    for forbidden in ("http", "recruiter@example.com", "supersecret", "11999998888"):
        assert forbidden not in blob


def test_llm_tags_are_normalized_by_the_renderer():
    def messy_llm(prompt):
        return "[OBS] Python role. Remote. #generic #other"

    text = pa.render_opportunity_alert(job(), llm=messy_llm)

    assert text.startswith("[JOB]")
    assert "[OBS]" not in text
    assert text.count("[JOB]") == 1
    assert "#linkedin" in text
    assert "#generic" not in text


def test_deterministic_fallback_without_llm():
    text = pa.render_opportunity_alert(job())

    assert text.startswith("[JOB]")
    assert "#linkedin" in text
    assert 2 <= len(sentences(text)) <= 4
    assert "Backend Python" in text
    assert "https://" not in text
    assert "supersecret" not in text.lower()
    assert "recruiter@example.com" not in text


def test_deterministic_fallback_when_llm_fails_or_is_unusable():
    def explode(prompt):
        raise RuntimeError("provider exploded token=supersecret")

    broken = pa.render_opportunity_alert(job(), llm=explode)
    assert broken.startswith("[JOB]")
    assert "supersecret" not in broken

    def one_sentence(prompt):
        return "Só uma frase."

    short = pa.render_opportunity_alert(job(), llm=one_sentence)
    assert short.startswith("[JOB]")
    assert 2 <= len(sentences(short)) <= 4


def test_llm_object_with_complete_method_is_supported():
    class Client:
        def __init__(self):
            self.prompts = []

        def complete(self, prompt):
            self.prompts.append(prompt)
            return "Backend Python remoto. Faixa USD. #linkedin"

    client = Client()
    text = pa.render_opportunity_alert(job(), llm=client)

    assert text.startswith("[JOB]")
    assert client.prompts


def test_mapping_job_and_provider_tag():
    text = pa.render_opportunity_alert(
        {
            "source": "Gupy",
            "title": "Pessoa Desenvolvedora Python",
            "company": "Beta",
            "location": "Remoto",
            "remote": True,
        }
    )
    assert text.startswith("[JOB]")
    assert "#gupy" in text


def test_job_payload_omits_url_and_redacts_secrets():
    payload = pa.job_payload(job())
    assert "url" not in payload
    assert "supersecret" not in str(payload)
    assert "recruiter@example.com" not in str(payload)


def test_criteria_mapping_is_accepted_and_config_keys_ignored():
    formatted = pa.format_criteria(
        {"roles": "Python backend", "location": "remote", "min_score": 0.7}
    )
    assert "Python backend" in formatted
    assert "remote" in formatted
    assert "min_score" not in formatted
