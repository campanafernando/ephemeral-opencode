from __future__ import annotations

from dataclasses import replace
from typing import Any, Optional

import httpx

from config import Config
from llm import LLMResult
from ops import BackupReport, StatusReport
from telegram import TelegramClient

TOKEN = "123456:TEST-TOKEN-not-real"
GROUP_ID = "-1001234567890"
USER_ID = 111111111


def make_config(**overrides: Any) -> Config:
    base = Config(
        telegram_token=TOKEN,
        group_id=GROUP_ID,
        allowed_user_ids=frozenset({USER_ID, 222222222}),
        api_key="test-api-key-not-real",
        api_base="https://llm.example.test/v1",
        model="test-model",
        db_path=str(overrides.pop("db_path", "/tmp/telegram-bot-test.sqlite3")),
        max_history=20,
        rate_limit=20,
        max_input_chars=1500,
        max_reply_chars=3500,
        max_context_chars=16000,
        backup_url="http://backup.example.test:8080",
        status_urls="backup=http://backup.example.test:8080/health",
    )
    return replace(base, **overrides)


def make_update(
    text: str,
    *,
    user_id: int = USER_ID,
    chat_id: str = GROUP_ID,
    chat_type: str = "supergroup",
    message_id: int = 10,
    username: str = "tester",
    is_bot: bool = False,
    reply_to_bot: bool = False,
    update_id: int = 1,
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "message_id": message_id,
        "date": 1700000000,
        "chat": {"id": int(chat_id), "type": chat_type},
        "from": {"id": user_id, "is_bot": is_bot, "username": username},
        "text": text,
    }
    if reply_to_bot:
        message["reply_to_message"] = {
            "message_id": message_id - 1,
            "from": {"id": 999, "is_bot": True, "username": "Assistant"},
        }
    return {"update_id": update_id, "message": message}


class FakeTelegram:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.error: Optional[Exception] = None

    def send_text(self, chat_id: Any, text: str, *, reply_to_message_id: Optional[int] = None) -> str:
        if self.error:
            raise self.error
        self.sent.append(
            {"chat_id": chat_id, "text": text, "reply_to_message_id": reply_to_message_id}
        )
        return str(len(self.sent))


class FakeLLM:
    def __init__(self, text: str = "Resposta curta de teste.") -> None:
        self.text = text
        self.calls: list[list[dict[str, str]]] = []
        self.error: Optional[Exception] = None

    def chat(self, messages):
        if self.error:
            raise self.error
        self.calls.append([dict(item) for item in messages])
        return LLMResult(text=self.text, model="test-model")


class FakeOps:
    def __init__(self) -> None:
        self.status = StatusReport(lines=["backup: ok (1 ms)"], ok_count=1, total=1)
        self.backup = BackupReport(summary=["Snapshots: 1 | último #1"], ok=True)
        self.status_calls = 0
        self.backup_calls = 0

    def check_status(self) -> StatusReport:
        self.status_calls += 1
        return self.status

    def check_backup(self) -> BackupReport:
        self.backup_calls += 1
        return self.backup


def http_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)


def make_telegram_client(handler, **kwargs) -> tuple[TelegramClient, list[float]]:
    sleeps: list[float] = []
    client = TelegramClient(
        token=TOKEN,
        client=http_client(handler),
        sleep=sleeps.append,
        **kwargs,
    )
    return client, sleeps
