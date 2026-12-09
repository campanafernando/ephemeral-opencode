"""Telegram Bot API notification provider.

Design rules:

* no secret is ever placed in a result, log line or ``repr``;
* retries are bounded and only for transient failures (429/5xx/transport);
* the outbound text is redacted and hard-limited to 4096 characters;
* failures return :class:`DeliveryResult` and never raise.
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from core.redact import redact

from .base import (
    MAX_MESSAGE_LENGTH,
    DeliveryResult,
    alert_text,
    env_bool,
    env_float,
    env_int,
    prepare_text,
    sleep_quietly,
    transport_error,
)

DEFAULT_API_BASE = "https://api.telegram.org"
DEFAULT_TIMEOUT = 5.0
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BACKOFF = 0.5

#: HTTP statuses worth retrying.  401/403/400/404 are permanent for this call.
RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})

REDACTED = "<REDACTED>"


class _HttpLogRedactionFilter(logging.Filter):
    """Defense in depth: httpx logs request URLs, which embed bot tokens."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def _install_http_log_redaction() -> None:
    for name in (
        "httpx",
        "httpcore",
        "httpcore.connection",
        "httpcore.http11",
        "httpcore.http2",
        "httpcore.proxy",
        "httpcore.socks",
    ):
        logger = logging.getLogger(name)
        if not any(isinstance(item, _HttpLogRedactionFilter) for item in logger.filters):
            logger.addFilter(_HttpLogRedactionFilter())


_install_http_log_redaction()


def _env(source: Mapping[str, str], name: str) -> str:
    return str(source.get(name) or "").strip()


@dataclass(frozen=True)
class TelegramConfig:
    """Configuration for the Telegram Bot API.  Contains secrets."""

    token: str = ""
    chat_id: str = ""
    api_base: str = DEFAULT_API_BASE
    timeout: float = DEFAULT_TIMEOUT
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    retry_backoff: float = DEFAULT_RETRY_BACKOFF
    disable_notification: bool = False
    max_length: int = MAX_MESSAGE_LENGTH

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "TelegramConfig":
        source = os.environ if env is None else env
        return cls(
            token=_env(source, "TELEGRAM_BOT_TOKEN"),
            chat_id=_env(source, "TELEGRAM_CHAT_ID"),
            api_base=(_env(source, "TELEGRAM_API_BASE") or DEFAULT_API_BASE).rstrip("/"),
            timeout=max(0.1, env_float(source.get("TELEGRAM_TIMEOUT"), DEFAULT_TIMEOUT)),
            max_attempts=max(1, env_int(source.get("TELEGRAM_MAX_ATTEMPTS"), DEFAULT_MAX_ATTEMPTS)),
            retry_backoff=max(
                0.0, env_float(source.get("TELEGRAM_RETRY_BACKOFF"), DEFAULT_RETRY_BACKOFF)
            ),
            disable_notification=env_bool(source.get("TELEGRAM_DISABLE_NOTIFICATION"), False),
            max_length=MAX_MESSAGE_LENGTH,
        )

    def validate(self) -> list[str]:
        """Return missing/invalid field names (never their values)."""
        problems: list[str] = []
        if not self.token:
            problems.append("TELEGRAM_BOT_TOKEN")
        if not self.chat_id:
            problems.append("TELEGRAM_CHAT_ID")
        if not self.api_base or not re.match(r"^https?://", self.api_base):
            problems.append("TELEGRAM_API_BASE")
        return problems

    def __repr__(self) -> str:  # noqa: D105 - explicit redaction is the point
        return (
            "TelegramConfig("
            f"token={REDACTED!r}, chat_id={REDACTED!r}, api_base={self.api_base!r}, "
            f"timeout={self.timeout!r}, max_attempts={self.max_attempts!r}, "
            f"retry_backoff={self.retry_backoff!r}, "
            f"disable_notification={self.disable_notification!r}, "
            f"max_length={self.max_length!r})"
        )

    __str__ = __repr__


def _retry_after_seconds(response: Any) -> Optional[float]:
    """Read Telegram's ``parameters.retry_after`` from a 429 body, if present."""
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - body may be empty/non-JSON
        return None
    if not isinstance(body, Mapping):
        return None
    parameters = body.get("parameters")
    value = (
        parameters.get("retry_after")
        if isinstance(parameters, Mapping)
        else body.get("retry_after")
    )
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    return seconds


