"""Poller tests with in-memory fakes. No network, no DB, no real token."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.config import Settings, parse_user_ids
from app.opencode import UpstreamError
from app.poller import (
    AUTH_ERROR,
    ERROR_TEXT,
    HELP_TEXT,
    TIMEOUT_TEXT,
    Poller,
)
from app.telegram import TelegramError

GROUP = "-1001234567890"
OTHER_GROUP = "-1009999999999"
USER = 42
OTHER_USER = 43


def make_settings(**over: Any) -> Settings:
    values: dict[str, Any] = {
        "internal_token": "i" * 40,
        "database_url": "postgresql://fake/fake",
        "telegram_bot_token": "123456:fake-token",
        "bot_slug": "demo",
        "telegram_group_id": GROUP,
        "telegram_allowed_user_ids": (USER,),
        "telegram_poll_timeout_s": 1,
        "prompt_wait_timeout_s": 5.0,
    }
    values.update(over)
    return Settings(**values)


def update(
    update_id: int = 1,
    *,
    text: str | None = "hello",
    chat_id: str = GROUP,
    user_id: int = USER,
    chat_type: str = "group",
    is_bot: bool = False,
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "message_id": 100 + update_id,
        "chat": {"id": chat_id, "type": chat_type},
        "from": {"id": user_id, "is_bot": is_bot},
    }
    if text is not None:
        message["text"] = text
    return {"update_id": update_id, "message": message}


class FakeTelegram:
    def __init__(self, updates: list[dict[str, Any]] | None = None) -> None:
        self.updates = list(updates or [])
        self.get_calls: list[int | None] = []
        self.sent: list[dict[str, Any]] = []
        self.error: Exception | None = None
        self.send_error: Exception | None = None

    async def get_updates(self, offset: int | None = None) -> list[dict[str, Any]]:
        self.get_calls.append(offset)
        if self.error is not None:
            raise self.error
        result, self.updates = self.updates, []
        return result

    async def send_message(
        self,
        chat_id: Any,
        text: str,
        *,
        reply_to_message_id: int | None = None,
    ) -> str:
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(
            {"chat_id": chat_id, "text": text, "reply_to": reply_to_message_id}
        )
        return "1"


class FakeStore:
    def __init__(self, *, offset: int | None = None) -> None:
        self.offset = offset
        self.heartbeats = 0
        self.written_offsets: list[int] = []
        self.rows: list[dict[str, Any]] = []
        self.prunes: list[dict[str, Any]] = []
        self.bot = {
            "slug": "demo",
            "enabled": True,
            "default_model": "opencode-go/deepseek-v4.1-flash",
            "default_agent": "plan",
            "directory": "/tmp/demo",
        }
        self.sessions: list[dict[str, Any]] = []
        self.append_error: Exception | None = None

    async def get_offset(self, slug: str) -> int | None:
        return self.offset

    async def set_offset(self, slug: str, offset: int) -> None:
        self.offset = offset
        self.written_offsets.append(offset)

    async def heartbeat(self, slug: str) -> None:
        self.heartbeats += 1

    async def get_bot(self, slug: str) -> dict[str, Any]:
        return dict(self.bot)

    async def current_session(self, slug: str) -> dict[str, Any] | None:
        for row in self.sessions:
            if row["is_current"]:
                return row
        return None

    async def session_count(self, slug: str) -> int:
        return len(self.sessions)

    async def save_session(
        self, slug: str, session_id: str, directory: str, model: str, agent: str
    ) -> dict[str, Any]:
        for row in self.sessions:
            row["is_current"] = False
        row = {
            "opencode_session_id": session_id,
            "directory": directory,
            "model": model,
            "agent": agent,
            "status": "idle",
            "is_current": True,
        }
        self.sessions.append(row)
        return row

    async def append_message(
        self, slug: str, chat_key: str, role: str, content: str
    ) -> None:
        if self.append_error is not None:
            raise self.append_error
        self.rows.append(
            {"slug": slug, "chat_key": chat_key, "role": role, "content": content}
        )

    async def prune_messages(
        self, slug: str, chat_key: str, *, keep: int, days: int
    ) -> None:
        self.prunes.append(
            {"slug": slug, "chat_key": chat_key, "keep": keep, "days": days}
        )


class FakeOpenCode:
    def __init__(self, reply: str | None = "resposta") -> None:
        self.reply = reply
        self.created: list[dict[str, Any]] = []
        self.prompts: list[dict[str, Any]] = []
        self.waits: list[dict[str, Any]] = []
        self.prompt_error: Exception | None = None
        self.wait_error: Exception | None = None

    async def create_session(self, **kwargs: Any) -> dict[str, Any]:
        self.created.append(kwargs)
        return {"id": kwargs["session_id"]}

    async def prompt(self, **kwargs: Any) -> dict[str, Any]:
        if self.prompt_error is not None:
            raise self.prompt_error
        self.prompts.append(kwargs)
        return {"id": kwargs["message_id"]}

    async def wait_for_reply(self, **kwargs: Any) -> str | None:
        self.waits.append(kwargs)
        if self.wait_error is not None:
            raise self.wait_error
        return self.reply


def make_poller(
    *,
    store: FakeStore | None = None,
    telegram: FakeTelegram | None = None,
    opencode: FakeOpenCode | None = None,
    sleep: Any = asyncio.sleep,
    settings: Settings | None = None,
) -> Poller:
    return Poller(
        settings or make_settings(),
        telegram=telegram or FakeTelegram(),
        store=store or FakeStore(),
        opencode=opencode or FakeOpenCode(),
        sleep=sleep,
    )


# --------------------------------------------------------------------------- #
# config / fail-fast
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("database_url", None, "DATABASE_URL"),
        ("telegram_bot_token", None, "TELEGRAM_BOT_TOKEN"),
        ("bot_slug", None, "BOT_SLUG"),
    ],
)
def test_poller_refuses_to_start_without_required_env(field, value, expected):
    settings = make_settings(**{field: value})
    with pytest.raises(RuntimeError, match=expected):
        make_poller(settings=settings)


def test_parse_user_ids_accepts_csv_and_spaces():
    assert parse_user_ids("42, @43;44 42 bad") == (42, 43, 44)


# --------------------------------------------------------------------------- #
# offset / conflict
# --------------------------------------------------------------------------- #
def test_offset_roundtrip_after_update():
    store = FakeStore(offset=7)
    telegram = FakeTelegram([update(41)])
    poller = make_poller(store=store, telegram=telegram)

    new_offset = asyncio.run(poller.poll_once(7))

    assert new_offset == 42
    assert store.offset == 42
    assert store.written_offsets == [42]
    assert telegram.get_calls == [7]


def test_run_loads_persisted_offset_on_boot():
    store = FakeStore(offset=9)
    telegram = FakeTelegram()
    poller = make_poller(store=store, telegram=telegram)
    stop = asyncio.Event()
    stop.set()

    reason = asyncio.run(poller.run(stop))

    assert reason == "stopped"
    assert poller.offset == 9
    assert telegram.get_calls == []
    assert store.heartbeats >= 1


def test_409_conflict_backs_off_without_advancing_offset():
    store = FakeStore(offset=5)
    telegram = FakeTelegram()
    telegram.error = TelegramError("conflict", status=409)
    sleeps: list[float] = []
    stop = asyncio.Event()

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        stop.set()

    poller = make_poller(store=store, telegram=telegram, sleep=fake_sleep)
    reason = asyncio.run(poller.run(stop))

    assert reason == "stopped"
    assert sleeps == [10.0]
    assert store.offset == 5
    assert store.written_offsets == []
    assert poller.last_conflict is True


def test_auth_error_stops_poller():
    telegram = FakeTelegram()
    telegram.error = TelegramError("auth", status=401)
    poller = make_poller(telegram=telegram)

    assert asyncio.run(poller.run()) == AUTH_ERROR


def test_network_error_backs_off_and_retries():
    telegram = FakeTelegram()
    telegram.error = TelegramError("network")
    sleeps: list[float] = []
    stop = asyncio.Event()

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            stop.set()

    poller = make_poller(telegram=telegram, sleep=fake_sleep)
    asyncio.run(poller.run(stop))

    assert sleeps == [2.0, 4.0]


# --------------------------------------------------------------------------- #
# allowlist / group
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "candidate",
    [
        update(1, chat_id=OTHER_GROUP),
        update(2, user_id=OTHER_USER),
        update(3, chat_type="private"),
        update(4, is_bot=True),
        update(5, text=None),
    ],
)
def test_ignores_other_group_user_bot_and_media(candidate):
    store = FakeStore()
    telegram = FakeTelegram()
    opencode = FakeOpenCode()
    poller = make_poller(store=store, telegram=telegram, opencode=opencode)

    assert asyncio.run(poller.handle_update(candidate)) is False
    assert telegram.sent == []
    assert opencode.prompts == []
    assert store.rows == []


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text", ["/id", "/id@demo_bot"])
def test_id_replies_chat_and_user_without_llm(text):
    telegram = FakeTelegram()
    opencode = FakeOpenCode()
    poller = make_poller(telegram=telegram, opencode=opencode)

    assert asyncio.run(poller.handle_update(update(3, text=text))) is True

    assert len(telegram.sent) == 1
    assert str(GROUP) in telegram.sent[0]["text"]
    assert str(USER) in telegram.sent[0]["text"]
    assert opencode.prompts == []


def test_help_replies_without_llm():
    telegram = FakeTelegram()
    opencode = FakeOpenCode()
    poller = make_poller(telegram=telegram, opencode=opencode)

    asyncio.run(poller.handle_update(update(4, text="/help")))

    assert telegram.sent[0]["text"] == HELP_TEXT
    assert opencode.prompts == []


@pytest.mark.parametrize("text", ["/ask qual o status?", "qual o status?"])
def test_ask_prompts_waits_and_sends_reply(text):
    store = FakeStore()
    telegram = FakeTelegram()
    opencode = FakeOpenCode(reply="tudo certo")
    poller = make_poller(store=store, telegram=telegram, opencode=opencode)

    assert asyncio.run(poller.handle_update(update(9, text=text))) is True

    assert len(opencode.prompts) == 1
    prompt = opencode.prompts[0]
    assert prompt["message_id"] == "msg_9"
    assert prompt["text"] == "qual o status?"
    assert opencode.waits[0]["after_message_id"] == "msg_9"
    assert opencode.waits[0]["timeout_s"] == 5.0
    assert telegram.sent[0]["text"] == "tudo certo"
    assert [row["role"] for row in store.rows] == ["user", "assistant"]
    assert store.rows[0]["content"] == "qual o status?"
    assert store.rows[0]["chat_key"] == Poller.chat_key(GROUP)
    assert store.prunes[0]["keep"] == 20
    assert store.prunes[0]["days"] == 7


def test_duplicate_update_is_processed_once():
    telegram = FakeTelegram()
    opencode = FakeOpenCode()
    poller = make_poller(telegram=telegram, opencode=opencode)
    candidate = update(11, text="oi")

    asyncio.run(poller.handle_update(candidate))
    asyncio.run(poller.handle_update(candidate))

    assert len(opencode.prompts) == 1
    assert len(telegram.sent) == 1


# --------------------------------------------------------------------------- #
# failures do not kill the loop
# --------------------------------------------------------------------------- #
def test_telegram_send_error_does_not_raise():
    telegram = FakeTelegram()
    telegram.send_error = TelegramError("network")
    poller = make_poller(telegram=telegram)

    assert asyncio.run(poller.handle_update(update(12, text="/help"))) is True


def test_prompt_error_replies_and_next_update_still_works():
    store = FakeStore()
    telegram = FakeTelegram()
    opencode = FakeOpenCode()
    opencode.prompt_error = UpstreamError(503, "unreachable")
    poller = make_poller(store=store, telegram=telegram, opencode=opencode)

    assert asyncio.run(poller.handle_update(update(13))) is True
    assert telegram.sent[-1]["text"] == ERROR_TEXT
    assert [row["role"] for row in store.rows] == ["user"]

    opencode.prompt_error = None
    assert asyncio.run(poller.handle_update(update(14))) is True
    assert telegram.sent[-1]["text"] == "resposta"
    assert len(opencode.prompts) == 1


def test_wait_timeout_replies_short_message():
    telegram = FakeTelegram()
    opencode = FakeOpenCode(reply=None)
    poller = make_poller(telegram=telegram, opencode=opencode)

    asyncio.run(poller.handle_update(update(15)))

    assert telegram.sent[-1]["text"] == TIMEOUT_TEXT


def test_history_failure_does_not_block_reply():
    store = FakeStore()
    store.append_error = RuntimeError("pg down")
    telegram = FakeTelegram()
    poller = make_poller(store=store, telegram=telegram)

    asyncio.run(poller.handle_update(update(16)))

    assert telegram.sent[-1]["text"] == "resposta"
    assert store.rows == []


def test_unknown_command_gets_help_without_llm():
    telegram = FakeTelegram()
    opencode = FakeOpenCode()
    poller = make_poller(telegram=telegram, opencode=opencode)

    asyncio.run(poller.handle_update(update(17, text="/version")))

    assert telegram.sent[0]["text"] == HELP_TEXT
    assert opencode.prompts == []


# --------------------------------------------------------------------------- #
# Telegram transport (fake HTTP, no network)
# --------------------------------------------------------------------------- #
class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {"ok": True, "result": []}
        self.headers = headers or {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeHTTP:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_telegram_get_updates_and_send_message_use_long_poll():
    from app.telegram import TelegramClient

    http = FakeHTTP(
        [
            FakeResponse(body={"ok": True, "result": [{"update_id": 1}]}),
            FakeResponse(body={"ok": True, "result": {"message_id": 9}}),
        ]
    )
    client = TelegramClient("123:fake", client=http)

    updates = asyncio.run(client.get_updates(5))
    sent = asyncio.run(client.send_message(-100, "oi", reply_to_message_id=3))

    assert updates == [{"update_id": 1}]
    assert sent == "9"
    first = http.calls[0][1]["json"]
    assert first["offset"] == 5
    assert first["timeout"] == 25
    assert http.calls[1][1]["json"]["reply_to_message_id"] == 3


@pytest.mark.parametrize(
    "status,kind,retry_after",
    [(401, "auth", None), (409, "conflict", None), (429, "rate", 7.0), (502, "network", None)],
)
def test_telegram_maps_http_status_to_typed_error(status, kind, retry_after):
    from app.telegram import TelegramClient

    headers = {"retry-after": "7"} if status == 429 else {}
    http = FakeHTTP([FakeResponse(status=status, headers=headers)])
    client = TelegramClient("123:fake", client=http)

    with pytest.raises(TelegramError) as caught:
        asyncio.run(client.get_updates())

    assert caught.value.kind == kind
    assert caught.value.retry_after == retry_after


def test_telegram_maps_transport_error_and_hides_token():
    import httpx

    from app.telegram import TelegramClient

    http = FakeHTTP([httpx.ConnectError("boom")])
    client = TelegramClient("123:super-secret", client=http)

    with pytest.raises(TelegramError) as caught:
        asyncio.run(client.get_updates())

    assert caught.value.kind == "network"
    assert "super-secret" not in repr(caught.value)
    assert "super-secret" not in repr(client)
