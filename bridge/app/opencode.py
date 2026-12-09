"""Minimal OpenCode HTTP client: info, sessions, prompt, messages, wait."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx


class UpstreamError(Exception):
    def __init__(self, status: int, code: str = "upstream_error") -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class OpenCodeClient:
    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        password: str | None = None,
        timeout: float = 3.0,
    ) -> None:
        headers = {"Accept": "application/json"}
        auth: httpx.Auth | None = None
        if password:
            auth = httpx.BasicAuth("opencode", password)
        elif token:
            headers["Authorization"] = "Bearer %s" % token
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            headers=headers,
            auth=auth,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            response = await self._client.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise UpstreamError(503, "unreachable") from exc
        if not 200 <= response.status_code < 300:
            raise UpstreamError(response.status_code)
        return response

    async def _json(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        response = await self._request(method, path, **kw)
        try:
            data = response.json()
        except ValueError as exc:
            raise UpstreamError(502, "bad_json") from exc
        if not isinstance(data, dict):
            raise UpstreamError(502, "bad_json")
        return data

    async def info(self) -> dict[str, Any]:
        return await self._json("GET", "/api/info")

    @staticmethod
    def _model_ref(model: Any) -> dict[str, Any]:
        if isinstance(model, dict):
            return model
        raw = str(model or "").strip()
        if "/" in raw:
            provider, model_id = raw.split("/", 1)
            return {"providerID": provider, "id": model_id}
        return {"providerID": "opencode-go", "id": raw}

    async def create_session(
        self,
        *,
        session_id: str,
        directory: str,
        model: str,
        agent: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "id": session_id,
            "location": {"directory": directory},
            "metadata": metadata or {},
        }
        if not _blank(agent):
            body["agent"] = agent
        if not _blank(model):
            body["model"] = self._model_ref(model)
        return await self._json("POST", "/api/session", json=body)

    async def prompt(
        self,
        *,
        session_id: str,
        message_id: str,
        text: str,
        delivery: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"id": message_id, "text": text}
        if delivery:
            body["delivery"] = delivery
        if metadata:
            body["metadata"] = metadata
        return await self._json(
            "POST", "/api/session/%s/prompt" % session_id, json=body
        )

    async def messages(self, session_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        """Return projected messages, oldest first (v1 and v2 shapes)."""
        path = "/api/session/%s/message" % session_id
        response = await self._request(
            "GET", path, params={"limit": str(max(1, min(int(limit), 200)))}
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError(502, "bad_json") from exc
        return _sorted(_messages_from(payload))

    async def wait(self, session_id: str, *, timeout_s: float = 120.0) -> None:
        """Block until the session agent loop is idle (experimental endpoint)."""
        timeout = max(1.0, min(float(timeout_s), 300.0))
        await self._request(
            "POST",
            "/api/experimental/session/%s/wait" % session_id,
            timeout=timeout + 5.0,
        )

    async def wait_for_reply(
        self,
        *,
        session_id: str,
        timeout_s: float = 120.0,
        after_message_id: str | None = None,
        before_ids: set[str] | None = None,
        poll_interval_s: float = 1.0,
    ) -> str | None:
        """Wait, then poll messages for an assistant reply to this prompt."""
        deadline = time.monotonic() + max(1.0, float(timeout_s))
        wait_ok = True
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if wait_ok:
                try:
                    await self.wait(session_id, timeout_s=remaining)
                except UpstreamError as exc:
                    if exc.status in (404, 405):
                        wait_ok = False
                    else:
                        raise
            messages = await self.messages(session_id, limit=100)
            text = _assistant_reply(
                messages,
                after_message_id=after_message_id,
                before_ids=before_ids,
            )
            if text:
                return text
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            await asyncio.sleep(min(max(0.05, poll_interval_s), remaining))


def _blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, (dict, list, tuple, set)) and not value


def _message_info(message: dict[str, Any]) -> dict[str, Any]:
    info = message.get("info")
    return info if isinstance(info, dict) else message


def message_id(message: dict[str, Any]) -> str | None:
    for value in (_message_info(message).get("id"), message.get("id")):
        if isinstance(value, str) and value:
            return value
    return None


def message_role(message: dict[str, Any]) -> str:
    info = _message_info(message)
    for key in ("role", "type"):
        value = info.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def message_text(message: dict[str, Any]) -> str:
    """Extract plain text from v1 parts or v2 typed content."""
    chunks: list[str] = []
    info = _message_info(message)
    containers = [message] if info is message else [message, info]
    for container in containers:
        parts = container.get("parts")
        if isinstance(parts, list):
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if part.get("type") not in (None, "text"):
                    continue
                value = part.get("text")
                if isinstance(value, str) and value:
                    chunks.append(value)
        content = container.get("content")
        if isinstance(content, str):
            chunks.append(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict) or part.get("type") not in (None, "text"):
                    continue
                value = part.get("text")
                if isinstance(value, str) and value:
                    chunks.append(value)
        elif isinstance(content, dict):
            value = content.get("text")
            if isinstance(value, str) and value:
                chunks.append(value)
        value = container.get("text")
        if isinstance(value, str) and value:
            chunks.append(value)
    return "\n".join(chunks).strip()


def _created_ms(message: dict[str, Any]) -> float | None:
    time_info = _message_info(message).get("time")
    value = time_info.get("created") if isinstance(time_info, dict) else None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _messages_from(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("messages", "data"):
            items = data.get(key)
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
    return []


def _sorted(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(item: tuple[int, dict[str, Any]]) -> tuple[int, float, int]:
        index, message = item
        created = _created_ms(message)
        return (0, created, index) if created is not None else (1, 0.0, index)

    return [message for _, message in sorted(enumerate(messages), key=key)]


def _assistant_reply(
    messages: list[dict[str, Any]],
    *,
    after_message_id: str | None,
    before_ids: set[str] | None,
) -> str | None:
    if after_message_id is not None:
        position = next(
            (
                index
                for index, message in enumerate(messages)
                if message_id(message) == after_message_id
            ),
            None,
        )
        if position is None:
            return None
        messages = messages[position + 1 :]
    if before_ids:
        messages = [m for m in messages if message_id(m) not in before_ids]
    for message in reversed(messages):
        if message_role(message) != "assistant":
            continue
        text = message_text(message)
        if text:
            return text
    return None


def session_id_from(payload: dict[str, Any]) -> str | None:
    for key in ("id", "sessionID", "session_id"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    session = payload.get("session")
    if isinstance(session, dict):
        value = session.get("id")
        if isinstance(value, str) and value:
            return value
    return None
