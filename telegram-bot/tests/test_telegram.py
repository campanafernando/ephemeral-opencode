from __future__ import annotations

import json
import logging

import httpx
import pytest

from telegram import MAX_MESSAGE_LENGTH, TelegramClient, TelegramError, install_log_redaction, truncate

from .helpers import GROUP_ID, TOKEN, make_telegram_client


def test_send_message_payload_and_result():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    client, _ = make_telegram_client(handler)
    message_id = client.send_text(GROUP_ID, "olá", reply_to_message_id=12)
    assert message_id == "77"
    assert seen["payload"]["chat_id"] == GROUP_ID
    assert seen["payload"]["text"] == "olá"
    assert seen["payload"]["disable_web_page_preview"] is True
    assert seen["payload"]["reply_to_message_id"] == 12
    assert "parse_mode" not in seen["payload"]
    assert "/sendMessage" in seen["url"]


def test_send_truncates_long_text():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    client, _ = make_telegram_client(handler)
    client.send_text(GROUP_ID, "x" * 5000)
    assert len(seen["payload"]["text"]) == MAX_MESSAGE_LENGTH
    assert seen["payload"]["text"].endswith("...")


def test_401_is_permanent_and_never_exposes_token():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

    client, sleeps = make_telegram_client(handler)
    with pytest.raises(TelegramError) as info:
        client.send_text(GROUP_ID, "x")
    assert info.value.kind == "auth"
    assert len(calls) == 1
    assert sleeps == []
    assert TOKEN not in str(info.value)
    assert GROUP_ID not in str(info.value)
    assert TOKEN not in repr(client)
    assert GROUP_ID not in repr(client)


def test_429_retries_and_respects_retry_after():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(
                429,
                json={"ok": False, "parameters": {"retry_after": 3}},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 2}})

    client, sleeps = make_telegram_client(handler)
    assert client.send_text(GROUP_ID, "x") == "2"
    assert len(calls) == 2
    assert sleeps == [3.0]


def test_5xx_retries_then_fails_safely():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503, json={"ok": False})

    client, sleeps = make_telegram_client(handler, max_attempts=3)
    with pytest.raises(TelegramError) as info:
        client.send_text(GROUP_ID, "x")
    assert info.value.kind == "server"
    assert len(calls) == 3
    assert len(sleeps) == 2


def test_transport_timeout_is_safe():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("secret-url-in-exception", request=request)

    client, sleeps = make_telegram_client(handler, max_attempts=2)
    with pytest.raises(TelegramError) as info:
        client.send_text(GROUP_ID, "x")
    assert info.value.kind == "timeout"
    assert "secret-url-in-exception" not in str(info.value)
    assert len(sleeps) == 1


def test_get_updates_sends_offset_and_allowed_updates():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"ok": True, "result": [{"update_id": 7, "message": {}}]},
        )

    client, _ = make_telegram_client(handler, poll_timeout=25)
    updates = client.get_updates(5)
    assert updates[0]["update_id"] == 7
    assert seen["payload"]["offset"] == 5
    assert seen["payload"]["timeout"] == 25
    assert seen["payload"]["allowed_updates"] == ["message"]


def test_get_me_returns_username():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": {"username": "Assistant"}})

    client, _ = make_telegram_client(handler)
    assert client.get_me() == "Assistant"


def test_api_ok_false_is_an_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": False, "description": "bad"})

    client, _ = make_telegram_client(handler)
    with pytest.raises(TelegramError) as info:
        client.send_text(GROUP_ID, "x")
    assert info.value.kind == "api_error"


def test_http_log_redaction_removes_bot_token(caplog):
    install_log_redaction(TOKEN)
    logger = logging.getLogger("httpx")
    old_level = logger.level
    logger.setLevel(logging.INFO)
    try:
        with caplog.at_level(logging.INFO, logger="httpx"):
            logger.info("POST https://api.telegram.org/bot%s/sendMessage", TOKEN)
        text = "\n".join(record.getMessage() for record in caplog.records)
        assert TOKEN not in text
        assert "<REDACTED>" in text
    finally:
        logger.setLevel(old_level)


def test_truncate_edge_cases():
    assert truncate("abc", 10) == "abc"
    assert truncate("abcdef", 4) == "a..."
    assert truncate("abcdef", 3) == "abc"
    assert truncate("abcdef", 0) == ""
