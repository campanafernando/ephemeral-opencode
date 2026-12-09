"""Standalone building blocks for the personal job monitor.

This module is intentionally **not** wired into Celery, the API, or any
network client.  It only provides plain data models and pure helpers so the
pieces can be tested and reused without side effects:

* :class:`SourceProvider` - protocol implemented by job sources
  (search/list, fetch detail, healthcheck, capabilities).
* :class:`JobPosting`      - normalized, secret-free job record.
* :class:`ProviderRegistry` - dynamic allowlisted registry with capability
  descriptors, enable/disable and secret-free health metadata.
* dedupe key + run-idempotency helpers.
* queue name constants for the monitor/apply lanes.
* a small budget model for "one / few / many / operator per day" requests,
  including a soft ``operator`` (alias ``day``) mode for all-day autonomy.

Nothing here imports ``celery``, ``fastapi``, ``httpx`` or reads env/secrets.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Sequence, runtime_checkable

__all__ = [
    # queues
    "QUEUE_PERSONAL_MONITOR",
    "QUEUE_PERSONAL_APPLY",
    # models
    "JobPosting",
    "SearchQuery",
    "ProviderCapabilities",
    "ProviderHealth",
    "Budget",
    # protocol
    "SourceProvider",
    # registry
    "ProviderRegistry",
    "ProviderNotAllowed",
    "ProviderNotFound",
    "ProviderDisabled",
    # dedupe / idempotency
    "dedupe_key",
    "monitor_run_key",
    "monitor_run_key_for",
    "time_bucket",
    "is_duplicate_run",
    # budget
    "BUDGET_MODES",
    "BUDGET_MODE_ALIASES",
    "BUDGET_DAILY_LIMITS",
    "BUDGET_PER_RUN_LIMITS",
    "OPERATOR_DAILY_CEILING",
    "resolve_budget",
    "daily_limit",
]


# --------------------------------------------------------------------------- #
# queue constants
# --------------------------------------------------------------------------- #
QUEUE_PERSONAL_MONITOR = "personal_monitor"
QUEUE_PERSONAL_APPLY = "personal_apply"


# --------------------------------------------------------------------------- #
# normalized job posting
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class JobPosting:
    """A normalized job posting.

    Providers translate their raw payloads into this shape.  Fields are plain
    data (no credentials, no provider client objects) so records are safe to
    serialize, log or compare.  ``fetched_at`` and ``description`` are
    deliberately **not** part of the dedupe identity.
    """

    source: str
    source_job_id: str = ""
    title: str = ""
    company: str = ""
    location: str = ""
    url: str = ""
    description: str = ""
    posted_at: Optional[datetime] = None
    salary: Optional[str] = None
    remote: Optional[bool] = None
    tags: tuple[str, ...] = ()
    fetched_at: Optional[datetime] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "source_job_id": self.source_job_id,
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "url": self.url,
            "description": self.description,
            "posted_at": _iso(self.posted_at),
            "salary": self.salary,
            "remote": self.remote,
            "tags": list(self.tags),
            "fetched_at": _iso(self.fetched_at),
        }


@dataclass(frozen=True)
class SearchQuery:
    """Input for :meth:`SourceProvider.search`.

    An empty query (all defaults) means "list recent postings".
    """

    keywords: str = ""
    location: str = ""
    remote_only: bool = False
    limit: int = 50
    page: int = 0
    extra: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "keywords": self.keywords,
            "location": self.location,
            "remote_only": self.remote_only,
            "limit": self.limit,
            "page": self.page,
            "extra": dict(self.extra),
        }


# --------------------------------------------------------------------------- #
# provider protocol + capability descriptor
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ProviderCapabilities:
    """Public, secret-free description of what a source can do."""

    supports_search: bool = True
    supports_detail: bool = True
    supports_pagination: bool = False
    supports_remote_filter: bool = False
    max_page_size: int = 50
    requires_auth: bool = False
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "supports_search": self.supports_search,
            "supports_detail": self.supports_detail,
            "supports_pagination": self.supports_pagination,
            "supports_remote_filter": self.supports_remote_filter,
            "max_page_size": self.max_page_size,
            "requires_auth": self.requires_auth,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class ProviderHealth:
    """Secret-free health snapshot for a provider."""

    status: str = "unknown"  # unknown | healthy | degraded | down
    checked_at: Optional[str] = None
    latency_ms: Optional[float] = None
    consecutive_failures: int = 0
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "checked_at": self.checked_at,
            "latency_ms": self.latency_ms,
            "consecutive_failures": self.consecutive_failures,
            "detail": _redact_text(self.detail),
        }


@runtime_checkable
class SourceProvider(Protocol):
    """Contract every job source implements.

    Implementations are constructed by the registry and must not perform
    network I/O at import/registration time; work happens only inside the
    methods below.
    """

    name: str

    def capabilities(self) -> ProviderCapabilities:
        """Return a secret-free capability descriptor."""

    def search(self, query: SearchQuery) -> Sequence[JobPosting]:
        """Search/list postings matching ``query`` (empty query = list)."""

    def fetch_detail(self, source_job_id: str) -> Optional[JobPosting]:
        """Fetch the full posting for an id, or ``None`` if it is gone."""

    def healthcheck(self) -> bool:
        """Return True if the source is reachable.  Must not raise."""


# --------------------------------------------------------------------------- #
# dedupe + run idempotency helpers
# --------------------------------------------------------------------------- #
#: Query params that only track clicks and must not change dedupe identity.
_TRACKING_QUERY_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "ref",
        "referrer",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
    }
)
_SAFE_SEGMENT_RE = re.compile(r"[^a-z0-9._-]+")


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _safe_segment(value: object, *, default: str = "default") -> str:
    """Reduce an arbitrary string to a safe ``key`` segment (no ``:``/spaces)."""

    text = _SAFE_SEGMENT_RE.sub("_", str(value).strip().lower()).strip("_")
    return text or default


def _canonical_url(url: str) -> str:
    """Normalize a URL so tracking params do not change the dedupe key."""

    text = (url or "").strip()
    if not text:
        return ""
    try:
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

        parts = urlsplit(text)
        host = parts.netloc.lower()
        path = parts.path.rstrip("/")
        query = sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k.lower() not in _TRACKING_QUERY_PARAMS
        )
        return urlunsplit((parts.scheme.lower(), host, path, urlencode(query), ""))
    except Exception:  # pragma: no cover - malformed URL fallback
        return text.lower()


def _norm_text(value: object) -> str:
    return " ".join(str(value or "").split()).lower()


def dedupe_key(posting: JobPosting, *, profile: Optional[str] = None) -> str:
    """Return a stable, namespaced dedupe key for ``posting``.

    Identity priority:

    1. ``source`` + ``source_job_id`` when the provider exposes a stable id;
    2. ``source`` + canonical ``url`` (tracking params stripped);
    3. ``source`` + normalized title/company/location as a last resort.

    Volatile fields (``description``, ``fetched_at``, ``salary``) are ignored,
    so the same posting hashes identically across monitor runs.
    """

    source = _norm_text(posting.source)
    job_id = (posting.source_job_id or "").strip()
    if job_id:
        basis: dict[str, Any] = {"source": source, "id": job_id}
    else:
        url = _canonical_url(posting.url)
        if url:
            basis = {"source": source, "url": url}
        else:
            basis = {
                "source": source,
                "title": _norm_text(posting.title),
                "company": _norm_text(posting.company),
                "location": _norm_text(posting.location),
            }

    encoded = json.dumps(basis, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    prefix = ["monitor", "job"]
    if profile:
        prefix.append(_safe_segment(profile))
    prefix.append(digest)
    return ":".join(prefix)


def time_bucket(now: datetime, window_seconds: int) -> int:
    """Return the integer bucket index for ``now`` and ``window_seconds``."""

    if window_seconds <= 0:
        raise ValueError("window_seconds must be > 0")
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return int(now.timestamp()) // int(window_seconds)


def monitor_run_key(profile: str, bucket: object) -> str:
    """Return the idempotency key ``monitor:run:<profile>:<bucket>``."""

    return f"monitor:run:{_safe_segment(profile)}:{_safe_segment(bucket)}"


def monitor_run_key_for(
    profile: str,
    *,
    now: Optional[datetime] = None,
    window_seconds: int = 3600,
) -> str:
    """Build the run key for the time bucket containing ``now``."""

    moment = now or datetime.now(timezone.utc)
    return monitor_run_key(profile, time_bucket(moment, window_seconds))


def is_duplicate_run(
    previous_key: Optional[str],
    profile: str,
    *,
    now: Optional[datetime] = None,
    window_seconds: int = 3600,
) -> bool:
    """True when ``previous_key`` is the run key for the current bucket."""

    if not previous_key:
        return False
    return previous_key == monitor_run_key_for(
        profile, now=now, window_seconds=window_seconds
    )


# --------------------------------------------------------------------------- #
# budget / rate model
# --------------------------------------------------------------------------- #
#: Supported request modes: one, a few, many, or "operator" (all day).
#: ``operator`` is the user's explicit "as many as I ask" autonomy mode.
BUDGET_MODES: tuple[str, ...] = ("one", "few", "many", "operator")

#: User-facing aliases for canonical modes.
BUDGET_MODE_ALIASES: Mapping[str, str] = {"day": "operator", "all-day": "operator"}

#: Default high daily ceiling for the ``operator`` mode.  Callers may ask for
#: less via ``per_day``; they can never ask for more than this ceiling.
OPERATOR_DAILY_CEILING = 200

#: Maximum postings per day for each mode.  Requests are clamped *down* to
#: these ceilings so a typo or hostile input can never widen the budget.
BUDGET_DAILY_LIMITS: Mapping[str, int] = {
    "one": 1,
    "few": 3,
    "many": 10,
    "operator": OPERATOR_DAILY_CEILING,
}

#: Maximum postings per single monitor run for each mode.
BUDGET_PER_RUN_LIMITS: Mapping[str, int] = {
    "one": 1,
    "few": 2,
    "many": 5,
    "operator": 20,
}

#: Minimum spacing between runs for each mode (seconds).  ``operator`` keeps a
#: short interval so "all day" still paces requests instead of hammering.
BUDGET_MIN_INTERVALS: Mapping[str, int] = {
    "one": 6 * 3600,
    "few": 3600,
    "many": 15 * 60,
    "operator": 60,
}

#: Modes whose daily/per-run counts are advisory rather than hard refusals.
#: Safety stops (CAPTCHA, login wall, ToS, risk) are enforced outside the
#: budget model and remain hard stops in every mode.
BUDGET_SOFT_MODES: frozenset[str] = frozenset({"operator"})

_DEFAULT_BUDGET_MODE = "one"


@dataclass(frozen=True)
class Budget:
    """A shaped, safe budget for a monitor profile.

    ``soft`` marks modes where ``per_day``/``per_run`` are advisory: exceeding
    them should log/warn and keep going rather than hard-refuse.  The min
    interval is still enforced, and safety stops (CAPTCHA, login wall, ToS,
    risk) remain hard stops outside this model.
    """

    mode: str
    per_day: int
    per_run: int
    min_interval_seconds: int
    soft: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "per_day": self.per_day,
            "per_run": self.per_run,
            "min_interval_seconds": self.min_interval_seconds,
            "soft": self.soft,
        }

    def over_budget(
        self, *, used_today: int = 0, used_this_run: int = 0
    ) -> bool:
        """True when the (possibly soft) daily/per-run counts are exceeded."""

        return used_today >= self.per_day or used_this_run >= self.per_run

    def allows(
        self,
        *,
        used_today: int = 0,
        used_this_run: int = 0,
        seconds_since_last: Optional[float] = None,
    ) -> bool:
        """Return True if another posting may be processed right now.

        The spacing guard is always hard.  Count ceilings are hard in strict
        modes and advisory in soft modes, where :meth:`over_budget` exposes the
        pressure so callers can warn instead of refusing.
        """

        if (
            seconds_since_last is not None
            and seconds_since_last < self.min_interval_seconds
        ):
            return False
        if self.soft:
            return True
        return not self.over_budget(
            used_today=used_today, used_this_run=used_this_run
        )


def _clamp_int(value: object, low: int, high: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return low
    return max(low, min(high, number))


def _canonical_budget_mode(mode: object) -> str:
    """Return the canonical mode name, resolving aliases and safe fallback."""

    key = str(mode).strip().lower()
    key = BUDGET_MODE_ALIASES.get(key, key)
    if key not in BUDGET_DAILY_LIMITS:
        return _DEFAULT_BUDGET_MODE
    return key


def daily_limit(mode: str) -> int:
    """Daily ceiling for ``mode``; unknown modes fall back to the safest one."""

    return BUDGET_DAILY_LIMITS[_canonical_budget_mode(mode)]


def resolve_budget(
    mode: str = _DEFAULT_BUDGET_MODE,
    *,
    per_day: Optional[int] = None,
    per_run: Optional[int] = None,
) -> Budget:
    """Shape a user request into a safe :class:`Budget`.

    Aliases (``"day"`` / ``"all-day"``) resolve to ``"operator"``.  Unknown
    modes fall back to ``"one"`` (the safest mode).  Explicit counts are
    clamped to ``[0, mode ceiling]`` and ``per_run`` never exceeds ``per_day``,
    so callers cannot escalate beyond the requested mode.  In ``operator``
    mode the ceiling defaults to :data:`OPERATOR_DAILY_CEILING` (200) and can
    be lowered via ``per_day``; the resulting budget is soft.
    """

    key = _canonical_budget_mode(mode)

    day_cap = BUDGET_DAILY_LIMITS[key]
    run_cap = BUDGET_PER_RUN_LIMITS[key]

    day = day_cap if per_day is None else _clamp_int(per_day, 0, day_cap)
    run = run_cap if per_run is None else _clamp_int(per_run, 0, run_cap)
    run = min(run, day)

    return Budget(
        mode=key,
        per_day=day,
        per_run=run,
        min_interval_seconds=BUDGET_MIN_INTERVALS[key],
        soft=key in BUDGET_SOFT_MODES,
    )


# --------------------------------------------------------------------------- #
# secret-free redaction for health detail
# --------------------------------------------------------------------------- #
_REDACT_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?\S+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-~+/=]+"),
    re.compile(
        r"(?i)(token|secret|password|passwd|api[_-]?key|client[_-]?secret)"
        r"\s*[:=]\s*\"?[^\s\",}]+"
    ),
)


def _redact_text(text: object) -> str:
    out = "" if text is None else str(text)
    for pattern in _REDACT_PATTERNS:
        if pattern.groups >= 2:
            out = pattern.sub(lambda m: f"{m.group(1)}{m.group(2) or ''}[REDACTED]", out)
        else:
            out = pattern.sub("[REDACTED]", out)
    return out


# --------------------------------------------------------------------------- #
# dynamic provider registry
# --------------------------------------------------------------------------- #
class ProviderNotAllowed(Exception):
    """Registration was attempted for a name outside the allowlist."""


class ProviderNotFound(Exception):
    """No provider is registered under the requested name."""


class ProviderDisabled(Exception):
    """The provider exists but is disabled."""


@dataclass
class _Entry:
    name: str
    factory: Callable[[], SourceProvider]
    capabilities: ProviderCapabilities
    enabled: bool
    health: ProviderHealth


class ProviderRegistry:
    """Allowlisted, dynamic registry for :class:`SourceProvider` factories.

    * Only names present in the allowlist may be registered.
    * Providers are instantiated lazily by :meth:`get`; registering, describing
      or toggling a provider never calls its factory.
    * Capability and health data are exposed only through explicit, secret-free
      dataclasses, never raw provider objects.
    """

    def __init__(self, allowlist: Iterable[str] | str) -> None:
        if isinstance(allowlist, str):
            allowlist = [allowlist]
        names = [str(name) for name in allowlist]
        if "*" in set(names):
            self._allow_all = True
            self._allowlist: set[str] = set()
        else:
            self._allow_all = False
            self._allowlist = {name.strip().lower() for name in names if name.strip()}
        self._entries: dict[str, _Entry] = {}

    # -- allowlist -------------------------------------------------------- #
    @property
    def allowlist(self) -> tuple[str, ...]:
        return ("*",) if self._allow_all else tuple(sorted(self._allowlist))

    def is_allowed(self, name: str) -> bool:
        key = str(name).strip().lower()
        return self._allow_all or key in self._allowlist

    def allow(self, name: str) -> None:
        key = str(name).strip().lower()
        if key:
            self._allowlist.add(key)

    def revoke(self, name: str) -> None:
        """Remove ``name`` from the allowlist and drop it if registered."""

        key = str(name).strip().lower()
        self._allowlist.discard(key)
        self._entries.pop(key, None)

    # -- registration ----------------------------------------------------- #
    def register(
        self,
        name: str,
        factory: Callable[[], SourceProvider] | SourceProvider,
        *,
        capabilities: Optional[ProviderCapabilities] = None,
        enabled: bool = True,
        replace: bool = False,
    ) -> None:
        key = str(name).strip().lower()
        if not key:
            raise ValueError("provider name must be non-empty")
        if not self.is_allowed(key):
            raise ProviderNotAllowed(
                f"provider {name!r} is not in the allowlist {list(self.allowlist)}"
            )
        if key in self._entries and not replace:
            raise ValueError(f"provider {name!r} is already registered")

        if callable(factory):
            factory_fn: Callable[[], SourceProvider] = factory  # type: ignore[assignment]
        else:
            instance = factory
            factory_fn = lambda: instance  # noqa: E731

        caps = capabilities or ProviderCapabilities()
        entry = self._entries.get(key)
        self._entries[key] = _Entry(
            name=key,
            factory=factory_fn,
            capabilities=caps,
            enabled=enabled,
            health=entry.health if entry is not None else ProviderHealth(),
        )

    # -- lookup / toggles ------------------------------------------------- #
    def _entry(self, name: str) -> _Entry:
        key = str(name).strip().lower()
        entry = self._entries.get(key)
        if entry is None:
            raise ProviderNotFound(f"provider {name!r} is not registered")
        return entry

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def get(self, name: str) -> SourceProvider:
        entry = self._entry(name)
        if not entry.enabled:
            raise ProviderDisabled(f"provider {entry.name!r} is disabled")
        return entry.factory()

    def enable(self, name: str) -> None:
        entry = self._entry(name)
        entry.enabled = True

    def disable(self, name: str) -> None:
        entry = self._entry(name)
        entry.enabled = False

    def is_enabled(self, name: str) -> bool:
        return self._entry(name).enabled

    def capabilities(self, name: str) -> ProviderCapabilities:
        return self._entry(name).capabilities

    # -- health ----------------------------------------------------------- #
    def health(self, name: str) -> ProviderHealth:
        return self._entry(name).health

    def set_health(
        self,
        name: str,
        *,
        status: str,
        detail: str = "",
        latency_ms: Optional[float] = None,
        consecutive_failures: Optional[int] = None,
        checked_at: Optional[str] = None,
    ) -> ProviderHealth:
        entry = self._entry(name)
        previous = entry.health
        updated = ProviderHealth(
            status=str(status),
            checked_at=checked_at or _iso(datetime.now(timezone.utc)),
            latency_ms=latency_ms,
            consecutive_failures=(
                previous.consecutive_failures
                if consecutive_failures is None
                else int(consecutive_failures)
            ),
            detail=_redact_text(detail),
        )
        entry.health = updated
        return updated

    def check_health(self, name: str) -> ProviderHealth:
        """Instantiate the provider and run its healthcheck, recording timing."""

        entry = self._entry(name)
        provider = entry.factory()
        started = time.perf_counter()
        try:
            ok = bool(provider.healthcheck())
            detail = "" if ok else "healthcheck returned false"
        except Exception as exc:  # noqa: BLE001 - healthchecks must not raise
            ok = False
            detail = _redact_text(exc)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        failures = 0 if ok else entry.health.consecutive_failures + 1
        updated = ProviderHealth(
            status="healthy" if ok else "down",
            checked_at=_iso(datetime.now(timezone.utc)),
            latency_ms=round(elapsed_ms, 3),
            consecutive_failures=failures,
            detail=detail,
        )
        entry.health = updated
        return updated

    # -- description ------------------------------------------------------ #
    def describe(self) -> list[dict[str, Any]]:
        """Return a deterministic, secret-free listing of registered providers."""

        return [
            {
                "name": entry.name,
                "enabled": entry.enabled,
                "capabilities": entry.capabilities.to_dict(),
                "health": entry.health.to_dict(),
            }
            for entry in (self._entries[key] for key in sorted(self._entries))
        ]

    def __contains__(self, name: object) -> bool:
        return str(name).strip().lower() in self._entries

    def __len__(self) -> int:
        return len(self._entries)
