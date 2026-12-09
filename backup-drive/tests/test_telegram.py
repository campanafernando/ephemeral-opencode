"""Telegram provider contract: payload, retries, truncation, secrecy."""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from notifications.telegram import (
    MAX_MESSAGE_LENGTH,
    TelegramConfig,
    TelegramNotificationProvider,
)
from notifications.base import truncate_text, utf16_length

FAKE_TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
FAKE_CHAT_ID = "-1001234567890"
SYNTHETIC_PHONE = "+" + "9" * 13


class FakeTelegramClient:
    """httpx-compatible client returning queued statuses/exceptions."""

    def __init__(self, responses: Optional[list[Any]] = None):
        self.calls: list[dict[str, Any]] = []
        self.responses = list(responses or [])
        self.closed = False

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"url": url, **kwargs})
        spec = self.responses.pop(0) if self.responses else 200
        if isinstance(spec, BaseException):
            raise spec
        if isinstance(spec, int):
            body = {"ok": 200 <= spec < 300, "result": {"message_id": 42}}
            return httpx.Response(spec, json=body, request=httpx.Request("POST", url))
        return spec

    def close(self) -> None:
        self.closed = True


def make_config(**overrides: Any) -> TelegramConfig:
    values = dict(
        token=FAKE_TOKEN,
        chat_id=FAKE_CHAT_ID,
        api_base="http://telegram.mock.local",
        timeout=0.5,
        max_attempts=3,
        retry_backoff=0.0,
        disable_notification=False,
    )
    values.update(overrides)
    return TelegramConfig(**values)


def make_provider(client: FakeTelegramClient, **overrides: Any) -> TelegramNotificationProvider:
    return TelegramNotificationProvider(make_config(**overrides), client=client, sleep=lambda _s: None)


def test_config_and_provider_repr_redact_secrets():
    cfg = make_config()
    text = repr(cfg) + repr(make_provider(FakeTelegramClient()))
    assert FAKE_TOKEN not in text
    assert FAKE_CHAT_ID not in text
    assert "<REDACTED>" in text


def test_send_ok_payload_and_message_id():
    client = FakeTelegramClient([200])
    result = make_provider(client).send_alert("alerta de teste")
    assert result.ok is True
    assert result.reason == "sent"
    assert result.attempts == 1
    assert result.status_code == 200
    assert result.message_id == "42"

    call = client.calls[0]
    assert call["url"] == f"http://telegram.mock.local/bot{FAKE_TOKEN}/sendMessage"
    assert call["json"]["chat_id"] == FAKE_CHAT_ID
    assert call["json"]["text"] == "alerta de teste"
    assert call["json"]["disable_web_page_preview"] is True
    assert call["json"]["disable_notification"] is False
    assert call["timeout"] == 0.5


def test_disable_notification_is_configurable():
    client = FakeTelegramClient([200])
    provider = make_provider(client, disable_notification=True)
    assert provider.send_alert("x").ok is True
    assert client.calls[0]["json"]["disable_notification"] is True


def test_config_from_env_parses_flags():
    cfg = TelegramConfig.from_env(
        {
            "TELEGRAM_BOT_TOKEN": FAKE_TOKEN,
            "TELEGRAM_CHAT_ID": FAKE_CHAT_ID,
            "TELEGRAM_API_BASE": "http://local.test/",
            "TELEGRAM_TIMEOUT": "2",
            "TELEGRAM_MAX_ATTEMPTS": "4",
            "TELEGRAM_RETRY_BACKOFF": "0.1",
            "TELEGRAM_DISABLE_NOTIFICATION": "1",
        }
    )
    assert cfg.api_base == "http://local.test"
    assert cfg.timeout == 2.0
    assert cfg.max_attempts == 4
    assert cfg.retry_backoff == 0.1
    assert cfg.disable_notification is True


def test_200_with_ok_false_is_a_safe_failure():
    client = FakeTelegramClient(
        [httpx.Response(200, json={"ok": False}, request=httpx.Request("POST", "http://x"))]
    )
    result = make_provider(client).send_alert("x")
    assert result.ok is False
    assert result.reason == "send_failed"
    assert result.error == "api_error"
    assert FAKE_TOKEN not in repr(result)


def test_401_is_not_retried_and_does_not_leak():
    client = FakeTelegramClient([401])
    provider = make_provider(client)
    result = provider.send_alert("x")
    assert result.ok is False
    assert result.attempts == 1
    assert result.status_code == 401
    assert result.error == "http_401"
    assert len(client.calls) == 1
    text = repr(result) + result.error
    assert FAKE_TOKEN not in text
    assert FAKE_CHAT_ID not in text


def test_429_is_retried_then_succeeds():
    client = FakeTelegramClient([429, 200])
    result = make_provider(client).send_alert("x")
    assert result.ok is True
    assert result.attempts == 2
    assert len(client.calls) == 2


