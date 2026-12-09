"""Sanitized HTTP client for the personal-ops LinkedIn endpoints.

The bot only talks to a small, flag-gated surface:

* ``POST /linkedin/search``
* ``POST /linkedin/apply/prepare``
* ``POST /linkedin/apply/submit``

The base URL is normalized so both ``http://host:8080`` and
``http://host:8080/api/personal`` work.  Authentication is a Bearer token read
from ``PERSONAL_OPS_TOKEN``; it is never rendered by ``repr``/``str`` and never
copied into an exception.

No connection is opened at import time or in ``__init__``: ``httpx`` is imported
lazily and callers may inject a client (``httpx.MockTransport`` in tests).  The
client never follows redirects, ignores proxy environment variables and rejects
response bodies larger than 1 MiB.  Failures are reduced to
:class:`PersonalOpsError` carrying only a stable ``kind`` and optional HTTP
status; response bodies, URLs and tokens are never embedded.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Optional

DEFAULT_TIMEOUT = 15.0
MAX_RESPONSE_BYTES = 1_048_576
DEFAULT_SEARCH_LIMIT = 5
MAX_SEARCH_LIMIT = 50
DEFAULT_PERSONAL_PREFIX = "/api/personal"


class PersonalOpsError(Exception):
    """Sanitized personal-ops failure (no URL, token or response body).

    ``kind`` and ``status`` keep their historical meaning.  ``reason`` is an
    optional short machine token extracted from a small JSON error body (for
    example ``no_easy_apply``, ``captcha``, ``ambiguous_state``,
    ``unknown_required_question``, ``login``, ``checkpoint`` on HTTP 409);
    it is sanitized, never raw response content, and never part of ``str``.
    """

    def __init__(
        self,
        kind: str,
        status: Optional[int] = None,
        reason: Optional[str] = None,
        unknown_fields: Optional[Sequence[str]] = None,
    ) -> None:
        self.kind = str(kind or "error")
        self.status = int(status) if status is not None else None
        self.reason = _sanitize_reason(reason)
        self.unknown_fields = _sanitize_unknown_fields(unknown_fields)
        message = f"personal_ops_{self.kind}"
        if self.status is not None:
            message = f"{message}:http_{self.status}"
        super().__init__(message)

    @property
    def status_code(self) -> Optional[int]:
        """Alias used by callers that think in HTTP status codes."""
        return self.status

    def __repr__(self) -> str:  # noqa: D105 - body/token are never stored
        return (
            f"PersonalOpsError(kind={self.kind!r}, status={self.status!r}, "
            f"reason={self.reason!r})"
        )


# --------------------------------------------------------------------------- #
# small normalization helpers
# --------------------------------------------------------------------------- #
def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    return ""


def _pick(data: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _as_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _opt_bool(value: object) -> Optional[bool]:
    if value is None or str(value).strip() == "":
        return None
    return _as_bool(value)


def _clamp_int(value: object, minimum: int, maximum: int, default: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def _int_or_none(value: object) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _tuple_text(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items: Any = [value]
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = value
    else:
        return ()
    cleaned: list[str] = []
    for item in items:
        text = _text(item)
        if text and text not in cleaned:
            cleaned.append(text[:120])
    return tuple(cleaned[:40])


def _merge_envelope(raw: Any) -> dict[str, Any]:
    """Flatten one level of ``data``/``application``/``result``/``job`` wrappers.

    Outer keys are kept unless the nested object overrides them.  This tolerates
    both flat responses and the common ``{"application": {"job": {...}}}``
    shape without trusting arbitrary nesting depth.
    """

    if not isinstance(raw, Mapping):
        return {}
    data = dict(raw)
    for key in ("data", "application", "prepared", "submission", "result", "job"):
        nested = data.get(key)
        if isinstance(nested, Mapping):
            merged = {item: value for item, value in data.items() if item != key}
            merged.update(dict(nested))
            data = merged
    return data


def _search_items(body: Any) -> list[Any]:
    """Return raw job objects from flat or enveloped search responses."""

    if isinstance(body, list):
        return list(body)
    if not isinstance(body, Mapping):
        return []
    for key in ("jobs", "items", "results", "data"):
        value = body.get(key)
        if isinstance(value, list):
            return list(value)
        if isinstance(value, Mapping):
            nested = _search_items(value)
            if nested:
                return nested
    job = body.get("job")
    if isinstance(job, Mapping):
        return [job]
    if isinstance(body.get("url"), str) or isinstance(body.get("job_url"), str):
        return [body]
    return []


def _job_card(raw: Any) -> "JobCard":
    data = _merge_envelope(raw)
    job = data.get("job")
    if isinstance(job, Mapping):
        merged = dict(data)
        merged.pop("job", None)
        merged.update(dict(job))
        data = merged
    return JobCard(
        url=_text(_pick(data, "url", "job_url", "jobUrl", "link", "href")),
        title=_text(_pick(data, "title", "job_title", "jobTitle", "role", "name")),
        company=_text(
            _pick(data, "company", "company_name", "companyName", "employer")
        ),
        location=_text(_pick(data, "location", "place", "geo")),
        remote=_opt_bool(_pick(data, "remote", "is_remote", "isRemote")),
        easy_apply=_as_bool(
            _pick(data, "easy_apply", "easyApply", "is_easy_apply"), False
        ),
        channel=_text(_pick(data, "channel", "application_channel")),
        salary=_text(
            _pick(data, "salary", "salary_text", "salaryText", "compensation")
        ),
        job_id=_text(
            _pick(data, "job_id", "jobId", "id", "source_job_id", "sourceJobId")
        ),
        posted=_text(
            _pick(data, "posted", "posted_at", "postedAt", "date", "published")
        ),
        snippet=_text(_pick(data, "snippet", "summary", "description")),
    )


_REASON_TOKEN_RE = re.compile(r"[^a-z0-9_.\-]+")
MAX_REASON_CHARS = 64

# Keys probed (in order) for a machine-readable reason inside a JSON error
# body; only short scalar tokens are kept, never raw response content.
# ``reason`` wins over a nested ``detail``/``data`` envelope, which in turn
# wins over a generic ``code`` (FastAPI bodies often carry a ``code`` too).
_REASON_KEYS = ("reason",)
_CODE_KEYS = ("code",)
_NESTED_ERROR_KEYS = ("detail", "data")
_MAX_REASON_DEPTH = 3


def _sanitize_reason(value: object) -> Optional[str]:
    """Reduce ``value`` to a short lowercase token or ``None``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        return None
    token = _REASON_TOKEN_RE.sub("", text.strip().lower())
    if not token:
        return None
    return token[:MAX_REASON_CHARS]


