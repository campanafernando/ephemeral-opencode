"""Stress tests for long pending-question keys in durable memory.

The apply flow stores an explicit operator answer under the normalized question
label.  Questions can share a long prefix (or exceed the key cap), so distinct
questions must never collapse into one row.
"""

from __future__ import annotations

from memory import MAX_KEY_CHARS, MemoryStore

from .helpers import GROUP_ID

CHAT = GROUP_ID


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_store(tmp_path) -> MemoryStore:
    return MemoryStore(tmp_path / "memory.db", clock=Clock())


def _long_question(suffix: str) -> str:
    prefix = "Have you built and deployed n8n workflows involving APIs, webhooks, conditional logic, and error handling"
    padding = "x" * 140
    return f"{prefix} {padding} {suffix}?"


def test_long_shared_prefix_question_keys_do_not_collide(tmp_path):
    store = make_store(tmp_path)
    first = _long_question("alpha")
    second = _long_question("beta")

    store.remember(CHAT, "fact", first, "Yes", tags=("operator_answer",))
    store.remember(CHAT, "fact", second, "No", tags=("operator_answer",))

    items = store.list(CHAT, limit=10)
    values = {item.value for item in items}
    keys = {item.key for item in items}
    assert values == {"Yes", "No"}
    assert len(keys) == 2
    assert all(len(key) <= MAX_KEY_CHARS for key in keys)
    store.close()


def test_long_question_key_is_deterministic_and_updates_in_place(tmp_path):
    store = make_store(tmp_path)
    question = _long_question("gamma")

    first = store.remember(CHAT, "fact", question, "Yes")
    second = store.remember(CHAT, "fact", question, "No")

    items = store.list(CHAT, limit=10)
    assert len(items) == 1
    assert items[0].id == first.id == second.id
    assert items[0].value == "No"
    assert items[0].key == first.key
    store.close()


def test_short_keys_are_unchanged(tmp_path):
    store = make_store(tmp_path)
    item = store.remember(CHAT, "fact", "years_python", "9")
    assert item.key == "years_python"
    store.close()


def test_unicode_pending_answer_roundtrip_and_forget(tmp_path):
    store = make_store(tmp_path)
    question = "Você já trabalhou com integrações e webhooks em produção?"
    item = store.remember(CHAT, "fact", question, "Sim", tags=("operator_answer",))
    assert "integrac" in item.key

    removed = store.forget(CHAT, key=question)
    assert removed == 1
    assert store.list(CHAT, limit=10) == []
    store.close()


def test_pending_answer_is_isolated_per_chat(tmp_path):
    store = make_store(tmp_path)
    question = _long_question("delta")
    store.remember(CHAT, "fact", question, "Yes")
    store.remember("-1009999999999", "fact", question, "No")

    assert [item.value for item in store.list(CHAT, limit=10)] == ["Yes"]
    assert [item.value for item in store.list("-1009999999999", limit=10)] == ["No"]
    store.close()
