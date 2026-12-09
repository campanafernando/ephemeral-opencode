from __future__ import annotations

import sqlite3

import pytest

from store import HistoryStore, chat_key

from .helpers import GROUP_ID


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_append_and_history_order(tmp_path):
    store = HistoryStore(tmp_path / "history.db", clock=Clock())
    store.append_turn(GROUP_ID, "pergunta 1", "resposta 1")
    store.append_turn(GROUP_ID, "pergunta 2", "resposta 2")
    history = store.history(GROUP_ID)
    assert [item["role"] for item in history] == ["user", "assistant", "user", "assistant"]
    assert history[-1]["content"] == "resposta 2"
    store.close()


def test_raw_chat_id_is_not_stored(tmp_path):
    path = tmp_path / "history.db"
    store = HistoryStore(path, clock=Clock())
    store.append_turn(GROUP_ID, "x", "y")
    store.close()
    raw = path.read_bytes()
    assert GROUP_ID.encode() not in raw


def test_retention_by_message_count(tmp_path):
    store = HistoryStore(tmp_path / "history.db", max_messages=4, clock=Clock())
    for index in range(4):
        store.append_turn(GROUP_ID, f"u{index}", f"a{index}")
    history = store.history(GROUP_ID)
    assert len(history) == 4
    assert history[0]["content"] == "u2"
    assert history[-1]["content"] == "a3"
    store.close()


def test_retention_by_ttl(tmp_path):
    clock = Clock()
    store = HistoryStore(tmp_path / "history.db", ttl_seconds=60, clock=clock)
    store.append_turn(GROUP_ID, "antiga", "antiga")
    clock.now += 61
    assert store.history(GROUP_ID) == []
    store.append_turn(GROUP_ID, "nova", "nova")
    assert len(store.history(GROUP_ID)) == 2
    store.close()


def test_history_char_budget_keeps_newest(tmp_path):
    store = HistoryStore(
        tmp_path / "history.db",
        max_messages=20,
        max_total_chars=250,
        clock=Clock(),
    )
    store.append_turn(GROUP_ID, "a" * 100, "b" * 100)
    store.append_turn(GROUP_ID, "c" * 100, "d" * 100)
    history = store.history(GROUP_ID)
    assert sum(len(item["content"]) for item in history) <= 250
    assert history[-1]["content"] == "d" * 100
    store.close()


def test_content_is_capped_and_nul_removed(tmp_path):
    store = HistoryStore(tmp_path / "history.db", max_content_chars=64, clock=Clock())
    store.append_turn(GROUP_ID, "a\x00" + "x" * 100, "ok")
    history = store.history(GROUP_ID)
    assert "\x00" not in history[0]["content"]
    assert len(history[0]["content"]) <= 64
    store.close()


def test_clear_and_offset(tmp_path):
    store = HistoryStore(tmp_path / "history.db", clock=Clock())
    store.append_turn(GROUP_ID, "x", "y")
    store.clear(GROUP_ID)
    assert store.history(GROUP_ID) == []
    assert store.get_offset() is None
    store.set_offset(42)
    assert store.get_offset() == 42
    store.set_offset(43)
    assert store.get_offset() == 43
    store.close()


def test_closed_store_raises(tmp_path):
    store = HistoryStore(tmp_path / "history.db", clock=Clock())
    store.close()
    with pytest.raises(RuntimeError):
        store.history(GROUP_ID)


def test_database_permissions(tmp_path):
    path = tmp_path / "history.db"
    store = HistoryStore(path, clock=Clock())
    store.close()
    assert (path.stat().st_mode & 0o777) == 0o600


def test_stats_counts_without_content(tmp_path):
    store = HistoryStore(tmp_path / "history.db", clock=Clock())
    store.append_turn(GROUP_ID, "x", "y")
    assert store.stats() == {"messages": 2, "chats": 1}
    store.close()


def test_schema_is_sane(tmp_path):
    path = tmp_path / "history.db"
    store = HistoryStore(path, clock=Clock())
    store.close()
    conn = sqlite3.connect(path)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"messages", "meta"} <= tables
