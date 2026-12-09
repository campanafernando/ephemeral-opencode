"""Silent autopilot tests: open LinkedIn, apply, do not narrate."""

from __future__ import annotations

from personal_client import (
    JobCard,
    PersonalOpsError,
    PreparedApplication,
    SubmitResult,
)

from .helpers import GROUP_ID, make_update
from .test_freeform_opportunities import build_handler


def card(index: int) -> JobCard:
    return JobCard(
        url=f"https://www.linkedin.com/jobs/view/{index}/",
        title=f"Vaga {index}",
        company=f"Empresa {index}",
        channel="linkedin_easy_apply",
        easy_apply=True,
    )


class AutopilotClient:
    def __init__(self, cards=None, *, error=None):
        self.cards = list(cards or [])
        self.error = error
        self.prepared = PreparedApplication(
            status="preview_ready",
            confirmation_required=True,
            confirmation_token="tok-auto",
        )
        self.submitted = SubmitResult(status="submitted", submitted=True)
        self.search_calls = []
        self.prepare_calls = []
        self.submit_calls = []

    def search(self, query="", limit=None, **kwargs):
        self.search_calls.append({"query": query, "limit": limit, **kwargs})
        return list(self.cards)

    def prepare(self, job_url, *, profile=None, answers=None):
        self.prepare_calls.append(job_url)
        if self.error is not None:
            raise self.error
        return self.prepared

    def submit(self, token):
        self.submit_calls.append(token)
        return self.submitted


def test_autopilot_applies_quietly_up_to_limit(tmp_path):
    client = AutopilotClient([card(1), card(2), card(3)])
    handler, telegram, _, _ = build_handler(
        tmp_path,
        client,
        autopilot=True,
        auto_submit=True,
        autopilot_limit=2,
    )

    assert handler.maybe_run_autopilot() is True

    assert client.prepare_calls == [card(1).url, card(2).url]
    assert client.submit_calls == ["tok-auto", "tok-auto"]
    assert telegram.sent == []

    # The clock prevents a second run inside the interval.
    assert handler.maybe_run_autopilot() is False
    assert client.prepare_calls == [card(1).url, card(2).url]


def test_autopilot_asks_only_when_a_required_answer_is_missing(tmp_path):
    client = AutopilotClient(
        [card(1)],
        error=PersonalOpsError(
            "conflict",
            409,
            reason="unknown_required_question",
            unknown_fields=("What are your personal core values?",),
        ),
    )
    handler, telegram, _, _ = build_handler(
        tmp_path,
        client,
        autopilot=True,
        auto_submit=True,
    )

    assert handler.maybe_run_autopilot() is True

    assert GROUP_ID in handler._pending_questions
    text = "\n".join(item["text"] for item in telegram.sent)
    assert "What are your personal core values?" in text
    assert "Pergunta 1/1" in text


def test_autopilot_prepares_one_and_waits_for_natural_approval(tmp_path):
    client = AutopilotClient([card(1), card(2)])
    handler, telegram, _, _ = build_handler(
        tmp_path,
        client,
        autopilot=True,
        auto_submit=False,
        autopilot_limit=2,
    )

    assert handler.maybe_run_autopilot() is True

    assert client.prepare_calls == [card(1).url]
    assert client.submit_calls == []
    assert GROUP_ID in handler._pending
    text = "\n".join(item["text"] for item in telegram.sent)
    assert "Detalhes da oportunidade" in text
    assert "Vaga 1" in text
    assert "Responda “envia” ou “pula”" in text

    handler.handle_update(make_update("envia", message_id=11))

    assert client.submit_calls == ["tok-auto"]
    assert GROUP_ID not in handler._pending
    assert any("Candidatura enviada" in item["text"] for item in telegram.sent)


def test_pula_skips_the_prepared_application(tmp_path):
    client = AutopilotClient([card(1)])
    handler, telegram, _, _ = build_handler(
        tmp_path,
        client,
        autopilot=True,
        auto_submit=False,
    )

    assert handler.maybe_run_autopilot() is True
    handler.handle_update(make_update("pula", message_id=12))

    assert client.submit_calls == []
    assert GROUP_ID not in handler._pending
    assert any("pulei essa" in item["text"] for item in telegram.sent)


def test_autopilot_disabled_does_nothing(tmp_path):
    client = AutopilotClient([card(1)])
    handler, telegram, _, _ = build_handler(
        tmp_path,
        client,
        autopilot=False,
        auto_submit=True,
    )

    assert handler.maybe_run_autopilot() is False
    assert client.search_calls == []
    assert client.prepare_calls == []
    assert telegram.sent == []