def _sanitize_unknown_fields(value: object) -> tuple[str, ...]:
    """Keep at most three human-safe required-field labels (no raw body)."""

    if not isinstance(value, (list, tuple)):
        return ()
    labels: list[str] = []
    for item in value:
        text = _text(item)
        if not text:
            continue
        cleaned = re.sub(r"[^\w ?.,:/()'_-]+", " ", text, flags=re.UNICODE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()[:120]
        if cleaned and cleaned not in labels:
            labels.append(cleaned)
        if len(labels) >= 3:
            break
    return tuple(labels)


def _extract_reason(body: Any, depth: int = 0) -> Optional[str]:
    """Pull a sanitized ``reason`` token out of a JSON error body, if any."""
    if not isinstance(body, Mapping) or depth > _MAX_REASON_DEPTH:
        return None
    for key in _REASON_KEYS:
        reason = _sanitize_reason(body.get(key))
        if reason:
            return reason
    for key in _NESTED_ERROR_KEYS:
        nested = body.get(key)
        if isinstance(nested, Mapping):
            reason = _extract_reason(nested, depth + 1)
            if reason:
                return reason
    for key in _CODE_KEYS:
        reason = _sanitize_reason(body.get(key))
        if reason:
            return reason
    return None


def _safe_error_body(response: Any) -> Any:
    """Best-effort JSON parse of an error body; never raises, never echoed."""
    try:
        content = getattr(response, "content", None)
        if content is not None and len(content) > MAX_RESPONSE_BYTES:
            return None
    except Exception:  # noqa: BLE001 - size check is best-effort
        pass
    try:
        return response.json()
    except Exception:  # noqa: BLE001 - provider body is not echoed
        return None


def _extract_unknown_fields(body: Any) -> tuple[str, ...]:
    if not isinstance(body, Mapping):
        return ()
    try:
        data = _merge_envelope(body)
    except Exception:  # noqa: BLE001 - error body is untrusted
        data = body
    raw = _pick(data, "unknown_fields", "unknownFields", "pending_fields")
    return _sanitize_unknown_fields(raw)


def _status_error(status: int, body: Any = None) -> PersonalOpsError:
    reason: Optional[str] = None
    if status == 401:
        kind = "unauthorized"
    elif status == 403:
        kind = "forbidden"
    elif status == 404:
        kind = "not_found"
    elif status == 409:
        kind = "conflict"
        # Only HTTP 409 carries a machine-readable reason; keep kind/status
        # unchanged for backwards compatibility.
        reason = _extract_reason(body)
    elif status == 410:
        kind = "expired"
    elif status in (400, 413, 422):
        kind = "invalid_request"
    elif status in (408, 504):
        kind = "timeout"
    elif status == 429:
        kind = "rate_limit"
    elif status == 503:
        kind = "unavailable"
    elif 500 <= status < 600:
        kind = "server"
    elif 300 <= status < 400:
        kind = "redirect"
    else:
        kind = f"http_{status}"
    unknown_fields = _extract_unknown_fields(body) if status == 409 else ()
    return PersonalOpsError(
        kind, status, reason=reason, unknown_fields=unknown_fields
    )


def _is_timeout(exc: BaseException) -> bool:
    try:
        import httpx

        return isinstance(exc, httpx.TimeoutException)
    except Exception:  # noqa: BLE001 - httpx is optional at import time
        return "timeout" in type(exc).__name__.lower()


# --------------------------------------------------------------------------- #
# models
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class JobCard:
    """Compact, secret-free job listing shown as one Telegram card."""

    url: str = ""
    title: str = ""
    company: str = ""
    location: str = ""
    remote: Optional[bool] = None
    easy_apply: bool = False
    channel: str = ""
    salary: str = ""
    job_id: str = ""
    posted: str = ""
    snippet: str = ""


@dataclass(frozen=True)
class PreparedApplication:
    """Result of ``prepare``: an application stopped at the preview page."""

    status: str = ""
    state: str = ""
    reason: str = ""
    channel: str = ""
    job_url: str = ""
    title: str = ""
    company: str = ""
    location: str = ""
    selected_resume: str = ""
    filled_fields: tuple[str, ...] = ()
    unknown_fields: tuple[str, ...] = ()
    steps: int = 0
    modal_step: Optional[int] = None
    modal_pages: Optional[int] = None
    confirmation_required: bool = False
    # Capability token is intentionally excluded from repr/equality.
    confirmation_token: str = field(default="", repr=False, compare=False)

    @property
    def preview_ready(self) -> bool:
        if self.confirmation_token:
            return True
        return self.status in {"preview_ready", "preview"}

    @property
    def needs_human(self) -> bool:
        return self.status in {"needs_human", "uncertain"} or (
            not self.confirmation_token and not self.preview_ready
        )


@dataclass(frozen=True)
class SubmitResult:
    """Result of ``submit``: no capability token is retained."""

    status: str = ""
    state: str = ""
    reason: str = ""
    submitted: bool = False
    job_url: str = ""
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.submitted or self.status == "submitted"

    @property
    def success(self) -> bool:
        return self.ok

    @property
    def uncertain(self) -> bool:
        return self.status == "uncertain"


def _submit_from_data(data: Mapping[str, Any]) -> SubmitResult:
    status = _text(_pick(data, "status", "state"))
    submitted = _as_bool(
        _pick(data, "submitted", "success", "ok"), False
    ) or status == "submitted"
    return SubmitResult(
        status=status,
        state=_text(_pick(data, "state", "status")),
        reason=_text(_pick(data, "reason", "code")),
        submitted=submitted,
        job_url=_text(_pick(data, "job_url", "jobUrl", "url")),
        message=_text(_pick(data, "message", "detail")),
    )


def _prepared_from_data(data: Mapping[str, Any]) -> PreparedApplication:
    """Build a PreparedApplication from either apply endpoint's response."""

    return PreparedApplication(
        status=_text(_pick(data, "status", "state")),
        state=_text(_pick(data, "state", "status")),
        reason=_text(_pick(data, "reason", "code")),
        channel=_text(_pick(data, "channel", "apply_channel")),
        job_url=_text(_pick(data, "job_url", "jobUrl", "url")),
        title=_text(_pick(data, "title", "job_title", "jobTitle", "role")),
        company=_text(
            _pick(data, "company", "company_name", "companyName", "employer")
        ),
        location=_text(_pick(data, "location", "place", "geo")),
        selected_resume=_text(
            _pick(data, "selected_resume", "selectedResume", "resume")
        ),
        filled_fields=_tuple_text(_pick(data, "filled_fields", "filledFields")),
        unknown_fields=_tuple_text(
            _pick(data, "unknown_fields", "unknownFields", "pending_fields")
        ),
        steps=_int_or_none(_pick(data, "steps")) or 0,
        modal_step=_int_or_none(_pick(data, "modal_step", "modalStep")),
        modal_pages=_int_or_none(_pick(data, "modal_pages", "modalPages")),
        confirmation_required=_as_bool(
            _pick(data, "confirmation_required", "confirmationRequired"), False
        ),
        confirmation_token=_text(
            _pick(
                data,
                "confirmation_token",
                "confirmationToken",
                "token",
                "capability_token",
            )
        ),
    )


class PersonalOpsClient:
    """Small client for the flag-gated personal-ops LinkedIn surface."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        client: Any = None,
    ) -> None:
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._token = str(token or "").strip()
        self._timeout = max(0.1, float(timeout))
        self._client = client
        self._owns_client = client is None

    def __repr__(self) -> str:  # noqa: D105 - neither token nor URL is rendered
        return (
            "PersonalOpsClient("
            f"configured={bool(self._base_url and self._token)!r}, "
            f"timeout={self._timeout!r})"
        )

    __str__ = __repr__

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None

    # -- transport ------------------------------------------------------- #
    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=httpx.Timeout(
                    self._timeout, connect=min(3.0, self._timeout)
                ),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def _url(self, path: str) -> str:
        if self._base_url.endswith(DEFAULT_PERSONAL_PREFIX):
            return f"{self._base_url}{path}"
        if self._base_url.endswith("/api"):
            return f"{self._base_url}/personal{path}"
        if self._base_url.endswith("/personal"):
            return f"{self._base_url}{path}"
        return f"{self._base_url}{DEFAULT_PERSONAL_PREFIX}{path}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Mapping[str, Any]] = None,
    ) -> Any:
        if not self._base_url or not self._token:
            raise PersonalOpsError("not_configured")
        headers = {
            "Accept": "application/json",
            "User-Agent": "assistant-personal-ops/1.0",
            "Authorization": f"Bearer {self._token}",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        client = self._get_client()
        try:
            response = client.request(
                method,
                self._url(path),
                json=json_body,
                headers=headers,
                timeout=self._timeout,
            )
        except Exception as exc:  # noqa: BLE001 - never leak transport details
            if _is_timeout(exc):
                raise PersonalOpsError("timeout") from None
            raise PersonalOpsError("network") from None

        status = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= status < 300:
            raise _status_error(status, _safe_error_body(response))
        return self._parse_json(response, status)

    @staticmethod
    def _parse_json(response: Any, status: int) -> Any:
        try:
            content = response.content
            if content is not None and len(content) > MAX_RESPONSE_BYTES:
                raise PersonalOpsError("too_large", status)
        except PersonalOpsError:
            raise
        except Exception:  # noqa: BLE001 - size check is best-effort
            pass
        try:
            body = response.json()
        except Exception:  # noqa: BLE001 - provider body is not echoed
            raise PersonalOpsError("invalid_response", status) from None
        if not isinstance(body, (Mapping, list)):
            raise PersonalOpsError("invalid_response", status)
        return body

    # -- endpoints ------------------------------------------------------- #
    def search(
        self,
        query: str = "",
        *,
        limit: int = DEFAULT_SEARCH_LIMIT,
        remote: bool = False,
        easy_apply: bool = False,
        geo: str = "",
        broad: bool = False,
        posted_within_days: int = 0,
    ) -> list[JobCard]:
        payload: dict[str, Any] = {
            "limit": _clamp_int(limit, 1, MAX_SEARCH_LIMIT, DEFAULT_SEARCH_LIMIT),
        }
        text = _text(query)
        if text:
            payload["query"] = text
        if remote:
            payload["remote"] = True
        if easy_apply:
            payload["easy_apply"] = True
        geo_text = _text(geo)
        if geo_text:
            payload["geo"] = geo_text
        if broad:
            payload["broad"] = True
        if posted_within_days > 0:
            payload["posted_within_days"] = max(1, min(365, int(posted_within_days)))
        body: Any = None
        for attempt in range(2):
            try:
                body = self._request(
                    "POST", "/linkedin/search", json_body=payload
                )
                break
            except PersonalOpsError as exc:
                # A Railway deploy can briefly return 503/timeout.  Search is
                # read-only and idempotent, so one short retry is safe and
                # prevents "integração indisponível" during deploys.
                if (
                    attempt == 0
                    and exc.kind in {"unavailable", "timeout", "network"}
                ):
                    time.sleep(1.5)
                    continue
                raise
        return [_job_card(item) for item in _search_items(body)]

    def search_posts(
        self,
        query: str = "",
        *,
        limit: int = 5,
        posted_within_days: int = 30,
    ) -> list[JobCard]:
        """Search recent LinkedIn posts/publications as evidence cards."""

        text = _text(query)
        if not text:
            raise PersonalOpsError("invalid_request")
        payload: dict[str, Any] = {
            "keywords": text,
            "limit": _clamp_int(limit, 1, 10, 5),
            "posted_within_days": max(7, min(30, int(posted_within_days or 30))),
        }
        body: Any = None
        for attempt in range(2):
            try:
                body = self._request(
                    "POST", "/posts/search", json_body=payload
                )
                break
            except PersonalOpsError as exc:
                if (
                    attempt == 0
                    and exc.kind in {"unavailable", "timeout", "network"}
                ):
                    time.sleep(1.5)
                    continue
                raise
        return [_job_card(item) for item in _search_items(body)]

    def prepare(
        self,
        job_url: str,
        *,
        profile: Optional[Mapping[str, Any]] = None,
        answers: Optional[Mapping[str, Any]] = None,
    ) -> PreparedApplication:
        url = _text(job_url)
        if not url:
            raise PersonalOpsError("invalid_request")
        payload: dict[str, Any] = {"job_url": url}
        if isinstance(answers, Mapping) and answers:
            payload["answers"] = {
                _text(key): _text(value)
                for key, value in answers.items()
                if _text(key) and _text(value)
            }
        if isinstance(profile, Mapping):
            cleaned = {
                _text(key): _text(value)
                for key, value in profile.items()
                if _text(key) and _text(value)
            }
            if cleaned:
                payload["profile"] = cleaned
        body = self._request("POST", "/linkedin/apply/prepare", json_body=payload)
        return _prepared_from_data(_merge_envelope(body))

    def prepare_ats(
        self,
        job_url: str,
        *,
        channel: str = "",
        profile: Optional[Mapping[str, Any]] = None,
        cv_ref: str = "",
    ) -> PreparedApplication:
        """Prepare an external ATS/Gupy form, stopping before submit."""

        url = _text(job_url)
        if not url:
            raise PersonalOpsError("invalid_request")
        payload: dict[str, Any] = {"job_url": url}
        channel_text = _text(channel)
        if channel_text:
            payload["channel"] = channel_text
        if isinstance(profile, Mapping):
            cleaned = {
                _text(key): _text(value)
                for key, value in profile.items()
                if _text(key) and _text(value)
            }
            if cleaned:
                payload["profile"] = cleaned
        cv_text = _text(cv_ref)
        if cv_text:
            payload["cv_ref"] = cv_text
        body = self._request("POST", "/ats/prepare", json_body=payload)
        return _prepared_from_data(_merge_envelope(body))

    def current_page(self) -> dict[str, str]:
        """Return the job/ATS tab currently open in the shared browser."""

        body = self._request("GET", "/ats/current")
        data = _merge_envelope(body)
        return {
            "url": _text(data.get("url")),
            "title": _text(data.get("title")),
        }

    def browser_action(
        self,
        action: str,
        *,
        selector: str = "",
        value: str = "",
        allow_submit: bool = False,
    ) -> dict[str, Any]:
        """Read or act on the current ATS page (granular agent bridge)."""

        name = _text(action)
        if not name:
            raise PersonalOpsError("invalid_request")
        payload: dict[str, Any] = {
            "action": name,
            "selector": _text(selector)[:500],
            "value": _text(value)[:2000],
        }
        if allow_submit:
            payload["allow_submit"] = True
        body = self._request("POST", "/ats/browser", json_body=payload)
        return _merge_envelope(body)

    def _submit_with_retry(self, path: str, token: str) -> Any:
        payload = {"confirmation_token": token}
        transient = {"server", "unavailable", "network", "timeout", "rate_limit"}
        try:
            body = self._request("POST", path, json_body=payload)
        except PersonalOpsError as exc:
            # A 502/503/timeout can happen after the server consumed the
            # token; the retry is safe because the backend never clicks twice.
            if exc.kind not in transient:
                raise
            try:
                body = self._request("POST", path, json_body=payload)
            except PersonalOpsError as second:
                # The first request may have submitted and consumed the token
                # before the proxy failed.  Report uncertainty, not failure.
                if second.kind == "conflict" and second.reason in {
                    "no_pending_application",
                    "invalid_confirmation",
                }:
                    return SubmitResult(
                        status="uncertain",
                        reason="submit_outcome_unknown",
                    )
                raise
        return _submit_from_data(_merge_envelope(body))

    def submit(self, confirmation_token: str) -> SubmitResult:
        token = _text(confirmation_token)
        if not token:
            raise PersonalOpsError("invalid_request")
        return self._submit_with_retry("/linkedin/apply/submit", token)

    def submit_ats(self, confirmation_token: str) -> SubmitResult:
        token = _text(confirmation_token)
        if not token:
            raise PersonalOpsError("invalid_request")
        return self._submit_with_retry("/ats/submit", token)


__all__ = [
    "DEFAULT_SEARCH_LIMIT",
    "DEFAULT_TIMEOUT",
    "JobCard",
    "MAX_RESPONSE_BYTES",
    "PersonalOpsClient",
    "PersonalOpsError",
    "PreparedApplication",
    "SubmitResult",
]
