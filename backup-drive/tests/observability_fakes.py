"""Small deterministic fakes for the WAHA/observability tests.

Not a test module (no ``test_`` prefix).  No real phone, token or host.
"""

from __future__ import annotations

import json
from typing import Any, Optional

import httpx

FAKE_GROUP = "operator@example.com"
SYNTHETIC_PHONE = "+" + "9" * 13
TEST_API_KEY = "test-key"


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0):
        self.value = float(start)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += float(seconds)


class FakeRedis:
    """Minimal Redis subset used by state/dedupe: set(nx, ex), get, delete, ttl."""

    def __init__(self, clock: Optional[FakeClock] = None):
        self.clock = clock or FakeClock()
        self.data: dict[str, Any] = {}
        self.expires: dict[str, float] = {}
        self.calls: list[tuple[str, Any]] = []

    def _purge(self, key: str) -> None:
        deadline = self.expires.get(key)
        if deadline is not None and self.clock() >= deadline:
            self.data.pop(key, None)
            self.expires.pop(key, None)

    def set(self, key: str, value: Any, *, nx: bool = False, ex: Optional[int] = None) -> Any:
        self._purge(key)
        self.calls.append(("set", key))
        if nx and key in self.data:
            return None
        self.data[key] = value
        if ex is not None:
            self.expires[key] = self.clock() + int(ex)
        else:
            self.expires.pop(key, None)
        return True

    def get(self, key: str) -> Any:
        self._purge(key)
        self.calls.append(("get", key))
        return self.data.get(key)

    def delete(self, *keys: str) -> int:
        self.calls.append(("delete", keys))
        removed = 0
        for key in keys:
            if key in self.data:
                removed += 1
            self.data.pop(key, None)
            self.expires.pop(key, None)
        return removed

    def ttl(self, key: str) -> int:
        self._purge(key)
        if key not in self.data:
            return -2
        deadline = self.expires.get(key)
        if deadline is None:
            return -1
        return max(0, int(deadline - self.clock()))


class BrokenRedis:
    def set(self, *args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("redis down")

    def get(self, *args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("redis down")

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("redis down")


class FakeQueue:
    def __init__(self, *, fail: bool = False):
        self.enqueued: list[dict[str, Any]] = []
        self.fail = fail
        self.calls: list[tuple[str, dict[str, Any], Optional[str]]] = []

    def enqueue(self, task, payload=None, *, queue=None, countdown_seconds=None):
        if self.fail:
            raise ConnectionError("queue down")
        job_id = f"job-{len(self.enqueued) + 1}"
        self.calls.append((task, dict(payload or {}), queue))
        self.enqueued.append({"task": task, "payload": dict(payload or {}), "queue": queue, "job_id": job_id})
        return job_id


class FakeWahaClient:
    """httpx-compatible client returning queued status codes/exceptions."""

    def __init__(self, responses: Optional[list[Any]] = None):
        self.calls: list[dict[str, Any]] = []
        self.responses = list(responses or [])
        self.closed = False

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"url": url, **kwargs})
        spec = self.responses.pop(0) if self.responses else 201
        if isinstance(spec, BaseException):
            raise spec
        if isinstance(spec, int):
            request = httpx.Request("POST", url)
            return httpx.Response(spec, json={"id": "msg-fake"}, request=request)
        return spec

    def close(self) -> None:
        self.closed = True


class FakeHttpClient:
    """Fake for the health-check helper: URL -> response/exception."""

    def __init__(self, responses: dict[str, Any]):
        self.responses = dict(responses)
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> Any:
        self.calls.append({"url": url, **kwargs})
        spec = self.responses.get(url)
        if spec is None:
            request = httpx.Request("GET", url)
            return httpx.Response(200, json={"ok": True}, request=request)
        if isinstance(spec, BaseException):
            raise spec
        if isinstance(spec, int):
            request = httpx.Request("GET", url)
            return httpx.Response(spec, json={"ok": 200 <= spec < 300}, request=request)
        return spec

    def close(self) -> None:
        pass


class FakeStateStore:
    def __init__(self, state: Any = None):
        self.state = state
        self.saved: list[Any] = []

    def load(self, now: Any = None) -> Any:
        _ = now
        return self.state

    def save(self, state: Any, now: Any = None) -> None:
        _ = now
        self.saved.append(state)
        self.state = state


def json_response(status: int, body: Any, url: str = "http://test.local") -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("GET", url))


def decode(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return json.loads(value)
