"""Provider factory, WAHA adapter, redaction and observability integration."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

import clocks
import observability as obs
from core.redact import redact
from notifications import (
    NullNotificationProvider,
    TelegramConfig,
    TelegramNotificationProvider,
    WahaNotificationProvider,
    build_provider,
    log_provider_startup,
    notifications_enabled,
    provider_status,
    select_provider_name,
)
from notifications.telegram import MAX_MESSAGE_LENGTH
from tests.observability_fakes import (
    FAKE_GROUP,
    SYNTHETIC_PHONE,
    TEST_API_KEY,
    FakeQueue,
    FakeRedis,
    FakeWahaClient,
)

FAKE_TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
FAKE_CHAT_ID = "-1001234567890"
NOW = datetime(2026, 12, 2, 19, 40, tzinfo=timezone.utc)

TELEGRAM_ENV = {"TELEGRAM_BOT_TOKEN": FAKE_TOKEN, "TELEGRAM_CHAT_ID": FAKE_CHAT_ID}
WAHA_ENV = {
    "WAHA_ENABLED": "1",
    "WAHA_URL": "http://waha.mock.local",
    "WAHA_API_KEY": TEST_API_KEY,
    "WAHA_GROUP_ID": FAKE_GROUP,
}


class FakeTelegramClient:
    def __init__(self, responses=None):
        self.calls = []
        self.responses = list(responses or [])

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        spec = self.responses.pop(0) if self.responses else 200
        if isinstance(spec, BaseException):
            raise spec
        return httpx.Response(
            int(spec),
            json={"ok": 200 <= int(spec) < 300, "result": {"message_id": 7}},
            request=httpx.Request("POST", url),
        )

    def close(self):
        pass


# --------------------------------------------------------------------------- #
# factory selection
# --------------------------------------------------------------------------- #
def test_explicit_none_is_noop():
    provider = build_provider({"NOTIFY_PROVIDER": "none"})
    assert isinstance(provider, NullNotificationProvider)
    assert provider.enabled is False
    result = provider.send_alert("x")
    assert result.ok is True and result.skipped is True
    assert result.reason == "provider_none"


def test_auto_none_when_nothing_configured():
    provider = build_provider({})
    assert provider.name == "none"
    assert provider.enabled is False
    assert select_provider_name({}) == "none"


def test_auto_telegram_when_token_and_chat_are_set():
    provider = build_provider(TELEGRAM_ENV)
    assert isinstance(provider, TelegramNotificationProvider)
    assert provider.name == "telegram"
    assert provider.enabled is True
    assert provider.validate() == []
    assert select_provider_name(TELEGRAM_ENV) == "telegram"


def test_auto_waha_when_flag_on_and_telegram_absent():
    provider = build_provider(WAHA_ENV)
    assert isinstance(provider, WahaNotificationProvider)
    assert provider.name == "waha"
    assert provider.enabled is True
    assert select_provider_name(WAHA_ENV) == "waha"


def test_auto_prefers_telegram_over_waha():
    env = dict(WAHA_ENV, **TELEGRAM_ENV)
    assert select_provider_name(env) == "telegram"


def test_explicit_choice_overrides_auto():
    env = dict(TELEGRAM_ENV, NOTIFY_PROVIDER="waha", **WAHA_ENV)
    assert select_provider_name(env) == "waha"
    env = dict(WAHA_ENV, NOTIFY_PROVIDER="none")
    assert select_provider_name(env) == "none"


def test_empty_notify_provider_means_auto():
    env = dict(TELEGRAM_ENV, NOTIFY_PROVIDER="")
    assert select_provider_name(env) == "telegram"


def test_invalid_provider_degrades_to_none():
    provider = build_provider({"NOTIFY_PROVIDER": "pagerduty"})
    assert isinstance(provider, NullNotificationProvider)
    assert provider.enabled is False
    assert select_provider_name({"NOTIFY_PROVIDER": "pagerduty"}) == "none"


def test_explicit_telegram_without_credentials_surfaces_config_error():
    provider = build_provider({"NOTIFY_PROVIDER": "telegram"})
    assert provider.enabled is True
    assert provider.validate() == ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]
    result = provider.send_alert("x")
    assert result.ok is False and result.reason == "config_error"


def test_notifications_enabled_gate():
    assert notifications_enabled({}) is False
    assert notifications_enabled(TELEGRAM_ENV) is True
    assert notifications_enabled(WAHA_ENV) is True
    assert notifications_enabled({"NOTIFY_PROVIDER": "none", **TELEGRAM_ENV}) is False


def test_provider_status_reports_names_only():
    status = provider_status({"NOTIFY_PROVIDER": "telegram"})
    assert status == {
        "name": "telegram",
        "enabled": True,
        "problems": ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"],
    }
    assert provider_status(TELEGRAM_ENV)["problems"] == []
    assert provider_status({"NOTIFY_PROVIDER": "none"}) == {
        "name": "none",
        "enabled": False,
        "problems": [],
    }


def test_log_provider_startup_warns_without_leaking_secrets(caplog):
    logger = logging.getLogger("notifications.test")
    caplog.set_level(logging.INFO)
    status = log_provider_startup(
        logger, {"NOTIFY_PROVIDER": "telegram", "TELEGRAM_BOT_TOKEN": FAKE_TOKEN}
    )
    assert status["enabled"] is True
    assert status["problems"] == ["TELEGRAM_CHAT_ID"]
    assert "TELEGRAM_CHAT_ID" in caplog.text
    assert "telegram" in caplog.text
    assert FAKE_TOKEN not in caplog.text


# --------------------------------------------------------------------------- #
# WAHA adapter still works
# --------------------------------------------------------------------------- #
def test_waha_adapter_delivers_through_existing_client():
    client = FakeWahaClient([201])
    provider = build_provider(WAHA_ENV, waha_client=client, sleep=lambda _s: None)
    result = provider.send_alert("alerta")
    assert result.ok is True
    assert result.reason == "sent"
    assert result.status_code == 201
    assert result.attempts == 1
    call = client.calls[0]
    assert call["url"].endswith("/api/sendText")
    assert call["headers"]["X-Api-Key"] == TEST_API_KEY
    assert call["json"]["chatId"] == FAKE_GROUP
    assert result.message_id == "msg-fake"


def test_waha_adapter_flag_off_is_skipped():
    provider = build_provider({"WAHA_ENABLED": "0"})
    assert provider.name == "none"  # auto selection: no Telegram, flag off
    explicit = build_provider({"NOTIFY_PROVIDER": "waha", "WAHA_ENABLED": "0"})
    assert isinstance(explicit, WahaNotificationProvider)
    result = explicit.send_alert("x")
    assert result.ok is True and result.skipped is True
    assert result.reason == "flag_off"


# --------------------------------------------------------------------------- #
# process_alert / observability integration
# --------------------------------------------------------------------------- #
def alert_payload(text: str = "alerta") -> dict:
    return {
        "alert_id": "alert-provider-1",
        "kind": "failure",
        "signature": "opencode",
        "failing": ["opencode"],
        "checks": [{"name": "opencode", "ok": False, "detail": "http_503"}],
        "text": text,
    }


def test_process_alert_telegram_is_idempotent():
    redis = FakeRedis()
    client = FakeTelegramClient([200, 200])
    provider = TelegramNotificationProvider(
        TelegramConfig(
            token=FAKE_TOKEN,
            chat_id=FAKE_CHAT_ID,
            api_base="http://telegram.mock.local",
            retry_backoff=0.0,
        ),
        client=client,
    )
    first = obs.process_alert(
        alert_payload(f"[OBS] FALHA contato {SYNTHETIC_PHONE}"),
        redis=redis,
        provider=provider,
    )
    second = obs.process_alert(
        alert_payload(f"[OBS] FALHA contato {SYNTHETIC_PHONE}"),
        redis=redis,
        provider=provider,
    )
    assert first["ok"] is True and first["reason"] == "sent"
    assert first["provider"] == "telegram"
    assert second["ok"] is True and second["reason"] == "duplicate"
    assert len(client.calls) == 1
    sent = client.calls[0]["json"]["text"]
    assert SYNTHETIC_PHONE not in sent
    assert FAKE_TOKEN not in str(first)
    assert FAKE_CHAT_ID not in str(first)


def test_process_alert_none_provider_is_noop():
    result = obs.process_alert(alert_payload(), provider=NullNotificationProvider())
    assert result["ok"] is True and result["skipped"] is True
    assert result["reason"] == "provider_none"
    assert result["provider"] == "none"


def test_process_alert_legacy_name_still_delegates():
    redis = FakeRedis()
    sent = []

    def send(text):
        sent.append(text)
        from waha import WahaResult

        return WahaResult(ok=True, reason="sent", attempts=1, status_code=201)

    result = obs.process_waha_alert(
        alert_payload(),
        redis=redis,
        config=obs.WahaConfig(enabled=True, api_key=TEST_API_KEY, group_id=FAKE_GROUP),
        send_fn=send,
    )
    assert result["ok"] is True and result["reason"] == "sent"
    assert len(sent) == 1


def test_observability_check_enqueues_with_telegram_provider():
    redis = FakeRedis()
    queue = FakeQueue()
    result = obs.run_observability_check(
        checks={"opencode": lambda: False},
        redis=redis,
        queue=queue,
        env=TELEGRAM_ENV,
        now=NOW,
    )
    assert result["ok"] is True
    assert result["provider"] == "telegram"
    assert result["enabled"] is True
    assert result["reason"] == "failure"
    assert len(queue.enqueued) == 1
    job = queue.enqueued[0]
    assert job["task"] == obs.TASK_SEND_WAHA_ALERT
    assert job["payload"]["provider"] == "telegram"
    assert FAKE_TOKEN not in str(job["payload"])
    assert FAKE_CHAT_ID not in str(job["payload"])


def test_telegram_env_enables_observability_schedule_only():
    schedules = {s.name: s for s in clocks.load_schedules(env=TELEGRAM_ENV)}
    assert set(schedules) == {
        "sync-latest-state-daily",
        "archive-old-workspace-daily",
        "observability-check-5min",
    }
    assert schedules["observability-check-5min"].enabled is True
    assert schedules["sync-latest-state-daily"].queue is None


# --------------------------------------------------------------------------- #
# redaction
# --------------------------------------------------------------------------- #
def test_redact_telegram_token_and_chat_id(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    url = f"https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage"
    out = redact(url)
    assert FAKE_TOKEN not in out
    assert "123456789:" not in out
    assert "[REDACTED]" in out
    assert FAKE_TOKEN not in redact(FAKE_TOKEN)  # raw token form

    chat = redact(f"chat_id={FAKE_CHAT_ID}")
    assert FAKE_CHAT_ID not in chat
    assert "<CHAT_ID>" in chat
    assert "chat_id=<CHAT_ID>" in chat

    assert redact("timestamp 1764700000000") == "timestamp 1764700000000"


def test_redact_telegram_env_values(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", FAKE_CHAT_ID)
    out = redact(f"token={FAKE_TOKEN} chat={FAKE_CHAT_ID}")
    assert FAKE_TOKEN not in out
    assert FAKE_CHAT_ID not in out


def test_redact_json_and_camelcase_chat_ids(monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    for text in (
        f'{{"chat_id": {FAKE_CHAT_ID}}}',
        f'{{"chatId": {FAKE_CHAT_ID}}}',
        f'{{"chat": {{"id": {FAKE_CHAT_ID}}}}}',
        f'{{"chat": {{"id": "{FAKE_CHAT_ID}"}}}}',
        f"telegram_chat_id={FAKE_CHAT_ID}",
    ):
        out = redact(text)
        assert FAKE_CHAT_ID not in out, text
        assert "<CHAT_ID>" in out, text


def test_redact_preserves_waha_group_ids_in_chat_context(monkeypatch):
    monkeypatch.delenv("WAHA_GROUP_ID", raising=False)
    for text in (
        f"chat_id={FAKE_GROUP}",
        f'{{"chatId": "{FAKE_GROUP}"}}',
        f'{{"chat": {{"id": "{FAKE_GROUP}"}}}}',
    ):
        out = redact(text)
        assert FAKE_GROUP in out, text
        assert "<CHAT_ID>" not in out, text


def test_telegram_max_length_constant():
    assert MAX_MESSAGE_LENGTH == 4096
