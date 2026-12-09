from __future__ import annotations

from dataclasses import replace

import pytest

import app
import pg_store
from app import _build_runtime, _close_pg_pool, resolve_front
from config import Config
from memory import MemoryStore
from pg_memory import PgMemoryStore
from pg_store import PgHistoryStore
from store import HistoryStore

from .helpers import GROUP_ID, TOKEN, USER_ID, make_config
from .test_pg_store import PG_URL, FakePool


@pytest.fixture(autouse=True)
def _reset_pool():
    yield
    _close_pg_pool()
    pg_store.close_pool()


def _close_all(runtime) -> None:
    for component in runtime:
        close = getattr(component, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def _pg_config(tmp_path, **overrides):
    cfg = make_config(db_path=str(tmp_path / "bot.db"))
    return replace(
        cfg,
        database_url=PG_URL,
        bot_slug="infra",
        memory_enabled=True,
        **overrides,
    )


def test_build_runtime_uses_one_shared_pg_pool(tmp_path, monkeypatch):
    fake = FakePool()
    calls: list[tuple] = []

    def fake_get_pool(url, min_size, max_size):
        calls.append((url, min_size, max_size))
        return fake

    monkeypatch.setattr(pg_store, "get_pool", fake_get_pool)
    runtime = _build_runtime(_pg_config(tmp_path))
    try:
        assert len(runtime) == 13  # return arity unchanged
        store, memory = runtime[0], runtime[4]
        assert isinstance(store, PgHistoryStore)
        assert isinstance(memory, PgMemoryStore)
        assert store.pool is fake and memory.pool is fake
        assert calls == [(PG_URL, 1, 3)]
        assert any(sql.strip() == "SELECT 1" for sql, _ in fake.calls)  # boot ping
    finally:
        _close_all(runtime)
    # Store close() must not close the shared pool; app closes it once.
    assert fake.close_calls == 0
    _close_pg_pool()
    assert fake.close_calls == 1
    _close_pg_pool()
    assert fake.close_calls == 1


def test_build_runtime_sqlite_fallback_without_database_url(tmp_path, monkeypatch):
    def forbidden_get_pool(*_args):  # pragma: no cover - must not be called
        raise AssertionError("get_pool called without DATABASE_URL")

    monkeypatch.setattr(pg_store, "get_pool", forbidden_get_pool)
    cfg = replace(make_config(db_path=str(tmp_path / "bot.db")), memory_enabled=True)
    runtime = _build_runtime(cfg)
    try:
        assert isinstance(runtime[0], HistoryStore)
        assert isinstance(runtime[4], MemoryStore)
    finally:
        _close_all(runtime)


def test_pg_ping_failure_is_fatal_and_pool_closed_once(tmp_path, monkeypatch):
    fake = FakePool()
    monkeypatch.setattr(pg_store, "get_pool", lambda *_a: fake)

    def dead_ping(self):
        raise RuntimeError("pg down")

    monkeypatch.setattr(PgHistoryStore, "ping", dead_ping)
    with pytest.raises(RuntimeError, match="pg down"):
        _build_runtime(_pg_config(tmp_path))
    assert fake.close_calls == 1
    assert app._pg_pool is None


def test_pg_memory_failure_is_best_effort(tmp_path, monkeypatch, caplog):
    fake = FakePool()
    monkeypatch.setattr(pg_store, "get_pool", lambda *_a: fake)

    def broken_memory(*_args, **_kwargs):
        raise RuntimeError("memory pg down")

    monkeypatch.setattr("pg_memory.PgMemoryStore", broken_memory)
    runtime = _build_runtime(_pg_config(tmp_path))
    try:
        assert isinstance(runtime[0], PgHistoryStore)
        assert runtime[4] is None
        assert "memory initialization failed" in caplog.text
    finally:
        _close_all(runtime)
        _close_pg_pool()


def test_main_shutdown_closes_pool_once_after_components(monkeypatch, tmp_path):
    fake = FakePool()
    monkeypatch.setattr(pg_store, "get_pool", lambda *_a: fake)
    monkeypatch.setattr(app.TelegramClient, "get_me", lambda self: "testbot")
    captured: dict = {}

    def fake_run_loop(**kwargs):
        captured.update(kwargs)
        return "stopped"

    monkeypatch.setattr(app, "run_loop", fake_run_loop)
    env = {
        "TELEGRAM_BOT_TOKEN": TOKEN,
        "TELEGRAM_GROUP_ID": GROUP_ID,
        "TELEGRAM_ALLOWED_USER_IDS": str(USER_ID),
        "OPENCODE_API_KEY": "test-api-key-not-real",
        "DATABASE_URL": PG_URL,
        "BOT_SLUG": "infra",
        "TELEGRAM_DB_PATH": str(tmp_path / "bot.db"),
        "BOT_MEMORY_ENABLED": "1",
        "HEALTH_PORT": "0",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    for name in ("BOT_DRY_RUN", "BOT_FRONT", "BOT_DOMAIN"):
        monkeypatch.delenv(name, raising=False)

    assert app.main([]) == 0
    store = captured["store"]
    memory = captured["handler"]._memory
    assert isinstance(store, PgHistoryStore) and isinstance(memory, PgMemoryStore)
    assert store._closed and memory._closed  # components closed first
    assert fake.close_calls == 1  # then the shared pool, exactly once


# -- resolve_front bot_slug ---------------------------------------------------- #


class FakeFrontsGateway:
    def __init__(self, fronts=None):
        self._fronts = list(fronts or [])

    def fronts(self):
        return [dict(item) for item in self._fronts]


def _base_env(**overrides):
    env = {
        "TELEGRAM_BOT_TOKEN": TOKEN,
        "TELEGRAM_GROUP_ID": GROUP_ID,
        "TELEGRAM_ALLOWED_USER_IDS": str(USER_ID),
        "OPENCODE_API_KEY": "test-api-key-not-real",
    }
    env.update(overrides)
    return env


def test_resolve_front_fills_bot_slug_from_front():
    # Manual config: front present but no BOT_SLUG/front-env/domain slug.
    cfg = replace(make_config(), front="meta")
    assert cfg.bot_slug == ""
    resolved = resolve_front(cfg, gateway=FakeFrontsGateway())
    assert resolved.bot_slug == "meta"


def test_resolve_front_bot_slug_from_front_env():
    cfg = Config.from_env(_base_env(BOT_FRONT="finance"))
    assert resolve_front(cfg, gateway=FakeFrontsGateway()).bot_slug == "finance"


def test_resolve_front_explicit_bot_slug_wins_over_front():
    cfg = Config.from_env(_base_env(BOT_SLUG="custombot", BOT_FRONT="meta"))
    resolved = resolve_front(cfg, gateway=FakeFrontsGateway())
    assert resolved.bot_slug == "custombot"


def test_resolve_front_explicit_domain_blocks_fill():
    cfg = replace(
        make_config(), front="meta", domain="loja", domain_explicit=True, bot_slug=""
    )
    resolved = resolve_front(cfg, gateway=FakeFrontsGateway())
    assert resolved.bot_slug == ""
    assert resolved.domain == "loja"
