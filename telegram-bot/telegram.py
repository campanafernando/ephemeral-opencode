"""Minimal Telegram Bot API client used by the long-polling bot.

Security properties:

* the token appears only in the request URL (a Bot API protocol requirement);
* no exception, log line or ``repr`` includes the token or chat id;
* HTTP calls have bounded retries (429/5xx/transport), never for 401/403/400;
* outgoing text is truncated before it reaches the API.
"""

from __future__ import annotations

import logging
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

DEFAULT_API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MEDIA_FIELDS = {
    "sendAudio": "audio",
    "sendVoice": "voice",
    "sendPhoto": "photo",
    "sendDocument": "document",
    "sendVideo": "video",
}
RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
REDACTED = "<REDACTED>"
_BOT_URL_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")


class TelegramError(Exception):
    """Safe transport error.  It never carries the URL, token or response body."""

    def __init__(
        self,
        kind: str,
        *,
        status_code: Optional[int] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        self.kind = kind
        self.status_code = status_code
        self.retry_after = retry_after
        parts = [kind]
        if status_code is not None:
            parts.append(f"http_{status_code}")
        super().__init__(":".join(parts))

    def __repr__(self) -> str:  # noqa: D105
        return f"TelegramError(kind={self.kind!r}, status_code={self.status_code!r})"


class _RedactionFilter(logging.Filter):
    def __init__(self, secret: str = "") -> None:
        super().__init__()
        self._secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - logging must never break the bot
            return True
        cleaned = message
        if self._secret:
            cleaned = cleaned.replace(self._secret, REDACTED)
        cleaned = _BOT_URL_RE.sub(f"bot{REDACTED}", cleaned)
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


def _retry_after(response: Any) -> Optional[float]:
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
    """Thin synchronous Bot API client.  Inject ``client`` for tests."""

    def __init__(
        self,
        *,
        token: str,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 10.0,
        poll_timeout: int = 25,
        max_attempts: int = 3,
        retry_backoff: float = 0.5,
        max_upload_bytes: int = MAX_UPLOAD_BYTES,
        client: Any = None,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self._token = token
        self._api_base = (api_base or DEFAULT_API_BASE).rstrip("/")
        self._timeout = max(1.0, float(timeout))
        self._poll_timeout = max(1, min(50, int(poll_timeout)))
        self._max_attempts = max(1, min(5, int(max_attempts)))
        self._retry_backoff = max(0.0, float(retry_backoff))
        self._max_upload_bytes = max(1_024, int(max_upload_bytes))
        self._sleep = sleep
        self._client = client
        self._owns_client = client is None
        install_log_redaction(token)

    # -- introspection --------------------------------------------------- #
    def __repr__(self) -> str:  # noqa: D105 - token is never rendered
        return (
            f"TelegramClient(api_base={self._api_base!r}, timeout={self._timeout!r}, "
            f"poll_timeout={self._poll_timeout!r})"
        )

    __str__ = __repr__

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def _url(self, method: str) -> str:
        return f"{self._api_base}/bot{self._token}/{method}"

    # -- transport ------------------------------------------------------- #
    def _call(
        self,
        method: str,
        payload: Mapping[str, Any],
        *,
        http_timeout: Optional[float] = None,
        max_attempts: Optional[int] = None,
    ) -> Any:
        client = self._get_client()
        attempts = max_attempts or self._max_attempts
        last: Optional[TelegramError] = None
        for attempt in range(1, attempts + 1):
            try:
                response = client.post(
                    self._url(method),
                    json=dict(payload),
                    headers={"Accept": "application/json"},
                    timeout=http_timeout or self._timeout,
                )
            except Exception as exc:  # noqa: BLE001 - mapped, never re-raised raw
                kind = "timeout" if _is_timeout(exc) else "network"
                last = TelegramError(kind)
                if attempt < attempts:
                    self._sleep(self._retry_backoff * attempt)
                    continue
                raise last from None

            status = int(getattr(response, "status_code", 0) or 0)
            if 200 <= status < 300:
                try:
                    body = response.json()
                except Exception:  # noqa: BLE001
                    raise TelegramError("invalid_response", status_code=status) from None
                if not isinstance(body, Mapping) or body.get("ok") is False:
                    raise TelegramError("api_error", status_code=status) from None
                return body.get("result")

            if status in (401, 403):
                raise TelegramError("auth", status_code=status) from None
            if status == 409:
                raise TelegramError("conflict", status_code=status) from None
            if status in RETRY_STATUSES:
                retry_after = _retry_after(response)
                last = TelegramError(
                    "rate_limit" if status == 429 else "server",
                    status_code=status,
                    retry_after=retry_after,
                )
                if attempt < attempts:
                    wait = retry_after if retry_after is not None else self._retry_backoff * attempt
                    self._sleep(min(max(wait, 0.0), 30.0))
                    continue
                raise last from None
            raise TelegramError("client", status_code=status) from None
        raise last or TelegramError("network")

    # -- API methods ----------------------------------------------------- #
    def get_me(self) -> str:
        result = self._call("getMe", {})
        if not isinstance(result, Mapping):
            raise TelegramError("invalid_response")
        username = str(result.get("username") or "").strip().lstrip("@")
        if not username:
            raise TelegramError("invalid_response")
        return username

    def get_updates(self, offset: Optional[int] = None) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "timeout": self._poll_timeout,
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = int(offset)
        result = self._call(
            "getUpdates",
            payload,
            http_timeout=self._poll_timeout + 10.0,
            max_attempts=1,
        )
        if result is None:
            return []
        if not isinstance(result, list):
            raise TelegramError("invalid_response")
        return [item for item in result if isinstance(item, dict)]

    def send_text(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_to_message_id: Optional[int] = None,
    ) -> str:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": truncate(text, MAX_MESSAGE_LENGTH),
            "disable_web_page_preview": True,
        }
        if reply_to_message_id:
            payload["reply_to_message_id"] = int(reply_to_message_id)
            payload["allow_sending_without_reply"] = True
        result = self._call("sendMessage", payload)
        if isinstance(result, Mapping):
            return str(result.get("message_id") or "")
        return ""

    # -- media ----------------------------------------------------------- #
    def get_file(self, file_id: str) -> dict[str, Any]:
        """Resolve a ``file_id`` to a short-lived ``file_path`` (metadata only)."""
        if not str(file_id or "").strip():
            raise TelegramError("invalid_request")
        result = self._call("getFile", {"file_id": str(file_id)})
        if not isinstance(result, Mapping):
            raise TelegramError("invalid_response")
        return dict(result)

    def download_file(
        self,
        file_path: str,
        dest: str | Path,
        *,
        max_bytes: int = MAX_UPLOAD_BYTES,
    ) -> Path:
        """Download a Bot API file to ``dest`` atomically; never logs the URL."""
        path = str(file_path or "").strip()
        if (
            not path
            or path.startswith("/")
            or "\\" in path
            or "://" in path
            or any(part in {"..", "."} for part in path.split("/"))
        ):
            raise TelegramError("invalid_request")
        limit = max(1_024, int(max_bytes))
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        client = self._get_client()
        url = f"{self._api_base}/file/bot{self._token}/{path}"
        last: Optional[TelegramError] = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = client.get(
                    url,
                    headers={"Accept": "application/octet-stream"},
                    timeout=self._timeout,
                )
            except Exception as exc:  # noqa: BLE001 - mapped, never raw
                last = TelegramError("timeout" if _is_timeout(exc) else "network")
                if attempt < self._max_attempts:
                    self._sleep(self._retry_backoff * attempt)
                    continue
                raise last from None
            status = int(getattr(response, "status_code", 0) or 0)
            if status == 200:
                content = getattr(response, "content", b"") or b""
                if len(content) > limit:
                    raise TelegramError("too_large", status_code=status) from None
                if not content:
                    raise TelegramError("empty", status_code=status) from None
                tmp = target.with_name(target.name + ".part")
                try:
                    tmp.write_bytes(content)
                    os.chmod(tmp, 0o600)
                    tmp.replace(target)
                finally:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                return target
            if status in (401, 403):
                raise TelegramError("auth", status_code=status) from None
            if status in RETRY_STATUSES:
                retry_after = _retry_after(response)
                last = TelegramError(
                    "rate_limit" if status == 429 else "server",
                    status_code=status,
                    retry_after=retry_after,
                )
                if attempt < self._max_attempts:
                    wait = retry_after if retry_after is not None else self._retry_backoff * attempt
                    self._sleep(min(max(wait, 0.0), 30.0))
                    continue
                raise last from None
            raise TelegramError("client", status_code=status) from None
        raise last or TelegramError("network")

    def _call_multipart(
        self,
        method: str,
        payload: Mapping[str, Any],
        *,
        file_field: str,
        file_path: Path,
        mime: str,
    ) -> Any:
        client = self._get_client()
        last: Optional[TelegramError] = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                with file_path.open("rb") as handle:
                    response = client.post(
                        self._url(method),
                        data={str(key): str(value) for key, value in payload.items()},
                        files={file_field: (file_path.name, handle, mime)},
                        headers={"Accept": "application/json"},
                        timeout=self._timeout,
                    )
            except Exception as exc:  # noqa: BLE001
                last = TelegramError("timeout" if _is_timeout(exc) else "network")
                if attempt < self._max_attempts:
                    self._sleep(self._retry_backoff * attempt)
                    continue
                raise last from None
            status = int(getattr(response, "status_code", 0) or 0)
            if 200 <= status < 300:
                try:
                    body = response.json()
                except Exception:  # noqa: BLE001
                    raise TelegramError("invalid_response", status_code=status) from None
                if not isinstance(body, Mapping) or body.get("ok") is False:
                    raise TelegramError("api_error", status_code=status) from None
                return body.get("result")
            if status in (401, 403):
                raise TelegramError("auth", status_code=status) from None
            if status == 409:
                raise TelegramError("conflict", status_code=status) from None
            if status in RETRY_STATUSES:
                retry_after = _retry_after(response)
                last = TelegramError(
                    "rate_limit" if status == 429 else "server",
                    status_code=status,
                    retry_after=retry_after,
                )
                if attempt < self._max_attempts:
                    wait = retry_after if retry_after is not None else self._retry_backoff * attempt
                    self._sleep(min(max(wait, 0.0), 30.0))
                    continue
                raise last from None
            raise TelegramError("client", status_code=status) from None
        raise last or TelegramError("network")

    def _send_media(
        self,
        method: str,
        path: str | Path,
        *,
        caption: str = "",
        **extra: Any,
    ) -> str:
        field = MEDIA_FIELDS.get(method)
        if field is None:
            raise TelegramError("invalid_request")
        source = Path(path)
        try:
            size = source.stat().st_size
        except OSError:
            raise TelegramError("invalid_file") from None
        if size <= 0 or size > self._max_upload_bytes:
            raise TelegramError("too_large" if size else "empty")
        payload: dict[str, Any] = {"chat_id": extra.pop("chat_id")}
        if caption:
            payload["caption"] = truncate(caption, 1024)
        for key, value in extra.items():
            if value is not None:
                payload[key] = value
        mime = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
        result = self._call_multipart(
            method,
            payload,
            file_field=field,
            file_path=source,
            mime=mime,
        )
        if isinstance(result, Mapping):
            return str(result.get("message_id") or "")
        return ""

    def send_audio(self, chat_id: str | int, path: str | Path, *, caption: str = "", duration: Optional[int] = None, performer: str = "", title: str = "") -> str:
        return self._send_media(
            "sendAudio",
            path,
            chat_id=chat_id,
            caption=caption,
            duration=duration,
            performer=performer or None,
            title=title or None,
        )

    def send_voice(self, chat_id: str | int, path: str | Path, *, caption: str = "", duration: Optional[int] = None) -> str:
        return self._send_media("sendVoice", path, chat_id=chat_id, caption=caption, duration=duration)

    def send_photo(self, chat_id: str | int, path: str | Path, *, caption: str = "") -> str:
        return self._send_media("sendPhoto", path, chat_id=chat_id, caption=caption)

    def send_document(self, chat_id: str | int, path: str | Path, *, caption: str = "") -> str:
        return self._send_media("sendDocument", path, chat_id=chat_id, caption=caption)

    def send_video(self, chat_id: str | int, path: str | Path, *, caption: str = "", duration: Optional[int] = None, width: Optional[int] = None, height: Optional[int] = None) -> str:
        return self._send_media(
            "sendVideo",
            path,
            chat_id=chat_id,
            caption=caption,
            duration=duration,
            width=width,
            height=height,
        )


def _is_timeout(exc: BaseException) -> bool:
    try:
        import httpx

        return isinstance(exc, httpx.TimeoutException)
    except Exception:  # noqa: BLE001
        name = type(exc).__name__.lower()
        return "timeout" in name


__all__ = [
    "DEFAULT_API_BASE",
    "MAX_MESSAGE_LENGTH",
    "MAX_UPLOAD_BYTES",
    "MEDIA_FIELDS",
    "TelegramClient",
    "TelegramError",
    "install_log_redaction",
    "truncate",
]
