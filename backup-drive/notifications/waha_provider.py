"""Adapter that exposes the existing WAHA client as a notification provider.

The WAHA transport/retry logic lives in :mod:`waha` and is intentionally
**not** duplicated here.  This module only maps ``WahaResult`` to
``DeliveryResult`` and supports the provider payload shape.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

import waha

from .base import DeliveryResult, alert_text


class WahaNotificationProvider:
    """Wrap :mod:`waha` behind the :class:`NotificationProvider` contract."""

    name = "waha"

    def __init__(
        self,
        config: Optional[waha.WahaConfig] = None,
        *,
        client: Any = None,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self.config = config or waha.WahaConfig.from_env()
        self.enabled = bool(self.config.enabled)
        self._client = client
        self._sleep = sleep

    def validate(self) -> list[str]:
        return self.config.validate()

    def __repr__(self) -> str:
        return (
            f"WahaNotificationProvider(name={self.name!r}, enabled={self.enabled!r}, "
            f"config={self.config!r})"
        )

    __str__ = __repr__

    def send_text(self, text: str) -> DeliveryResult:
        if not self.enabled:
            return DeliveryResult(ok=True, skipped=True, reason="flag_off")
        result = waha.send_text(
            text,
            config=self.config,
            client=self._client,
            sleep=self._sleep,
        )
        return _to_delivery_result(result)

    def send_alert(self, payload: Any) -> DeliveryResult:
        if not self.enabled:
            return DeliveryResult(ok=True, skipped=True, reason="flag_off")
        try:
            text = alert_text(payload, limit=4000)
        except Exception as exc:  # noqa: BLE001
            return DeliveryResult(ok=False, reason="render_failed", error=type(exc).__name__)
        return self.send_text(text)


def _to_delivery_result(result: Any) -> DeliveryResult:
    data = result.to_dict() if hasattr(result, "to_dict") else {}
    return DeliveryResult(
        ok=bool(data.get("ok")),
        skipped=bool(data.get("skipped", False)),
        reason=str(data.get("reason") or ""),
        attempts=int(data.get("attempts") or 0),
        status_code=data.get("status_code"),
        message_id=str(data.get("message_id") or ""),
        error=str(data.get("error") or ""),
    )


__all__ = ["WahaNotificationProvider"]