class TelegramNotificationProvider:
    """Deliver alerts through ``POST /bot<token>/sendMessage``."""

    name = "telegram"

    def __init__(
        self,
        config: Optional[TelegramConfig] = None,
        *,
        client: Any = None,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self.config = config or TelegramConfig.from_env()
        # Explicit provider selection is the switch; validate() reports missing
        # credentials and send_text() returns config_error without I/O.
        self.enabled = True
        self._client = client
        self._sleep = sleep

    def validate(self) -> list[str]:
        return self.config.validate()

    def __repr__(self) -> str:
        return (
            f"TelegramNotificationProvider(name={self.name!r}, enabled={self.enabled!r}, "
            f"config={self.config!r})"
        )

    __str__ = __repr__

    # ------------------------------------------------------------------ #
    # delivery
    # ------------------------------------------------------------------ #
    def _endpoint(self) -> str:
        cfg = self.config
        return f"{cfg.api_base.rstrip('/')}/bot{cfg.token}/sendMessage"

    def send_text(self, text: str) -> DeliveryResult:
        """Send one message.  Never raises and never leaks token/chat id."""
        cfg = self.config
        problems = cfg.validate()
        if problems:
            return DeliveryResult(
                ok=False,
                reason="config_error",
                error="missing:" + ",".join(problems),
            )

        payload = {
            "chat_id": cfg.chat_id,
            "text": prepare_text(text, limit=min(cfg.max_length, MAX_MESSAGE_LENGTH)),
            "disable_web_page_preview": True,
            "disable_notification": bool(cfg.disable_notification),
        }
        url = self._endpoint()
        headers = {"Accept": "application/json"}

        owns_client = self._client is None
        active_client = self._client
        attempts = 0
        last_status: Optional[int] = None
        last_error = "send_failed"

        try:
            if active_client is None:
                import httpx

                active_client = httpx.Client(
                    timeout=httpx.Timeout(cfg.timeout, connect=min(2.0, cfg.timeout)),
                    follow_redirects=False,
                )

            for attempt in range(1, max(1, int(cfg.max_attempts)) + 1):
                attempts = attempt
                try:
                    response = active_client.post(
                        url, json=payload, headers=headers, timeout=cfg.timeout
                    )
                    status = int(getattr(response, "status_code", 0) or 0)
                    last_status = status
                    if 200 <= status < 300:
                        body: Any = None
                        try:
                            body = response.json()
                        except Exception:  # noqa: BLE001 - success does not depend on JSON
                            body = None
                        if isinstance(body, Mapping) and body.get("ok") is False:
                            # Telegram can report an application error with 2xx.
                            return DeliveryResult(
                                ok=False,
                                reason="send_failed",
                                attempts=attempt,
                                status_code=status,
                                error="api_error",
                            )
                        message_id = ""
                        if isinstance(body, Mapping):
                            result = body.get("result")
                            if isinstance(result, Mapping):
                                message_id = str(result.get("message_id") or "")[:128]
                        return DeliveryResult(
                            ok=True,
                            reason="sent",
                            attempts=attempt,
                            status_code=status,
                            message_id=message_id,
                        )
                    last_error = f"http_{status}"
                    if status in RETRY_STATUSES and attempt < cfg.max_attempts:
                        delay = (
                            _retry_after_seconds(response)
                            if status == 429
                            else None
                        )
                        if delay is None:
                            delay = cfg.retry_backoff * attempt
                        sleep_quietly(self._sleep, delay)
                        continue
                    return DeliveryResult(
                        ok=False,
                        reason="send_failed",
                        attempts=attempt,
                        status_code=status,
                        error=last_error,
                    )
                except Exception as exc:  # noqa: BLE001 - contract: never propagate
                    last_error = transport_error(exc)
                    if attempt < cfg.max_attempts:
                        sleep_quietly(self._sleep, cfg.retry_backoff * attempt)
                        continue
                    return DeliveryResult(
                        ok=False,
                        reason="send_failed",
                        attempts=attempt,
                        status_code=last_status,
                        error=last_error,
                    )
        except Exception as exc:  # noqa: BLE001 - client construction etc.
            return DeliveryResult(
                ok=False,
                reason="send_failed",
                attempts=attempts,
                status_code=last_status,
                error=transport_error(exc),
            )
        finally:
            if owns_client and active_client is not None:
                try:
                    active_client.close()
                except Exception:  # noqa: BLE001
                    pass

        return DeliveryResult(
            ok=False,
            reason="send_failed",
            attempts=attempts,
            status_code=last_status,
            error=last_error,
        )

    def send_alert(self, payload: Any) -> DeliveryResult:
        """Deliver ``payload`` (text or mapping) as one Telegram message."""
        try:
            text = alert_text(payload)
        except Exception as exc:  # noqa: BLE001
            return DeliveryResult(ok=False, reason="render_failed", error=type(exc).__name__)
        return self.send_text(text)


__all__ = [
    "DEFAULT_API_BASE",
    "RETRY_STATUSES",
    "TelegramConfig",
    "TelegramNotificationProvider",
]
