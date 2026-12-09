from __future__ import annotations

import sqlite3
from datetime import datetime

from memory import SCHEMA as MEMORY_SCHEMA
from migrate_to_pg import main as migrate_main
from migrate_to_pg import migrate
from store import SCHEMA as HISTORY_SCHEMA
from store import chat_key

from .helpers import GROUP_ID

SECRET_BODY = "conteudo-secreto-migracao"


class FakeSink:
    """Records statements; assigns fresh ids per RETURNING insert."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self._next = {"bot_messages": 101, "bot_memories": 201, "bot_memory_summaries": 301}

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params or ())))
        for table, start in self._next.items():
            if f"INSERT INTO {table}" in sql and "RETURNING id" in sql:
                new_id = self._next[table]
                self._next[table] += 1
                return [{"id": new_id}]
        return []


def make_sqlite(tmp_path, *, with_memory: bool = True):
    path = tmp_path / "bot.sqlite3"
    conn = sqlite3.connect(str(path))
    conn.executescript(HISTORY_SCHEMA)
    if with_memory:
        conn.executescript(MEMORY_SCHEMA)
    key = chat_key(GROUP_ID)
    conn.execute(
        "INSERT INTO messages (id, chat_key, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
        (11, key, "user", SECRET_BODY, 1_700_000_000.0),
    )
    conn.execute(
        "INSERT INTO messages (id, chat_key, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
        (12, key, "assistant", "resposta", 1_700_000_000.0),
    )
    conn.execute("INSERT INTO meta (key, value) VALUES ('update_offset', '12345')")
    if with_memory:
        conn.execute(
            "INSERT INTO memories (id, chat_key, kind, \"key\", value, tags, source, "
            "confidence, created_at, updated_at, expires_at, last_used_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (21, key, "fact", "cor", "azul", '["cor"]', "user", 0.9,
             1_700_000_000.0, 1_700_000_100.0, None, None),
        )
        conn.execute(
            "INSERT INTO memory_summaries (id, chat_key, summary, covers_until_id, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (31, key, "resumo um", 11, 1_700_000_200.0),
        )
        conn.execute(
            "INSERT INTO memory_summaries (id, chat_key, summary, covers_until_id, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (32, key, "resumo dois", 999, 1_700_000_300.0),
        )
    conn.commit()
    conn.close()
    return path


def test_migrate_dry_run_makes_zero_sink_calls(tmp_path):
    fake = FakeSink()
    result = migrate(make_sqlite(tmp_path), "infra", sink=fake, apply=False)
    assert fake.calls == []
    assert result == {
        "applied": False,
        "bot_slug": "infra",
        "memories": 1,
        "messages": 2,
        "offset": 12345,
        "summaries": 2,
    }


def test_migrate_apply_remaps_summary_covers_and_conflicts(tmp_path):
    fake = FakeSink()
    result = migrate(make_sqlite(tmp_path), "infra", sink=fake, apply=True)
    assert result["applied"] is True
    assert result["inserted_messages"] == 2
    assert result["message_id_map_size"] == 2

    inserts = [(sql, params) for sql, params in fake.calls if sql.startswith("INSERT")]
    assert all("ON CONFLICT" in sql and "DO NOTHING" in sql for sql, _ in inserts)
    assert "?" not in " ".join(sql for sql, _ in inserts)

    messages = [p for s, p in inserts if s.startswith("INSERT INTO bot_messages")]
    assert messages[0][:4] == ("infra", chat_key(GROUP_ID), "user", SECRET_BODY)
    assert isinstance(messages[0][4], datetime)

    memories = [p for s, p in inserts if s.startswith("INSERT INTO bot_memories")]
    assert memories[0][0] == "infra" and memories[0][3] == "cor"
    assert "cor" in str(memories[0][5])

    summaries = [p for s, p in inserts if s.startswith("INSERT INTO bot_memory_summaries")]
    assert summaries[0][3] == 101  # old message 11 -> first new id
    assert summaries[1][3] is None  # old 999 unmapped -> NULL

    offsets = [p for s, p in inserts if s.startswith("INSERT INTO bot_poll_offsets")]
    assert offsets == [("infra", 12345)]


def test_migrate_dry_run_without_memory_tables(tmp_path):
    result = migrate(make_sqlite(tmp_path, with_memory=False), "infra", apply=False)
    assert result["messages"] == 2
    assert result["memories"] == 0 and result["summaries"] == 0
    assert result["offset"] == 12345


def test_migrate_cli_dry_run_counts_only_no_content(tmp_path, capsys):
    path = make_sqlite(tmp_path)
    assert migrate_main(["--sqlite", str(path), "--bot-slug", "infra"]) == 0
    out = capsys.readouterr().out
    assert '"messages": 2' in out
    assert SECRET_BODY not in out
