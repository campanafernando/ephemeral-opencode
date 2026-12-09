from __future__ import annotations

import importlib.util
from contextlib import contextmanager
from datetime import datetime

import pytest

from config import Config
from pg_store import PgHistoryStore, close_pool, get_pool
from store import chat_key

from .helpers import GROUP_ID, TOKEN, USER_ID

PG_URL = "postgresql://user:secretpass@example.test:5432/bots"


def base_env(**overrides):
    env = {
        "TELEGRAM_BOT_TOKEN": TOKEN,
        "TELEGRAM_GROUP_ID": GROUP_ID,
        "TELEGRAM_ALLOWED_USER_IDS": f"{USER_ID}, 222222222",
        "OPENCODE_API_KEY": "test-api-key-not-real",
    }
    env.update(overrides)
    return env


class Clock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeCursor:
    def __init__(self, pool: "FakePool") -> None:
        self.pool = pool
        self._rows: list = []
        self.rowcount = pool.rowcount

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params=None) -> None:
        self.pool.calls.append((sql, tuple(params or ())))
        self._rows = self.pool.queue.pop(0) if self.pool.queue else []
        self.rowcount = self.pool.rowcount

    def executemany(self, sql: str, seq) -> None:
        for params in seq:
            self.pool.calls.append((sql, tuple(params or ())))
        self._rows = self.pool.queue.pop(0) if self.pool.queue else []
        self.rowcount = self.pool.rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    def __init__(self, pool: "FakePool") -> None:
        self.pool = pool

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.pool)

    @contextmanager
    def transaction(self):
        yield


class FakePool:
    def __init__(self, queue=None, rowcount: int = 1) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.queue = list(queue or [])
        self.rowcount = rowcount
        self.close_calls = 0

    @contextmanager
    def connection(self):
        yield FakeConn(self)

    def close(self) -> None:
        self.close_calls += 1


def make_store(pool: FakePool, slug: str = "infra", **kw) -> PgHistoryStore:
    kw.setdefault("clock", Clock())
    kw.setdefault("ensure_schema", False)
    return PgHistoryStore(pool, slug, **kw)


def assert_slug_scoped(calls) -> None:
    for sql, params in calls:
        assert "?" not in sql, sql
        assert "%s" in sql, sql
        assert (
            "bot_slug = %s" in sql
            or "m.bot_slug = %s" in sql
            or "(bot_slug," in sql  # INSERT ... (bot_slug, ...) VALUES (%s, ...)
        ), sql


# -- config ------------------------------------------------------------------ #


def test_config_sqlite_fallback_when_database_url_absent():
    cfg = Config.from_env(base_env())
    assert cfg.database_url == ""
    assert cfg.db_path == "/data/telegram-bot.sqlite3"
    assert cfg.validate() == []
    summary = cfg.safe_summary()
    assert summary["pg_enabled"] is False
    assert summary["pg_pool_min"] == 1
    assert summary["pg_pool_max"] == 3
    assert PG_URL not in repr(cfg)


def test_config_pg_mode_valid_and_url_never_summarised():
    cfg = Config.from_env(base_env(DATABASE_URL=PG_URL, BOT_SLUG="infra"))
    assert cfg.validate() == []
    assert cfg.bot_slug == "infra"
    assert cfg.bot_slug_explicit is True
    summary = cfg.safe_summary()
    assert summary["pg_enabled"] is True
    assert summary["bot_slug"] == "infra"
    assert PG_URL not in str(summary)
    assert "secretpass" not in str(summary)
    assert PG_URL not in repr(cfg)
    assert "secretpass" not in repr(cfg)


def test_config_bot_slug_required_in_pg_mode():
    cfg = Config.from_env(base_env(DATABASE_URL=PG_URL))
    assert "BOT_SLUG" in cfg.validate()
    assert PG_URL not in " ".join(cfg.validate())


@pytest.mark.parametrize("url", ["mysql://host/db", "host/db", "http://host/db"])
def test_config_bad_database_url_scheme(url):
    cfg = Config.from_env(base_env(DATABASE_URL=url, BOT_SLUG="infra"))
    assert "DATABASE_URL" in cfg.validate()


def test_config_invalid_bot_slug_rejected():
    cfg = Config.from_env(base_env(DATABASE_URL=PG_URL, BOT_SLUG="Bad Slug!"))
    assert cfg.bot_slug == "bad slug!"
    assert "BOT_SLUG" in cfg.validate()


