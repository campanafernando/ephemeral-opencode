"""Batch apply must survive a login gate and keep going."""

from __future__ import annotations

from personal_client import PersonalOpsError

from .helpers import GROUP_ID, make_update
from .test_personal_ops_linkedin_handlers import (
    PrepareMapClient,
    build_handler,
    make_cards,
    prepare_ready,
)


class SpyOpportunities:
    def __init__(self) -> None:
        self.applied: list[str] = []
        self.skipped: list[str] = []
        self.failed: list[str] = []

    def applied_urls(self):
        return set()

    def is_applied(self, url):
        return False

    def status(self, url):
        return ""

    def mark_applied(self, url):
        self.applied.append(url)
        return True

    def mark_skipped(self, url):
        self.skipped.append(url)
        return True

    def mark_failed(self, url):
        self.failed.append(url)
        return True


def build_batch(tmp_path, cards, prepare_map, *, auto_submit=True):
    client = PrepareMapClient(cards, prepare_map)
    handler, telegram, _, _, _ = build_handler(
        tmp_path, personal_client=client, auto_submit=auto_submit
    )
    spy = SpyOpportunities()
    handler._opportunities = spy
    return client, handler, telegram, spy


def test_batch_continues_after_login_gate_and_success(tmp_path):
    cards = make_cards(3)
    first, second, third = (card.url for card in cards)
    client, handler, telegram, spy = build_batch(
        tmp_path,
        cards,
        {
            first: PersonalOpsError("conflict", 409, reason="login"),
            second: prepare_ready("tok-second"),
            third: PersonalOpsError(
                "conflict", 409, reason="navigation_failed"
            ),
        },
    )

    handler.handle_update(make_update("aplique em todas começando pela primeira"))

    assert client.prepare_calls == [first, second, third]
    assert client.submit_calls == ["tok-second"]
    text = "\n".join(item["text"] for item in telegram.sent)
    assert "login/senha" in text
    assert "Vaga 1" in text
    assert "Lote concluído: 1 candidatura" in text
    assert first not in spy.applied
    assert first not in spy.skipped
    assert handler._failed_cards[GROUP_ID].url == first


def test_captcha_still_stops_the_batch(tmp_path):
    cards = make_cards(3)
    first, second, _third = (card.url for card in cards)
    client, handler, telegram, _spy = build_batch(
        tmp_path,
        cards,
        {
            first: PersonalOpsError("conflict", 409, reason="captcha"),
            second: prepare_ready("tok-second"),
        },
    )

    handler.handle_update(make_update("aplique em todas começando pela primeira"))

    assert client.prepare_calls == [first]
    assert client.submit_calls == []
    assert any("CAPTCHA" in item["text"] for item in telegram.sent)


def test_single_aplica_1_still_stops_on_login(tmp_path):
    cards = make_cards(3)
    first, _second, _third = (card.url for card in cards)
    client, handler, telegram, _spy = build_batch(
        tmp_path,
        cards,
        {
            first: PersonalOpsError("conflict", 409, reason="login"),
        },
    )

    handler.handle_update(make_update("aplica 1"))

    assert client.prepare_calls == [first]
    assert client.submit_calls == []
    text = "\n".join(item["text"] for item in telegram.sent)
    assert "login/senha" in text
    assert "Parei em" not in text
