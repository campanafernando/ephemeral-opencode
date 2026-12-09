from __future__ import annotations

import threading
import time

from app import main, next_offset, run_loop
from health import HealthState

from .helpers import GROUP_ID, TOKEN, USER_ID


def test_next_offset_empty_and_invalid():
    assert next_offset([]) is None
    assert next_offset([], 10) == 10
    assert next_offset([{"update_id": "x"}], 4) == 4


def test_next_offset_uses_highest_and_never_goes_back():
    updates = [{"update_id": 3}, {"update_id": 9}, {"update_id": 5}]
    assert next_offset(updates) == 10
    assert next_offset(updates, 4) == 10
    assert next_offset(updates, 20) == 20


def test_health_ready_lifecycle():
    state = HealthState()
    assert state.ready() is False
    state.last_poll_ok_at = time.time()
    state.polling = True
    assert state.ready() is True
    state.fatal = "telegram_auth"
    assert state.ready() is False
    body = state.safe_body()
    assert body["service"] == "telegram-bot"
    assert body["ok"] is False
    assert "token" not in body


def test_main_check_without_network(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_GROUP_ID", GROUP_ID)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", str(USER_ID))
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key")
    assert main(["--check"]) == 0


def test_main_dry_run_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_GROUP_ID", GROUP_ID)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", str(USER_ID))
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key")
    monkeypatch.setenv("BOT_DRY_RUN", "1")
    assert main([]) == 0


def test_main_invalid_config(monkeypatch):
    for name in (
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_GROUP_ID",
        "TELEGRAM_ALLOWED_USER_IDS",
        "OPENCODE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    assert main(["--check"]) == 2


class _PollingTelegram:
    def __init__(self, updates, stop):
        self.updates = updates
        self.stop = stop
        self.calls = 0

    def get_updates(self, offset):
        self.calls += 1
        if self.calls > 1:
            self.stop.set()
            return []
        return self.updates


class _LoopStore:
    def __init__(self):
        self.saved = []

    def get_offset(self):
        return 5

    def set_offset(self, offset):
        self.saved.append(offset)


class _LoopHandler:
    def __init__(self, stop):
        self.stop = stop
        self.handled = []

    def handle_update(self, update):
        self.handled.append(update["update_id"])
        self.stop.set()  # one update is enough for this loop test


def test_run_loop_processes_update_and_persists_offset():
    stop = threading.Event()
    handler = _LoopHandler(stop)
    telegram = _PollingTelegram([{"update_id": 7, "message": {}}], stop)
    store = _LoopStore()
    state = HealthState()
    reason = run_loop(
        handler=handler,
        telegram=telegram,
        store=store,
        state=state,
        stop=stop,
    )
    assert reason == "stopped"
    assert handler.handled == [7]
    assert store.saved == [8]
    assert state.last_poll_ok_at > 0


def test_run_loop_stops_on_auth_error():
    stop = threading.Event()
    state = HealthState()

    class AuthTelegram:
        def get_updates(self, offset):
            from telegram import TelegramError

            raise TelegramError("auth", status_code=401)

    reason = run_loop(
        handler=_LoopHandler(stop),
        telegram=AuthTelegram(),
        store=_LoopStore(),
        state=state,
        stop=stop,
    )
    assert reason == "telegram_auth"
    assert state.fatal == "telegram_auth"