def test_config_pool_clamps():
    cfg = Config.from_env(
        base_env(DATABASE_URL=PG_URL, BOT_SLUG="infra", PG_POOL_MIN="-5", PG_POOL_MAX="999")
    )
    assert cfg.pg_pool_min == 0
    assert cfg.pg_pool_max == 20
    cfg2 = Config.from_env(
        base_env(DATABASE_URL=PG_URL, BOT_SLUG="infra", PG_POOL_MIN="9", PG_POOL_MAX="2")
    )
    assert cfg2.pg_pool_min == 9
    assert cfg2.pg_pool_max == 9


def test_config_bot_slug_precedence_and_lowercase():
    cfg = Config.from_env(
        base_env(BOT_SLUG="META", BOT_FRONT="finance", BOT_DOMAIN="loja")
    )
    assert cfg.bot_slug == "meta"
    assert Config.from_env(base_env(BOT_FRONT="Finance")).bot_slug == "finance"
    assert Config.from_env(base_env(BOT_DOMAIN="Loja")).bot_slug == "loja"
    assert Config.from_env(base_env()).bot_slug == ""


# -- PgHistoryStore ---------------------------------------------------------- #


def test_pg_history_requires_bot_slug():
    with pytest.raises(ValueError):
        make_store(FakePool(), slug="")
    with pytest.raises(ValueError):
        make_store(FakePool(), slug="   ")


def test_pg_history_ensure_schema_registers_bot():
    pool = FakePool()
    PgHistoryStore(pool, "infra", clock=Clock())
    sqls = [sql for sql, _ in pool.calls]
    assert any("CREATE TABLE IF NOT EXISTS bots" in s for s in sqls)
    assert any("CREATE TABLE IF NOT EXISTS bot_messages" in s for s in sqls)
    assert any("bot_poll_offsets" in s for s in sqls)
    assert "INSERT INTO bots" in sqls[-1]
    assert pool.calls[-1][1][0] == "infra"


def test_pg_append_turn_slug_scoped_cleaned_and_prunes():
    pool = FakePool()
    store = make_store(pool, max_messages=4)
    store.append_turn(GROUP_ID, "  pergunta\x00  ", "resposta")
    # 2 inserts + bounded TTL delete + per-chat cap delete
    assert len(pool.calls) == 4
    assert_slug_scoped(pool.calls)
    inserts = [c for c in pool.calls if c[0].startswith("INSERT INTO bot_messages")]
    assert len(inserts) == 2
    key = chat_key(GROUP_ID)
    assert GROUP_ID not in str(inserts[0][1])
    assert inserts[0][1] == ("infra", key, "user", "pergunta", inserts[0][1][4])
    assert isinstance(inserts[0][1][4], datetime)
    assert inserts[1][1][:4] == ("infra", key, "assistant", "resposta")
    cap_sql, cap_params = pool.calls[-1]
    assert "ORDER BY id DESC LIMIT 1 OFFSET %s" in cap_sql
    assert cap_params == ("infra", key, "infra", key, 3)


def test_pg_history_reverses_newest_first_and_scopes():
    rows = [
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u1"},
    ]
    pool = FakePool(queue=[rows])
    store = make_store(pool, max_messages=20)
    history = store.history(GROUP_ID)
    assert [h["content"] for h in history] == ["u1", "a1", "u2", "a2"]
    assert [h["role"] for h in history] == ["user", "assistant", "user", "assistant"]
    sql, params = pool.calls[0]
    assert_slug_scoped(pool.calls)
    assert "ORDER BY id DESC LIMIT %s" in sql
    assert params[0] == "infra"
    assert params[1] == chat_key(GROUP_ID)
    assert isinstance(params[2], datetime)  # TTL cutoff converted to timestamptz
    assert params[3] == 20


def test_pg_history_char_budget_keeps_newest():
    rows = [{"role": "assistant", "content": "d" * 100},
            {"role": "user", "content": "c" * 100},
            {"role": "assistant", "content": "b" * 100},
            {"role": "user", "content": "a" * 100}]
    pool = FakePool(queue=[rows])
    store = make_store(pool, max_total_chars=250)
    history = store.history(GROUP_ID)
    assert sum(len(h["content"]) for h in history) <= 250
    assert history[-1]["content"] == "d" * 100
    assert [h["content"][0] for h in history] == ["c", "d"]