def test_429_honors_retry_after_from_body():
    sleeps: list[float] = []
    retry = httpx.Response(
        429,
        json={"ok": False, "error_code": 429, "parameters": {"retry_after": 7}},
        request=httpx.Request("POST", "http://x"),
    )
    client = FakeTelegramClient([retry, 200])
    provider = TelegramNotificationProvider(
        make_config(retry_backoff=0.5), client=client, sleep=sleeps.append
    )
    result = provider.send_alert("x")
    assert result.ok is True
    assert result.attempts == 2
    assert sleeps == [7.0]


def test_429_without_retry_after_uses_bounded_backoff():
    sleeps: list[float] = []
    client = FakeTelegramClient([429, 200])
    provider = TelegramNotificationProvider(
        make_config(retry_backoff=0.25), client=client, sleep=sleeps.append
    )
    assert provider.send_alert("x").ok is True
    assert sleeps == [0.25]


def test_5xx_is_retried_with_bounded_attempts():
    client = FakeTelegramClient([500, 502, 503, 200])
    sleeps: list[float] = []
    provider = TelegramNotificationProvider(
        make_config(max_attempts=3, retry_backoff=0.01), client=client, sleep=sleeps.append
    )
    result = provider.send_alert("x")
    assert result.ok is False
    assert result.attempts == 3
    assert result.status_code == 503
    assert result.error == "http_503"
    assert len(client.calls) == 3
    assert len(sleeps) == 2


def test_timeout_is_bounded_and_classified():
    client = FakeTelegramClient(
        [httpx.ReadTimeout("t1"), httpx.ReadTimeout("t2"), httpx.ReadTimeout("t3")]
    )
    result = make_provider(client).send_alert("x")
    assert result.ok is False
    assert result.attempts == 3
    assert result.error == "timeout"
    assert len(client.calls) == 3


def test_long_message_is_truncated_to_4096():
    client = FakeTelegramClient([200])
    result = make_provider(client).send_alert("A" * 5000)
    assert result.ok is True
    sent = client.calls[0]["json"]["text"]
    assert len(sent) == MAX_MESSAGE_LENGTH == 4096
    assert sent.startswith("A" * 100)
    assert sent.endswith("...")


def test_truncate_text_counts_utf16_units_without_splitting_emoji():
    text = "A" * 4095 + "😀"  # 4097 UTF-16 code units
    truncated = truncate_text(text)
    assert truncated == "A" * 4093 + "..."
    assert utf16_length(truncated) == MAX_MESSAGE_LENGTH == 4096

    emoji_only = truncate_text("😀" * 3000)
    assert emoji_only.endswith("...")
    assert utf16_length(emoji_only) <= MAX_MESSAGE_LENGTH
    assert "\ufffd" not in emoji_only  # never split a surrogate pair


def test_provider_truncates_emoji_message_by_utf16_length():
    client = FakeTelegramClient([200])
    assert make_provider(client).send_alert("😀" * 3000).ok is True
    sent = client.calls[0]["json"]["text"]
    assert utf16_length(sent) <= MAX_MESSAGE_LENGTH
    assert sent.endswith("...")


def test_message_is_redacted_before_http():
    client = FakeTelegramClient([200])
    make_provider(client).send_alert(f"contato {SYNTHETIC_PHONE}")
    sent = client.calls[0]["json"]["text"]
    assert SYNTHETIC_PHONE not in sent
    assert "<PHONE_E164>" in sent


def test_missing_config_does_no_io():
    client = FakeTelegramClient()
    provider = TelegramNotificationProvider(make_config(token="", chat_id=""), client=client)
    result = provider.send_alert("x")
    assert result.ok is False
    assert result.reason == "config_error"
    assert "TELEGRAM_BOT_TOKEN" in result.error
    assert "TELEGRAM_CHAT_ID" in result.error
    assert client.calls == []


def test_token_and_chat_never_in_logs(caplog):
    caplog.set_level(logging.DEBUG)
    client = FakeTelegramClient([500, 500, 500])
    result = make_provider(client).send_alert("x")
    assert result.ok is False
    assert FAKE_TOKEN not in caplog.text
    assert FAKE_CHAT_ID not in caplog.text
    assert FAKE_TOKEN not in str(result.to_dict())


def test_httpx_request_url_is_redacted_in_logs(caplog):
    logger = logging.getLogger("httpx")
    caplog.set_level(logging.INFO, logger="httpx")
    logger.info(
        'HTTP Request: POST %s "%s %d %s"',
        f"https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage",
        "HTTP/1.1",
        200,
        "OK",
    )
    assert FAKE_TOKEN not in caplog.text
    assert "[REDACTED]" in caplog.text
