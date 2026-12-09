from __future__ import annotations

import os

import pytest

from telegram import TelegramError

from .helpers import make_telegram_client


def test_get_file_returns_metadata():
    def handler(request):
        assert request.url.path.endswith("/getFile")
        return __import__("httpx").Response(
            200, json={"ok": True, "result": {"file_id": "f", "file_path": "voice/a.ogg", "file_size": 3}}
        )

    client, _ = make_telegram_client(handler)
    info = client.get_file("f")
    assert info["file_path"] == "voice/a.ogg"
    assert info["file_size"] == 3


def test_download_file_is_private_and_atomic(tmp_path):
    def handler(request):
        return __import__("httpx").Response(200, content=b"abc")

    client, _ = make_telegram_client(handler)
    dest = tmp_path / "a.ogg"
    result = client.download_file("voice/a.ogg", dest, max_bytes=10)
    assert result == dest
    assert dest.read_bytes() == b"abc"
    assert os.stat(dest).st_mode & 0o777 == 0o600
    assert not (tmp_path / "a.ogg.part").exists()


def test_download_file_rejects_traversal_without_request():
    calls = []

    def handler(request):  # pragma: no cover - must not run
        calls.append(request)
        return __import__("httpx").Response(200, content=b"x")

    client, _ = make_telegram_client(handler)
    with pytest.raises(TelegramError) as exc:
        client.download_file("../secret", "/tmp/assistant-should-not-exist")
    assert exc.value.kind == "invalid_request"
    assert calls == []


def test_download_file_too_large(tmp_path):
    def handler(request):
        return __import__("httpx").Response(200, content=b"x" * 2048)

    client, _ = make_telegram_client(handler)
    with pytest.raises(TelegramError) as exc:
        client.download_file("voice/a.ogg", tmp_path / "a.ogg", max_bytes=1024)
    assert exc.value.kind == "too_large"
    assert not (tmp_path / "a.ogg").exists()


def test_send_photo_uses_multipart(tmp_path):
    seen = {}

    def handler(request):
        assert request.url.path.endswith("/sendPhoto")
        seen["body"] = request.content
        return __import__("httpx").Response(200, json={"ok": True, "result": {"message_id": 42}})

    image = tmp_path / "x.jpg"
    image.write_bytes(b"jpeg-bytes")
    client, _ = make_telegram_client(handler)
    message_id = client.send_photo("-1001", image, caption="teste")
    assert message_id == "42"
    body = seen["body"]
    assert b'name="photo"' in body
    assert b"jpeg-bytes" in body
    assert b'name="caption"' in body
    assert b"teste" in body


def test_send_voice_missing_file():
    client, _ = make_telegram_client(lambda request: __import__("httpx").Response(200, json={"ok": True, "result": {}}))
    with pytest.raises(TelegramError) as exc:
        client.send_voice("-1001", "/tmp/does-not-exist-assistant.ogg")
    assert exc.value.kind == "invalid_file"


def test_send_media_rejects_oversize(tmp_path):
    image = tmp_path / "x.jpg"
    image.write_bytes(b"x" * 2048)
    client, _ = make_telegram_client(
        lambda request: __import__("httpx").Response(200, json={"ok": True, "result": {}}),
        max_upload_bytes=1024,
    )
    with pytest.raises(TelegramError) as exc:
        client.send_photo("-1001", image)
    assert exc.value.kind == "too_large"
