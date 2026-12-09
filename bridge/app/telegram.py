"""Minimal async Telegram Bot API client for the bridge poller.

Security properties:

* the token appears only in the request URL (a Bot API protocol requirement);
* no error, log line or ``repr`` includes the token or a chat id;
* failures are typed as ``auth|conflict|rate|network`` (plus ``api`` for
  unexpected client errors) so the poller never has to parse HTTP status.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping

import httpx

DEFAULT_API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096
REDACTED = "<REDACTED>"
_BOT_URL_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")


class TelegramError(Exception):
    """Safe transport error: never carries the URL, token or response body."""

    def __init__(
        self,
        kind: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        self.kind = kind
        self.status = status
        self.retry_after = retry_after
        super().__init__(kind)

    def __repr__(self) -> str:
        return "TelegramError(kind=%r, status=%r)" % (self.kind, self.status)


class _RedactionFilter(logging.Filter):
    def __init__(self, secret: str = "") -> None:
        super().__init__()
        self._secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - logging must never break the bot
            return True
        cleaned = message.replace(self._secret, REDACTED) if self._secret else message
        cleaned = _BOT_URL_RE.sub("bot" + REDACTED, cleaned)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def install_log_redaction(secret: str = "") -> None:
    """Defense in depth for httpx/httpcore request logs (they include the URL)."""
    for name in ("httpx", "httpcore", "httpcore.connection", "httpcore.http11"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, _RedactionFilter) for item in logger.filters):
            logger.addFilter(_RedactionFilter(secret))


def truncate(text: str, limit: int = MAX_MESSAGE_LENGTH) -> str:
    value = str(text or "")
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit <= 3:
        return value[:limit]
    return value[: limit - 3] + "..."


def _retry_after(response: Any) -> float | None:
    headers = getattr(response, "headers", None) or {}
    for key in ("retry-after", "Retry-After"):
        try:
            raw = headers.get(key)
        except Exception:  # noqa: BLE001 - defensive for odd mappings
            raw = None
        if raw is not None:
            try:
                return max(0.0, float(raw))
            except (TypeError, ValueError):
                break
    try:
        body = response.json()
    except Exception:  # noqa: BLE001
        body = None
    if isinstance(body, Mapping):
        params = body.get("parameters")
        if isinstance(params, Mapping):
            try:
                return max(0.0, float(params.get("retry_after")))
            except (TypeError, ValueError, AttributeError):
                return None
    return None


class TelegramClient:
    """Thin async Bot API client. Inject ``client`` for tests."""

    def __init__(
        self,
        token: str,
        *,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 10.0,
        poll_timeout: int = 25,
        client: Any = None,
    ) -> None:
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN is required")
        self._token = token
        self._api_base = (api_base or DEFAULT_API_BASE).rstrip("/")
        self._timeout = max(1.0, float(timeout))
        self._poll_timeout = max(1, min(50, int(poll_timeout)))
        self._client = client
        self._owns_client = client is None
        install_log_redaction(token)

    def __repr__(self) -> str:
        return "TelegramClient(api_base=%r, poll_timeout=%r)" % (
            self._api_base,
            self._poll_timeout,
        )

    __str__ = __repr__

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                await self._client.aclose()
            finally:
                self._client = None

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def _url(self, method: str) -> str:
        return "%s/bot%s/%s" % (self._api_base, self._token, method)

    async def _call(
        self,
        method: str,
        payload: Mapping[str, Any],
        *,
        http_timeout: float | None = None,
    ) -> Any:
        client = self._get_client()
        try:
            response = await client.post(
                self._url(method),
                json=dict(payload),
                headers={"Accept": "application/json"},
                timeout=http_timeout or self._timeout,
            )
        except httpx.HTTPError as exc:
            raise TelegramError("network") from None

        status = int(getattr(response, "status_code", 0) or 0)
        if status in (401, 403):
            raise TelegramError("auth", status=status) from None
        if status == 409:
            raise TelegramError("conflict", status=status) from None
        if status == 429:
            raise TelegramError(
                "rate", status=status, retry_after=_retry_after(response)
            ) from None
        if status >= 500:
            raise TelegramError("network", status=status) from None
        if not 200 <= status < 300:
            raise TelegramError("api", status=status) from None

        try:
            body = response.json()
        except ValueError:
            raise TelegramError("api", status=status) from None
        if not isinstance(body, Mapping) or body.get("ok") is False:
            raise TelegramError("api", status=status) from None
        return body.get("result")

    async def get_me(self) -> str:
        result = await self._call("getMe", {})
        if not isinstance(result, Mapping):
            raise TelegramError("api")
        username = str(result.get("username") or "").strip().lstrip("@")
        if not username:
            raise TelegramError("api")
        return username

    async def get_updates(self, offset: int | None = None) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "timeout": self._poll_timeout,
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = int(offset)
        result = await self._call(
            "getUpdates",
            payload,
            http_timeout=self._poll_timeout + 10.0,
        )
        if result is None:
            return []
        if not isinstance(result, list):
            raise TelegramError("api")
        return [item for item in result if isinstance(item, dict)]

    async def send_message(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": truncate(text, MAX_MESSAGE_LENGTH),
            "disable_web_page_preview": True,
        }
        if reply_to_message_id:
            payload["reply_to_message_id"] = int(reply_to_message_id)
            payload["allow_sending_without_reply"] = True
        result = await self._call("sendMessage", payload)
        if isinstance(result, Mapping):
            return str(result.get("message_id") or "")
        return ""
