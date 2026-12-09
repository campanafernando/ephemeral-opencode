from __future__ import annotations

import logging

import pytest

import handlers as handlers_module
from config import Config
from handlers import BotHandler, personal_ops_plan
from personal_intent import (
    APPLY_SCOPE_QUESTION,
    APPROVE_QUESTION,
    BROWSER_MESSAGE_QUESTION,
    DENY_QUESTION,
    UNLIMITED_QUESTION,
    parse_intent,
)
from store import HistoryStore

from .helpers import FakeLLM, FakeOps, FakeTelegram, GROUP_ID, make_config, make_update


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeOrchestrator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.answer = "resposta do gateway"

    def handle(self, query, *, chat_id):
        self.calls.append((query, chat_id))
        return self.answer


class MemorySpy:
    """Record every memory call so tests can assert read-only behavior."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def remember(self, *args, **kwargs):
        self.calls.append(("remember", args, kwargs))
        return 1

    def forget(self, *args, **kwargs):
        self.calls.append(("forget", args, kwargs))
        return 0

    def search(self, *args, **kwargs):
        self.calls.append(("search", args, kwargs))
        return []

    def context(self, *args, **kwargs):
        self.calls.append(("context", args, kwargs))
        return ""

    def list(self, *args, **kwargs):
        self.calls.append(("list", args, kwargs))
        return []

    def stats(self, *args, **kwargs):
        self.calls.append(("stats", args, kwargs))
        return {}


def build_handler(
    tmp_path,
    *,
    enabled: bool = True,
    orchestrator=None,
    memory=None,
    **config_overrides,
):
    config_overrides.setdefault("personal_ops_enabled", enabled)
    config_overrides.setdefault("accept_plain", True)
    cfg = make_config(db_path=str(tmp_path / "history.db"), **config_overrides)
    store = HistoryStore(
        cfg.db_path,
        max_messages=cfg.max_history,
        ttl_seconds=cfg.history_ttl_hours * 3600,
        max_content_chars=max(cfg.max_input_chars, cfg.max_reply_chars),
        max_total_chars=cfg.max_context_chars,
        clock=Clock(),
    )
    telegram = FakeTelegram()
    llm = FakeLLM()
    ops = FakeOps()
    handler = BotHandler(
        config=cfg,
        telegram=telegram,
        llm=llm,
        store=store,
        ops=ops,
        bot_username="Assistant",
        knowledge="fatos de teste",
        memory=memory,
        orchestrator=orchestrator,
        clock=Clock(),
    )
    return handler, telegram, llm, store, cfg


def test_flag_off_does_not_classify_and_keeps_llm_path(tmp_path, monkeypatch):
    def explode(_text):
        raise AssertionError("classifier must not run when the flag is off")

    monkeypatch.setattr(handlers_module, "parse_intent", explode)
    handler, telegram, llm, store, _ = build_handler(tmp_path, enabled=False)

    handler.handle_update(make_update("aplica em todas"))

    assert len(llm.calls) == 1
    assert telegram.sent[0]["text"] == llm.text
    assert "Plano somente leitura" not in telegram.sent[0]["text"]
    # Normal LLM path still stores exactly one turn.
    assert len(store.history(GROUP_ID)) == 2


def test_flag_off_unknown_text_is_unchanged(tmp_path):
    handler, telegram, llm, store, _ = build_handler(tmp_path, enabled=False)

    handler.handle_update(make_update("conversa fiada"))

    assert len(llm.calls) == 1
    assert telegram.sent[0]["text"] == llm.text
    assert len(store.history(GROUP_ID)) == 2


@pytest.mark.parametrize(
    ("text", "expected_action", "expected_fragment"),
    [
        ("aplica em todas", "apply", "aplicar"),
        ("checa vagas", "monitor", "monitorar"),
        ("pausa o linkedin", "pause", "pausar"),
        ("retoma o linkedin", "resume", "retomar"),
        ("para tudo", "stop", "parar"),
        ("status", "status", "ver o status"),
        ("aprova o 12", "approve", "aprovar"),
        ("recusa o 7", "deny", "negar"),
    ],
)
def test_flag_on_actionable_intent_returns_plan_without_llm(
    tmp_path, text, expected_action, expected_fragment
):
    orchestrator = FakeOrchestrator()
    memory = MemorySpy()
    handler, telegram, llm, store, _ = build_handler(
        tmp_path, orchestrator=orchestrator, memory=memory
    )

    handler.handle_update(make_update(text))

    assert len(telegram.sent) == 1
    reply = telegram.sent[0]["text"]
    assert reply.startswith("Plano somente leitura:")
    assert expected_fragment in reply
    assert "Nada será executado sem aprovação explícita." in reply
    assert llm.calls == []
    assert orchestrator.calls == []
    assert memory.calls == []
    assert store.history(GROUP_ID) == []


@pytest.mark.parametrize(
    ("text", "question"),
    [
        ("aplica", APPLY_SCOPE_QUESTION),
        ("aplica sem limite", UNLIMITED_QUESTION),
        ("approve", APPROVE_QUESTION),
        ("nega", DENY_QUESTION),
        ("manda mensagem pro recruiter", BROWSER_MESSAGE_QUESTION),
    ],
)
def test_flag_on_clarification_asks_single_question_without_llm(tmp_path, text, question):
    orchestrator = FakeOrchestrator()
    handler, telegram, llm, store, _ = build_handler(tmp_path, orchestrator=orchestrator)

    handler.handle_update(make_update(text))

    assert [item["text"] for item in telegram.sent] == [question]
    assert question.count("?") == 1
    assert llm.calls == []
    assert orchestrator.calls == []
    assert store.history(GROUP_ID) == []


def test_flag_on_unknown_intent_falls_through_to_llm(tmp_path):
    handler, telegram, llm, store, _ = build_handler(tmp_path)

    handler.handle_update(make_update("xyz sem sentido nenhum"))

    assert len(llm.calls) == 1
    assert telegram.sent[0]["text"] == llm.text
    # Unknown text reaches the LLM path, not the intent preview.
    assert not telegram.sent[0]["text"].startswith("Plano somente leitura:")
    assert len(store.history(GROUP_ID)) == 2


def test_flag_on_command_still_bypasses_classifier(tmp_path, monkeypatch):
    def explode(_text):
        raise AssertionError("commands must not be classified")

    monkeypatch.setattr(handlers_module, "parse_intent", explode)
    handler, telegram, llm, _, _ = build_handler(tmp_path)

    handler.handle_update(make_update("/ask aplica em todas"))

    assert len(llm.calls) == 1
    assert telegram.sent[0]["text"] == llm.text


def test_flag_on_unaddressed_group_text_is_still_ignored(tmp_path):
    handler, telegram, llm, _, _ = build_handler(tmp_path, accept_plain=False)

    handler.handle_update(make_update("aplica em todas"))

    assert telegram.sent == []
    assert llm.calls == []


def test_flag_on_media_path_is_untouched(tmp_path):
    # No media adapter configured: plain text still exercises the routing gate.
    handler, telegram, llm, _, _ = build_handler(tmp_path)
    handler.handle_update(make_update("@Assistant aplica em todas"))

    assert telegram.sent[0]["text"].startswith("Plano somente leitura:")
    assert llm.calls == []


def test_personal_ops_plan_is_offline_and_deterministic():
    intent = parse_intent("aplica 2 e 4")
    first = personal_ops_plan(intent)
    second = personal_ops_plan(intent)
    assert first == second
    assert "aplicar" in first
    assert "alvos: 2, 4" in first
    assert "poucas vagas" in first


def test_personal_ops_logs_do_not_contain_message_text(tmp_path, caplog):
    handler, _, _, _, _ = build_handler(tmp_path)

    with caplog.at_level(logging.DEBUG, logger="telegram_bot"):
        handler.handle_update(make_update("aplica em todas as vagas do linkedin"))

    assert "aplica em todas" not in caplog.text
    assert "personal-ops intent action=apply" in caplog.text


def test_config_personal_ops_flag_defaults_off_and_parses():
    assert Config.from_env({}).personal_ops_enabled is False
    enabled = Config.from_env({"PERSONAL_OPS_ENABLED": "1"})
    assert enabled.personal_ops_enabled is True
    assert "personal_ops" in enabled.safe_summary()
