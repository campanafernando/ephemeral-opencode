"""Telegram long-poll worker for one bot (``python -m app.poller``).

This process is separate from the API: importing ``app.main`` never starts it.
It reads the offset from ``bot_poll_offsets``, serves only the configured group
and user allowlist, and answers ``/id``, ``/help`` and ``/ask`` (free text is
treated as ``/ask``).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import signal
from datetime import datetime, timezone
from typing import Any, Mapping

from .config import Settings
from .db import PostgresStore
from .opencode import OpenCodeClient
from .telegram import TelegramClient, TelegramError

log = logging.getLogger("bridge.poller")

AUTH_ERROR = "telegram_auth"
CONFLICT_BACKOFF_S = 10.0
INITIAL_BACKOFF_S = 2.0
MAX_BACKOFF_S = 30.0
SEEN_LIMIT = 512
SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

HELP_TEXT = (
    "Comandos:\n"
    "/id — chat, usuário e sessão\n"
    "/help — esta ajuda\n"
    "/ask <texto> — pergunta ao modelo\n"
    "Texto livre também é enviado como /ask."
)
USAGE_TEXT = "Use /ask <texto> ou envie a pergunta como texto."
ERROR_TEXT = "Não consegui falar com o modelo agora. Tente de novo."
TIMEOUT_TEXT = "O modelo não respondeu a tempo."


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _command(text: str) -> tuple[str | None, str]:
    match = re.match(
        r"^/([a-z0-9_]+)(?:@[A-Za-z0-9_]+)?(?:\s+(.*))?$",
        text.strip(),
        re.S | re.I,
    )
    if match is None:
        return None, ""
    return match.group(1).lower(), (match.group(2) or "").strip()


class Poller:
    def __init__(
        self,
        settings: Settings,
        *,
        telegram: Any,
        store: Any,
        opencode: Any,
        sleep: Any = asyncio.sleep,
    ) -> None:
        for name, value in (
            ("DATABASE_URL", settings.database_url),
            ("INTERNAL_TOKEN", settings.internal_token),
            ("TELEGRAM_BOT_TOKEN", settings.telegram_bot_token),
            ("BOT_SLUG", settings.bot_slug),
        ):
            if not value:
                raise RuntimeError("%s is required" % name)
        if not SLUG.match(settings.bot_slug or ""):
            raise RuntimeError("BOT_SLUG is invalid")

        self.settings = settings
        self.bot_slug = settings.bot_slug or ""
        self.telegram = telegram
        self.store = store
        self.opencode = opencode
        self._sleep = sleep
        self._seen: dict[int, None] = {}
        self.offset: int | None = None
        self.last_poll_ok_at: datetime | None = None
        self.last_conflict = False

    @staticmethod
    def chat_key(chat_id: Any) -> str:
        return hashlib.sha256(str(chat_id).encode("utf-8")).hexdigest()[:40]

    def _allowed(self, message: Mapping[str, Any]) -> bool:
        if not self.settings.telegram_group_id:
            return False
        chat = message.get("chat")
        if not isinstance(chat, Mapping):
            return False
        chat_id = chat.get("id")
        if chat_id is None or str(chat_id) != str(self.settings.telegram_group_id):
            return False
        if str(chat.get("type") or "") not in {"group", "supergroup"}:
            return False
        sender = message.get("from")
        if not isinstance(sender, Mapping) or sender.get("is_bot"):
            return False
        user_id = _int(sender.get("id"))
        return user_id is not None and user_id in self.settings.telegram_allowed_user_ids

    async def handle_update(self, update: Mapping[str, Any]) -> bool:
        if not isinstance(update, Mapping):
            return False
        update_id = _int(update.get("update_id"))
        if update_id is None:
            return False
        if update_id in self._seen:
            log.info("duplicate update ignored")
            return False
        self._seen[update_id] = None
        if len(self._seen) > SEEN_LIMIT:
            self._seen.pop(next(iter(self._seen)))

        message = update.get("message")
        if not isinstance(message, Mapping) or not self._allowed(message):
            return False
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            return False

        name, argument = _command(text)
        if name == "id":
            await self._reply(message, self._id_text(message))
            return True
        if name == "help":
            await self._reply(message, HELP_TEXT)
            return True
        if name == "ask":
            if not argument:
                await self._reply(message, USAGE_TEXT)
                return True
            await self._ask(message, update_id, argument)
            return True
        if name is not None:
            await self._reply(message, HELP_TEXT)
            return True
        await self._ask(message, update_id, text.strip())
        return True

    def _id_text(self, message: Mapping[str, Any]) -> str:
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        return "chat_id: %s\nuser_id: %s" % (chat.get("id"), sender.get("id"))

    async def _reply(
        self,
        message: Mapping[str, Any],
        text: str,
        *,
        reply_to: int | None = None,
    ) -> bool:
        chat = message.get("chat") or {}
        try:
            await self.telegram.send_message(
                chat.get("id"),
                text,
                reply_to_message_id=reply_to or _int(message.get("message_id")),
            )
            return True
        except Exception as exc:  # noqa: BLE001 - one send must not kill polling
            log.warning("telegram send failed kind=%s", getattr(exc, "kind", type(exc).__name__))
            return False

    async def _ensure_session(self) -> dict[str, Any] | None:
        bot = await self.store.get_bot(self.bot_slug)
        if bot is None or not bot.get("enabled", False):
            log.warning("bot missing or disabled")
            return None
        current = await self.store.current_session(self.bot_slug)
        if current is not None:
            return current

        model = str(bot.get("default_model") or "").strip()
        agent = str(bot.get("default_agent") or "").strip()
        directory = str(bot.get("directory") or "").strip()
        if not directory:
            log.warning("bot has no default directory")
            return None
        epoch = await self.store.session_count(self.bot_slug) + 1
        digest = hashlib.sha256(
            ("%s\x00%d" % (self.bot_slug, epoch)).encode("utf-8")
        ).hexdigest()
        session_id = "ses_%s" % digest[:26]
        upstream = await self.opencode.create_session(
            session_id=session_id,
            directory=directory,
            model=model,
            agent=agent,
            metadata={"bot_slug": self.bot_slug, "epoch": epoch},
        )
        created = upstream.get("id") if isinstance(upstream, Mapping) else None
        row = await self.store.save_session(
            self.bot_slug,
            str(created or session_id),
            directory,
            model,
            agent,
        )
        return row

    async def _ask(
        self, message: Mapping[str, Any], update_id: int, question: str
    ) -> None:
        chat = message.get("chat") or {}
        try:
            session = await self._ensure_session()
        except Exception as exc:  # noqa: BLE001 - reply, never kill polling
            log.warning("session resolve failed kind=%s", type(exc).__name__)
            await self._reply(message, ERROR_TEXT)
            return
        if session is None:
            await self._reply(message, ERROR_TEXT)
            return

        session_id = session["opencode_session_id"]
        await self._remember(chat.get("id"), "user", question)
        message_id = "msg_%d" % update_id
        try:
            await self.opencode.prompt(
                session_id=session_id,
                message_id=message_id,
                text=question,
            )
            reply = await self.opencode.wait_for_reply(
                session_id=session_id,
                timeout_s=self.settings.prompt_wait_timeout_s,
                after_message_id=message_id,
            )
        except Exception as exc:  # noqa: BLE001 - reply, never kill polling
            log.warning("ask failed kind=%s", getattr(exc, "kind", type(exc).__name__))
            await self._reply(message, ERROR_TEXT)
            return

        if not reply:
            await self._reply(message, TIMEOUT_TEXT)
            return
        await self._remember(chat.get("id"), "assistant", reply)
        await self._reply(message, reply)

    async def _remember(self, chat_id: Any, role: str, content: str) -> None:
        key = self.chat_key(chat_id)
        try:
            await self.store.append_message(self.bot_slug, key, role, content)
            await self.store.prune_messages(
                self.bot_slug,
                key,
                keep=self.settings.bot_history_keep,
                days=self.settings.bot_history_days,
            )
        except Exception as exc:  # noqa: BLE001 - history never blocks a reply
            log.warning("history failed kind=%s", type(exc).__name__)

    async def _heartbeat(self) -> None:
        try:
            await self.store.heartbeat(self.bot_slug)
        except Exception as exc:  # noqa: BLE001 - heartbeat is best effort
            log.warning("heartbeat failed kind=%s", type(exc).__name__)

    async def _load_offset(self) -> int | None:
        try:
            return await self.store.get_offset(self.bot_slug)
        except Exception as exc:  # noqa: BLE001 - fresh start is fine
            log.warning("offset read failed kind=%s", type(exc).__name__)
            return None

    @staticmethod
    def _next_offset(update: Mapping[str, Any]) -> int | None:
        update_id = _int(update.get("update_id"))
        return None if update_id is None else update_id + 1

    async def poll_once(self, offset: int | None) -> int | None:
        """One getUpdates + handling pass; returns the new offset."""
        updates = await self.telegram.get_updates(offset)
        self.last_poll_ok_at = datetime.now(timezone.utc)
        self.last_conflict = False
        await self._heartbeat()
        for update in updates:
            try:
                await self.handle_update(update)
            except Exception as exc:  # noqa: BLE001 - one update must not kill polling
                log.warning("update failed kind=%s", type(exc).__name__)
            new_offset = self._next_offset(update)
            if new_offset is not None and (
                offset is None or new_offset > offset
            ):
                offset = new_offset
                try:
                    await self.store.set_offset(self.bot_slug, offset)
                except Exception as exc:  # noqa: BLE001
                    log.warning("offset persist failed kind=%s", type(exc).__name__)
        return offset

    async def run(self, stop: asyncio.Event | None = None) -> str:
        stop = stop or asyncio.Event()
        self.offset = await self._load_offset()
        await self._heartbeat()
        backoff = INITIAL_BACKOFF_S
        while not stop.is_set():
            try:
                self.offset = await self.poll_once(self.offset)
            except TelegramError as exc:
                if exc.kind == "auth":
                    log.error("telegram authentication failed; stopping poller")
                    return AUTH_ERROR
                if exc.kind == "conflict":
                    self.last_conflict = True
                    log.warning("telegram poll conflict; backing off 10s")
                    await self._sleep(CONFLICT_BACKOFF_S)
                    continue
                self.last_conflict = False
                wait = exc.retry_after if exc.retry_after is not None else backoff
                log.warning("telegram poll failed kind=%s; retrying", exc.kind)
                await self._sleep(min(max(float(wait), 1.0), MAX_BACKOFF_S))
                backoff = min(backoff * 2, MAX_BACKOFF_S)
            except Exception as exc:  # noqa: BLE001 - never log URLs/tokens
                self.last_conflict = False
                log.warning("telegram poll failed kind=%s; retrying", type(exc).__name__)
                await self._sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_S)
            else:
                backoff = INITIAL_BACKOFF_S
        return "stopped"


def _build(settings: Settings) -> tuple[Poller, PostgresStore, OpenCodeClient, TelegramClient]:
    store = PostgresStore(
        settings.database_url or "",
        min_size=settings.pg_pool_min,
        max_size=settings.pg_pool_max,
    )
    opencode = OpenCodeClient(
        settings.opencode_url,
        token=settings.opencode_token,
        password=settings.opencode_password,
        timeout=settings.opencode_timeout_s,
    )
    telegram = TelegramClient(
        settings.telegram_bot_token or "",
        api_base=settings.telegram_api_base,
        poll_timeout=settings.telegram_poll_timeout_s,
    )
    poller = Poller(
        settings,
        telegram=telegram,
        store=store,
        opencode=opencode,
    )
    return poller, store, opencode, telegram


async def _run(settings: Settings) -> str:
    poller, store, opencode, telegram = _build(settings)
    await store.open()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        return await poller.run(stop)
    finally:
        await store.close()
        await opencode.aclose()
        await telegram.aclose()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        reason = asyncio.run(_run(Settings.from_env()))
    except (RuntimeError, ValueError) as exc:
        log.error("poller configuration error: %s", exc)
        return 2
    return 1 if reason == AUTH_ERROR else 0


if __name__ == "__main__":
    raise SystemExit(main())