def test_pg_clear_and_stats_are_slug_scoped():
    # first execute (clear) consumes the leading empty result; stats reads the next
    pool = FakePool(queue=[[], [{"messages": 2, "chats": 1}]])
    store = make_store(pool)
    store.clear(GROUP_ID)
    assert store.stats() == {"messages": 2, "chats": 1}
    assert_slug_scoped(pool.calls)
    assert pool.calls[0][0].startswith("DELETE FROM bot_messages")
    assert pool.calls[0][1] == ("infra", chat_key(GROUP_ID))
    assert pool.calls[1][1] == ("infra",)


def test_pg_offset_round_trip_sql():
    pool = FakePool(queue=[[{"offset": 43}], []])
    store = make_store(pool)
    assert store.get_offset() == 43
    store.set_offset(44)
    get_sql, get_params = pool.calls[0]
    assert '"offset"' in get_sql and "bot_slug = %s" in get_sql
    assert get_params == ("infra",)
    set_sql, set_params = pool.calls[1]
    assert "INSERT INTO bot_poll_offsets" in set_sql
    assert 'ON CONFLICT (bot_slug) DO UPDATE SET "offset" = EXCLUDED."offset"' in set_sql
    assert set_params == ("infra", 44)
    assert_slug_scoped(pool.calls)
    # No row -> None (fresh start)
    assert make_store(FakePool(queue=[[]])).get_offset() is None


def test_pg_slug_isolation_same_chat_key():
    pool = FakePool()
    make_store(pool, slug="infra").append_turn(GROUP_ID, "u", "a")
    make_store(pool, slug="meta").append_turn(GROUP_ID, "u", "a")
    inserts = [p for sql, p in pool.calls if sql.startswith("INSERT INTO bot_messages")]
    assert [p[0] for p in inserts] == ["infra", "infra", "meta", "meta"]
    assert len({p[1] for p in inserts}) == 1  # same chat_key, different slug


def test_pg_close_does_not_close_shared_pool():
    pool = FakePool()
    store = make_store(pool)
    store.close()
    assert pool.close_calls == 0
    with pytest.raises(RuntimeError):
        store.history(GROUP_ID)
    with pytest.raises(RuntimeError):
        store.append_turn(GROUP_ID, "u", "a")
    store.close()  # idempotent
    assert pool.close_calls == 0


# -- shared pool ------------------------------------------------------------- #


def test_get_pool_singleton_via_injected_factory():
    close_pool()
    created: list[FakePool] = []

    def factory(url, min_size, max_size):
        pool = FakePool()
        created.append(pool)
        return pool

    try:
        p1 = get_pool(PG_URL, 1, 3, pool_factory=factory)
        p2 = get_pool(PG_URL, 1, 3, pool_factory=factory)
        assert p1 is p2
        assert len(created) == 1
        with pytest.raises(RuntimeError):
            get_pool("postgresql://other.test/db", 1, 3, pool_factory=factory)
        assert len(created) == 1
    finally:
        close_pool()
    assert p1.close_calls == 1
    close_pool()  # second close is a no-op
    assert p1.close_calls == 1
    p3 = get_pool(PG_URL, 1, 3, pool_factory=factory)
    assert p3 is not p1
    assert len(created) == 2
    close_pool()


def test_get_pool_without_psycopg_raises_without_leaking_url():
    if importlib.util.find_spec("psycopg") is not None:
        pytest.skip("psycopg installed; lazy-import failure path not applicable")
    close_pool()
    with pytest.raises(RuntimeError) as excinfo:
        get_pool(PG_URL, 1, 3)
    assert "psycopg" in str(excinfo.value)
    assert "secretpass" not in str(excinfo.value)
    close_pool()


# -- PgMemoryStore ----------------------------------------------------------- #

from datetime import timezone as _tz  # noqa: E402


def _mem_row(**over):
    base = {
        "id": 7,
        "chat_key": chat_key(GROUP_ID),
        "kind": "fact",
        "key": "cor",
        "value": "azul",
        "tags": ["cor"],
        "source": "user",
        "confidence": 0.9,
        "created_at": datetime.fromtimestamp(1_700_000_000, tz=_tz.utc),
        "updated_at": datetime.fromtimestamp(1_700_000_000, tz=_tz.utc),
        "expires_at": None,
        "last_used_at": None,
    }
    base.update(over)
    return base


