"""OpenAI-compatible client for the OpenCode inference endpoint.

Endpoint: ``POST {base}/chat/completions`` (a full endpoint ending in
``/chat/completions`` is also accepted).  The MVP is non-streaming.

No message, API key or response body is ever logged or embedded in an
exception.  Retries are bounded and only for 429/5xx/408/425/transport.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class LLMError(Exception):
    """Safe provider error (kind/status only)."""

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
        return f"LLMError(kind={self.kind!r}, status_code={self.status_code!r})"


class LLMAuthError(LLMError):
    """401/403 from the provider; asking the operator to fix credentials."""


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str = ""
    usage: Mapping[str, Any] | None = None
    # OpenAI-compatible tool calls, kept opaque so callers can echo them back
    # in the next assistant message.  Empty for plain text responses.
    tool_calls: tuple[Mapping[str, Any], ...] = ()


def _retry_after(response: Any) -> Optional[float]:
    headers = getattr(response, "headers", None) or {}
    try:
        raw = headers.get("retry-after") or headers.get("Retry-After")
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for part in content:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, Mapping):
                value = part.get("text")
                if isinstance(value, str):
                    chunks.append(value)
        return "\n".join(chunks)
    return ""


def _is_timeout(exc: BaseException) -> bool:
    try:
        import httpx

        return isinstance(exc, httpx.TimeoutException)
    except Exception:  # noqa: BLE001
        return "timeout" in type(exc).__name__.lower()


class LLMClient:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        session_id: str = "",
        timeout: float = 75.0,
        max_attempts: int = 3,
        max_output_tokens: int = 700,
        temperature: float = 0.2,
        retry_backoff: float = 0.75,
        client: Any = None,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._base_url = (base_url or "").rstrip("/")
        self._model = model
        self._session_id = (session_id or "").strip()
        self._timeout = max(5.0, float(timeout))
        self._max_attempts = max(1, min(5, int(max_attempts)))
        self._max_output_tokens = max(64, int(max_output_tokens))
        self._temperature = float(temperature)
        self._retry_backoff = max(0.0, float(retry_backoff))
        self._client = client
        self._owns_client = client is None
        self._sleep = sleep

    def __repr__(self) -> str:  # noqa: D105 - API key is never rendered
        return (
            f"LLMClient(base_url={self._base_url!r}, model={self._model!r}, "
            f"timeout={self._timeout!r})"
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
                timeout=httpx.Timeout(self._timeout, connect=min(10.0, self._timeout)),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def _endpoint(self) -> str:
        if self._base_url.endswith("/chat/completions"):
            return self._base_url
        return f"{self._base_url}/chat/completions"

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Optional[Sequence[Mapping[str, Any]]] = None,
        tool_choice: Optional[str] = None,
    ) -> LLMResult:
        if not self._api_key:
            raise LLMAuthError("auth")
        if not messages:
            raise LLMError("invalid_request")
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [dict(item) for item in messages],
            "max_tokens": self._max_output_tokens,
            "temperature": self._temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = [dict(item) for item in tools]
            if tool_choice:
                payload["tool_choice"] = str(tool_choice)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "telegram-bot/1.0",
        }
        if self._session_id:
            headers["x-opencode-session"] = self._session_id
        client = self._get_client()
        last: Optional[LLMError] = None

        for attempt in range(1, self._max_attempts + 1):
            try:
                response = client.post(
                    self._endpoint(),
                    json=payload,
                    headers=headers,
                    timeout=self._timeout,
                )
            except Exception as exc:  # noqa: BLE001 - never leak the raw exception
                last = LLMError("timeout" if _is_timeout(exc) else "network")
                if attempt < self._max_attempts:
                    self._sleep(self._retry_backoff * attempt)
                    continue
                raise last from None

            status = int(getattr(response, "status_code", 0) or 0)
            if 200 <= status < 300:
                return self._parse(response)

            if status in (401, 403):
                raise LLMAuthError("auth", status_code=status) from None
            if status == 429:
                retry_after = _retry_after(response)
                last = LLMError(
                    "rate_limit", status_code=status, retry_after=retry_after
                )
                if attempt < self._max_attempts:
                    wait = retry_after if retry_after is not None else self._retry_backoff * attempt
                    self._sleep(min(max(wait, 0.0), 30.0))
                    continue
                raise last from None
            if status in RETRY_STATUSES:
                last = LLMError("server", status_code=status)
                if attempt < self._max_attempts:
                    self._sleep(self._retry_backoff * attempt)
                    continue
                raise last from None
            raise LLMError("client", status_code=status) from None

        raise last or LLMError("network")

    def _parse(self, response: Any) -> LLMResult:
        try:
            raw = response.content
        except Exception:  # noqa: BLE001
            raw = b""
        if raw and len(raw) > MAX_RESPONSE_BYTES:
            raise LLMError("too_large")
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            raise LLMError("invalid_response") from None
        if not isinstance(body, Mapping):
            raise LLMError("invalid_response")
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("empty")
        first = choices[0]
        message = first.get("message") if isinstance(first, Mapping) else None
        if not isinstance(message, Mapping):
            raise LLMError("invalid_response")
        text = _content_text(message.get("content")).strip()
        tool_calls: list[Mapping[str, Any]] = []
        raw_calls = message.get("tool_calls")
        if isinstance(raw_calls, list):
            for item in raw_calls:
                if not isinstance(item, Mapping):
                    continue
                function = item.get("function")
                if not isinstance(function, Mapping):
                    continue
                if not str(function.get("name") or "").strip():
                    continue
                tool_calls.append(dict(item))
        if not text and not tool_calls:
            raise LLMError("empty")
        usage = body.get("usage")
        return LLMResult(
            text=text,
            model=str(body.get("model") or self._model),
            usage=usage if isinstance(usage, Mapping) else None,
            tool_calls=tuple(tool_calls),
        )


__all__ = ["LLMAuthError", "LLMClient", "LLMError", "LLMResult"]
