"""Write-capable LinkedIn adapter over the existing personal API.

This adapter implements :class:`gateway.ports.LinkedInPort` by calling the
``/api/personal/*`` routes already served by ``backup-drive``:

* ``POST /api/personal/linkedin/search``
* ``POST /api/personal/posts/search``
* ``POST /api/personal/linkedin/apply/prepare``
* ``POST /api/personal/linkedin/apply/submit``
* ``GET  /api/personal/health``

``base_url`` is the backup-drive origin (``http://backup-drive...:8080``).  It
may also already end in ``/api/personal``; the adapter avoids double-prefixing.

Security contract
-----------------
The adapter is the **explicit write seam** for Assistant/backup-drive and for a
future Gateway ``browser_job`` executor.  The read-only
:class:`gateway.facade.Gateway` never exposes it.  It sends the personal API
Bearer token, disables redirects and environment proxies, bounds the response
size and maps every result to plain dictionaries.  Errors raised here contain a
fixed message plus an HTTP status only: never the base URL, job URL, request
body, profile data, token or upstream body.  ``repr`` never includes the token
or base URL.

``httpx`` is imported lazily so importing :mod:`gateway` remains dependency-free
for callers that only use the read-only facade.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..errors import GatewayError

DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RESPONSE_BYTES = 512 * 1024

PERSONAL_API_PREFIX = "/api/personal"
_SEARCH_PATH = "/linkedin/search"
_POSTS_PATH = "/posts/search"
_PREPARE_PATH = "/linkedin/apply/prepare"
_SUBMIT_PATH = "/linkedin/apply/submit"
_HEALTH_PATH = "/health"

_DELEGATE_METHODS = ("search", "search_posts", "prepare", "submit")


class LinkedInAdapterError(GatewayError):
    """Sanitized failure from the personal API or an injected adapter."""

    code = "linkedin_adapter_error"


# --------------------------------------------------------------------------- #
# Value helpers: every public result is plain, bounded data.
# --------------------------------------------------------------------------- #
def _text(value: object, limit: int) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        text = str(value)
    else:
        return ""
    return text.strip()[:limit]


def _clamp_int(value: object, minimum: int, maximum: int, default: int) -> int:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _mapping(value: object, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping")
    return dict(value)


def _job_dict(item: Mapping[Any, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, limit in (
        ("source", 50),
        ("source_job_id", 200),
        ("title", 300),
        ("company", 200),
        ("location", 200),
        ("url", 1000),
        ("posted_at", 64),
        ("salary", 100),
        ("channel", 50),
        ("description", 2000),
    ):
        if key in item:
            out[key] = _text(item.get(key), limit)
    if "remote" in item:
        out["remote"] = None if item.get("remote") is None else bool(item.get("remote"))
    if "easy_apply" in item:
        out["easy_apply"] = bool(item.get("easy_apply"))
    if "tags" in item:
        tags = item.get("tags")
        if isinstance(tags, (list, tuple)):
            out["tags"] = [tag for tag in (_text(raw, 80) for raw in tags[:50]) if tag]
        else:
            out["tags"] = []
    return out


def _post_dict(item: Mapping[Any, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, limit in (
        ("title", 300),
        ("url", 1000),
        ("company", 200),
        ("channel", 50),
        ("snippet", 1000),
        ("posted_at", 64),
    ):
        if key in item:
            out[key] = _text(item.get(key), limit)
    if "window_days" in item:
        try:
            out["window_days"] = int(item.get("window_days"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            out["window_days"] = None
    return out


_APPLY_TEXT_FIELDS = (
    ("status", 50),
    ("state", 50),
    ("reason", 100),
    ("job_url", 2000),
    ("selected_resume", 200),
    ("error", 100),
)
_APPLY_FLAG_FIELDS = ("confirmation_required", "submitted")
_APPLY_INT_FIELDS = ("modal_step", "modal_pages", "steps")
_APPLY_LIST_FIELDS = ("filled_fields", "unknown_fields")


def _apply_dict(item: Mapping[Any, Any], *, include_token: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, limit in _APPLY_TEXT_FIELDS:
        if key not in item:
            continue
        if key == "selected_resume":
            # Defensive basename: a delegated adapter must not leak a path.
            value = _text(item.get(key), limit)
            out[key] = value.replace("\\", "/").rsplit("/", 1)[-1][:limit]
        else:
            out[key] = _text(item.get(key), limit)
    for key in _APPLY_FLAG_FIELDS:
        if key in item:
            out[key] = bool(item.get(key))
    for key in _APPLY_INT_FIELDS:
        if key not in item:
            continue
        try:
            out[key] = int(item.get(key))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    for key in _APPLY_LIST_FIELDS:
        if key not in item:
            continue
        values = item.get(key)
        if not isinstance(values, (list, tuple)):
            out[key] = []
            continue
        out[key] = [value for value in (_text(raw, 200) for raw in values[:50]) if value]
    if include_token:
        token = item.get("confirmation_token")
        if isinstance(token, str) and token:
            out["confirmation_token"] = token[:4096]
    return out


def _safe_value(value: object, *, depth: int) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:500]
    if depth >= 3:
        return None
    if isinstance(value, Mapping):
        return {
            str(key)[:80]: _safe_value(raw, depth=depth + 1)
            for key, raw in list(value.items())[:50]
            if isinstance(key, str)
        }
    if isinstance(value, (list, tuple)):
        return [_safe_value(raw, depth=depth + 1) for raw in value[:50]]
    return None


def _health_dict(item: object) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        return {}
    return {
        str(key)[:80]: _safe_value(value, depth=0)
        for key, value in list(item.items())[:50]
        if isinstance(key, str)
    }


# --------------------------------------------------------------------------- #
# Adapter
# --------------------------------------------------------------------------- #
class PersonalApiLinkedInAdapter:
    """``LinkedInPort`` implementation over the backup-drive personal API.

    ``client`` may be either:

    * a real/injected HTTP client with ``stream`` (or ``request``), used with
      :class:`httpx.MockTransport` in tests; or
    * a high-level fake exposing ``search``/``search_posts``/``prepare``/
      ``submit`` (and optionally ``health``), which is delegated to directly.

    The token is held only for the Authorization header.  It is never included
    in ``repr``, exceptions or log output.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        client: object | None = None,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> None:
        base = str(base_url or "").strip().rstrip("/")
        if not base:
            raise ValueError("base_url is required")
        token_text = str(token or "").strip()
        if not token_text:
            raise ValueError("token is required")
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError):
            raise ValueError("timeout must be numeric") from None
        if timeout_value <= 0:
            raise ValueError("timeout must be positive")
        try:
            max_bytes = int(max_response_bytes)
        except (TypeError, ValueError):
            raise ValueError("max_response_bytes must be numeric") from None
        if max_bytes <= 0:
            raise ValueError("max_response_bytes must be positive")

        self._api_root = base if base.endswith(PERSONAL_API_PREFIX) else base + PERSONAL_API_PREFIX
        self._token = token_text
        self._timeout = timeout_value
        self._max_response_bytes = max_bytes
        self._owns_client = False

        if client is not None and all(
            callable(getattr(client, name, None)) for name in _DELEGATE_METHODS
        ):
            self._delegate: object | None = client
            self._client: object | None = None
        else:
            self._delegate = None
            self._client = client

    # -- public port ----------------------------------------------------
    def search(
        self,
        query: str,
        limit: int = 10,
        posted_within_days: int = 7,
    ) -> list[dict[str, Any]]:
        if self._delegate is not None:
            raw = self._delegate_call("search", query, limit, posted_within_days)
            return self._result_list(raw, _job_dict)
        payload = {
            "query": {
                "keywords": _text(query, 500),
                "limit": _clamp_int(limit, 1, 50, 10),
                "posted_within_days": _clamp_int(posted_within_days, 1, 365, 7),
            }
        }
        body = self._request("POST", _SEARCH_PATH, payload, allowed=(200,))
        return self._result_list(body, _job_dict)

    def search_posts(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        if self._delegate is not None:
            raw = self._delegate_call("search_posts", query, limit)
            return self._result_list(raw, _post_dict)
        payload = {
            "keywords": _text(query, 500),
            "limit": _clamp_int(limit, 1, 10, 5),
        }
        body = self._request("POST", _POSTS_PATH, payload, allowed=(200,))
        return self._result_list(body, _post_dict)

    def prepare(
        self,
        job_url: str,
        profile: Mapping[str, Any] | None = None,
        answers: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = _text(job_url, 4000)
        if not url:
            raise LinkedInAdapterError("job_url is required")
        profile_map = _mapping(profile, "profile")
        answers_map = _mapping(answers, "answers")
        if self._delegate is not None:
            raw = self._delegate_call("prepare", url, profile_map, answers_map)
        else:
            raw = self._request(
                "POST",
                _PREPARE_PATH,
                {"job_url": url, "profile": profile_map, "answers": answers_map},
                allowed=(200, 409),
            )
        return self._apply_result(raw, include_token=True)

    def submit(self, token: str) -> dict[str, Any]:
        token_text = _text(token, 4096)
        if not token_text:
            raise LinkedInAdapterError("confirmation token is required")
        if self._delegate is not None:
            raw = self._delegate_call("submit", token_text)
        else:
            raw = self._request(
                "POST",
                _SUBMIT_PATH,
                {"confirmation_token": token_text},
                allowed=(200, 409),
            )
        return self._apply_result(raw, include_token=False)

    def health(self) -> dict[str, Any]:
        if self._delegate is not None:
            method = getattr(self._delegate, "health", None)
            if not callable(method):
                raise LinkedInAdapterError("health is not available")
            return _health_dict(self._delegate_call("health"))
        body = self._request("GET", _HEALTH_PATH, allowed=(200,))
        return _health_dict(body)

    def close(self) -> None:
        """Close an HTTP client owned by this adapter (injected clients are kept)."""
        if self._owns_client and self._client is not None:
            close = getattr(self._client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - cleanup is best effort
                    pass
            self._client = None
            self._owns_client = False

    # -- internals ------------------------------------------------------
    def __repr__(self) -> str:
        if self._delegate is not None:
            client = "delegate"
        elif self._client is not None:
            client = "injected"
        else:
            client = "lazy"
        return (
            f"<{type(self).__name__} timeout={self._timeout:g} "
            f"max_response_bytes={self._max_response_bytes} client={client}>"
        )

    def _http_client(self) -> object:
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
            )
            self._owns_client = True
        return self._client

    def _delegate_call(self, name: str, *args: object) -> object:
        method = getattr(self._delegate, name, None)
        if not callable(method):
            raise LinkedInAdapterError("linkedin adapter is not usable")
        try:
            return method(*args)
        except LinkedInAdapterError:
            raise
        except Exception:  # noqa: BLE001 - never leak adapter internals
            raise LinkedInAdapterError("linkedin request failed") from None

    def _request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None = None,
        *,
        allowed: tuple[int, ...],
    ) -> dict[str, Any]:
        url = self._api_root + path
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }
        kwargs: dict[str, Any] = {"headers": headers}
        if payload is not None:
            kwargs["json"] = payload
        client = self._http_client()
        try:
            stream = getattr(client, "stream", None)
            if callable(stream):
                with stream(method, url, **kwargs) as response:
                    status = int(getattr(response, "status_code", 0))
                    self._check_status(status, allowed)
                    return self._decode(response)
            request = getattr(client, "request", None)
            if not callable(request):
                raise LinkedInAdapterError("linkedin client is not usable")
            response = request(method, url, **kwargs)
            status = int(getattr(response, "status_code", 0))
            self._check_status(status, allowed)
            return self._decode(response)
        except LinkedInAdapterError:
            raise
        except Exception:  # noqa: BLE001 - sanitize timeout/transport failures
            raise LinkedInAdapterError("linkedin request failed") from None

    @staticmethod
    def _check_status(status: int, allowed: tuple[int, ...]) -> None:
        if 300 <= status < 400:
            raise LinkedInAdapterError("linkedin redirect not allowed")
        if status not in allowed:
            raise LinkedInAdapterError(f"linkedin request failed (status {status})")

    def _decode(self, response: object) -> dict[str, Any]:
        raw = self._read_bounded(response)
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise LinkedInAdapterError("invalid response") from None
        if not isinstance(parsed, Mapping):
            raise LinkedInAdapterError("invalid response")
        return dict(parsed)

    def _read_bounded(self, response: object) -> bytes:
        chunks: list[bytes] = []
        total = 0
        try:
            iterator = response.iter_bytes()  # type: ignore[attr-defined]
        except AttributeError:
            content = getattr(response, "content", b"") or b""
            if len(content) > self._max_response_bytes:
                raise LinkedInAdapterError("response too large") from None
            return bytes(content)

        try:
            for chunk in iterator:
                if not isinstance(chunk, (bytes, bytearray)):
                    raise LinkedInAdapterError("invalid response")
                total += len(chunk)
                if total > self._max_response_bytes:
                    raise LinkedInAdapterError("response too large")
                chunks.append(bytes(chunk))
        except LinkedInAdapterError:
            raise
        except Exception:  # noqa: BLE001 - upstream stream failure
            raise LinkedInAdapterError("linkedin request failed") from None
        return b"".join(chunks)

    def _result_list(self, payload: object, mapper: Any) -> list[dict[str, Any]]:
        if isinstance(payload, Mapping):
            items = payload.get("results")
        else:
            items = payload
        if not isinstance(items, (list, tuple)):
            raise LinkedInAdapterError("invalid response")
        results: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            mapped = mapper(item)
            if mapped:
                results.append(mapped)
        return results

    def _apply_result(self, payload: object, *, include_token: bool) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise LinkedInAdapterError("invalid response")
        mapped = _apply_dict(payload, include_token=include_token)
        if not mapped.get("status"):
            raise LinkedInAdapterError("invalid response")
        return mapped


__all__ = ["LinkedInAdapterError", "PersonalApiLinkedInAdapter"]