def _make_memory(pool, slug="infra", **kw):
    from pg_memory import PgMemoryStore

    kw.setdefault("clock", Clock())
    kw.setdefault("ensure_schema", False)
    return PgMemoryStore(pool, slug, **kw)


def test_pg_memory_remember_upsert_returning_and_prune():
    # queue: RETURNING row, prune-expired delete (no fetch), prune id list
    pool = FakePool(queue=[[_mem_row()], [], [{"id": 7}]])
    store = _make_memory(pool, max_items=5)
    item = store.remember(GROUP_ID, "fact", "cor", "azul", tags=("cor",))
    assert item.id == 7
    assert item.key == "cor"
    assert item.tags == ("cor",)
    assert item.created_at == 1_700_000_000.0
    sql, params = pool.calls[0]
    assert "INSERT INTO bot_memories" in sql
    assert 'ON CONFLICT (bot_slug, chat_key, kind, "key") DO UPDATE SET' in sql
    assert "RETURNING" in sql
    assert "?" not in sql
    assert params[0] == "infra"
    assert params[1] == chat_key(GROUP_ID)
    assert params[2] == "fact"
    assert params[3] == "cor"
    assert isinstance(params[8], datetime)  # created_at epoch -> timestamptz
    # prune scoped by slug too
    assert all("bot_slug = %s" in s or "(bot_slug," in s for s, _ in pool.calls)


def test_pg_memory_remember_rejects_sensitive_before_db():
    pool = FakePool()
    store = _make_memory(pool)
    with pytest.raises(ValueError):
        store.remember(GROUP_ID, "fact", "api_key", "valor qualquer")
    with pytest.raises(ValueError):
        store.remember(GROUP_ID, "fact", "segredo", "token = abc123456789")
    assert pool.calls == []


def test_pg_memory_search_scores_and_forget_scoped():
    older = _mem_row(id=1, key="cor_favorita", value="azul royal",
                     updated_at=datetime.fromtimestamp(1_699_999_000, tz=_tz.utc))
    newer = _mem_row(id=2, kind="project", key="projeto", value="azul dashboard",
                     updated_at=datetime.fromtimestamp(1_700_000_500, tz=_tz.utc))
    pool = FakePool(queue=[[older, newer]], rowcount=3)
    store = _make_memory(pool)
    results = store.search(GROUP_ID, "azul")
    assert [r.id for r in results] == [2, 1]  # equal score -> updated_at desc
    sql, params = pool.calls[0]
    assert "bot_slug = %s" in sql and "chat_key = %s" in sql
    assert params[0] == "infra" and isinstance(params[2], datetime)

    removed = store.forget(GROUP_ID, key="cor")
    assert removed == 3
    fsql, fparams = pool.calls[1]
    assert fsql.startswith("DELETE FROM bot_memories")
    assert '"key" = %s' in fsql
    assert fparams == ("infra", chat_key(GROUP_ID), "cor")


def test_pg_memory_list_context_and_stats():
    row = _mem_row(tags='["cor"]')  # JSON-text tags also accepted
    pool = FakePool(queue=[
        [row],                                   # list
        [{"summary": "resumo curto"}],           # latest_summary (context)
        [row],                                   # search (context)
        [],                                      # _mark_used update
        [{"items": 1, "kinds": 1}],              # stats x3
        [{"total": 0}],
        [{"total": 1}],
    ])
    store = _make_memory(pool)
    items = store.list(GROUP_ID)
    assert [i.key for i in items] == ["cor"]
    assert items[0].tags == ("cor",)
    text = store.context(GROUP_ID, "azul")
    assert text.startswith("<memory>")
    assert "resumo: resumo curto" in text
    assert "- fact: cor = azul | tags: cor" in text
    assert store.stats(GROUP_ID) == {"items": 1, "kinds": 1, "expired": 0, "summaries": 1}
    assert all("?" not in s for s, _ in pool.calls)
    assert all("bot_slug = %s" in s or "(bot_slug," in s for s, _ in pool.calls)


def test_pg_memory_close_does_not_close_pool_and_requires_slug():
    pool = FakePool()
    with pytest.raises(ValueError):
        _make_memory(pool, slug="")
    store = _make_memory(pool)
    store.close()
    assert pool.close_calls == 0
    with pytest.raises(RuntimeError):
        store.list(GROUP_ID)
