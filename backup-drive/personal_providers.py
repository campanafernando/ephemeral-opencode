"""Local, offline job-source providers for the personal monitor.

This module is deliberately small and side-effect free:

* :class:`FixtureSourceProvider` reads a local JSON list of postings and serves
  them through the :class:`personal_monitor.SourceProvider` protocol.  It does
  **not** perform network I/O, browser automation or credential handling.
* :func:`load_fixture` parses and validates the JSON list so malformed input
  fails early with a deterministic :class:`FixtureError`.
* :func:`build_registry_from_env` builds an allowlisted registry.  Unknown,
  disabled or unconfigured providers yield an **empty** registry instead of
  raising, so the monitor task stays inert until a source is explicitly set up.

Supported environment variables::

    PERSONAL_SOURCE_PROVIDER=fixture
    PERSONAL_FIXTURE_PATH=/path/to/jobs.json
    PERSONAL_SOURCE_ALLOWLIST=fixture        # comma-separated, default fixture

The fixture file must be a JSON list of objects with the recognized fields
``source``, ``source_job_id``, ``title``, ``company``, ``location``, ``url``,
``remote`` and ``description``.  Unknown keys are ignored.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import personal_monitor as pm

__all__ = [
    "PROVIDER_ENV",
    "FIXTURE_PATH_ENV",
    "ALLOWLIST_ENV",
    "PROVIDER_FIXTURE",
    "DEFAULT_ALLOWLIST",
    "FixtureError",
    "load_fixture",
    "FixtureSourceProvider",
    "build_registry_from_env",
]

#: Selects the personal source provider (``fixture`` today).
PROVIDER_ENV = "PERSONAL_SOURCE_PROVIDER"
#: Path to the local JSON fixture list.
FIXTURE_PATH_ENV = "PERSONAL_FIXTURE_PATH"
#: Comma-separated provider allowlist.
ALLOWLIST_ENV = "PERSONAL_SOURCE_ALLOWLIST"

PROVIDER_FIXTURE = "fixture"
DEFAULT_ALLOWLIST: tuple[str, ...] = (PROVIDER_FIXTURE,)

#: Values that explicitly disable the personal source provider.
_DISABLED_VALUES = frozenset({"", "0", "false", "off", "none", "disabled", "no"})

#: String fields copied from a fixture entry.  ``source`` may be omitted.
_TEXT_FIELDS = (
    "source",
    "source_job_id",
    "title",
    "company",
    "location",
    "url",
    "description",
)

#: Upper bound for the provider's advertised page size.
_MAX_PAGE_SIZE = 100

#: Static, secret-free capabilities advertised by the fixture provider.
_FIXTURE_CAPABILITIES = pm.ProviderCapabilities(
    supports_search=True,
    supports_detail=True,
    supports_pagination=False,
    supports_remote_filter=True,
    max_page_size=_MAX_PAGE_SIZE,
    requires_auth=False,
    notes=("fixture", "offline"),
)


class FixtureError(ValueError):
    """Raised when the fixture path or JSON content is invalid."""


def _text(value: str) -> str:
    return str(value or "").strip()


def _env_text(env: Mapping[str, str], name: str) -> str:
    return str(env.get(name) or "").strip()


def _allowlist_from_env(
    raw: Optional[str], default: Iterable[str] = DEFAULT_ALLOWLIST
) -> tuple[str, ...]:
    if raw is None:
        return tuple(default)
    return tuple(
        part.strip().lower() for part in str(raw).split(",") if part.strip()
    )


def load_fixture(
    path: str | os.PathLike[str],
    *,
    default_source: str = PROVIDER_FIXTURE,
) -> tuple[pm.JobPosting, ...]:
    """Read and validate a JSON list of postings.

    The function is local-only.  It raises :class:`FixtureError` with a short,
    non-secret message when the file cannot be read, is not valid JSON, is not
    a list, or contains a malformed entry.
    """

    fixture_path = Path(path)
    try:
        raw = fixture_path.read_text(encoding="utf-8")
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise FixtureError(f"cannot read fixture: {reason}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise FixtureError(
            f"invalid fixture JSON at line {exc.lineno} column {exc.colno}"
        ) from exc

    if not isinstance(data, list):
        raise FixtureError("fixture must be a JSON list")

    postings: list[pm.JobPosting] = []
    for index, entry in enumerate(data):
        if not isinstance(entry, Mapping):
            raise FixtureError(f"fixture entry {index} must be an object")

        values: dict[str, Any] = {}
        for field in _TEXT_FIELDS:
            value = entry.get(field)
            if value is None:
                values[field] = ""
            elif isinstance(value, str):
                values[field] = value.strip()
            else:
                raise FixtureError(
                    f"fixture entry {index} field {field!r} must be a string"
                )

        remote = entry.get("remote")
        if remote is not None and not isinstance(remote, bool):
            raise FixtureError(
                f"fixture entry {index} field 'remote' must be a boolean or null"
            )

        source = values.pop("source") or _text(default_source) or PROVIDER_FIXTURE
        if not any(
            values[field] for field in ("source_job_id", "url", "title")
        ):
            raise FixtureError(
                f"fixture entry {index} needs source_job_id, url or title"
            )

        postings.append(
            pm.JobPosting(
                source=source,
                remote=remote,
                **values,
            )
        )
    return tuple(postings)


class FixtureSourceProvider:
    """Offline :class:`personal_monitor.SourceProvider` backed by a JSON file.

    Postings are loaded once at construction (which happens lazily inside the
    registry).  ``search`` and ``fetch_detail`` only read the in-memory list;
    ``healthcheck`` re-reads the file to confirm it is still valid.
    """

    name = PROVIDER_FIXTURE

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        name: str = PROVIDER_FIXTURE,
        postings: Optional[Sequence[pm.JobPosting]] = None,
    ) -> None:
        self.name = _text(name) or PROVIDER_FIXTURE
        self.path = Path(path)
        self._postings: tuple[pm.JobPosting, ...] = (
            tuple(postings)
            if postings is not None
            else load_fixture(self.path, default_source=self.name)
        )

    # -- SourceProvider --------------------------------------------------- #
    def capabilities(self) -> pm.ProviderCapabilities:
        return _FIXTURE_CAPABILITIES

    def search(self, query: pm.SearchQuery) -> Sequence[pm.JobPosting]:
        if not isinstance(query, pm.SearchQuery):
            raise TypeError("query must be a personal_monitor.SearchQuery")

        keywords = [
            token
            for token in _text(query.keywords).lower().split()
            if token
        ]
        location = _text(query.location).lower()

        found: list[pm.JobPosting] = []
        for posting in self._postings:
            if query.remote_only and posting.remote is not True:
                continue
            if location and location not in posting.location.lower():
                continue
            if keywords:
                haystack = " ".join(
                    (
                        posting.title,
                        posting.company,
                        posting.location,
                        posting.description,
                        " ".join(posting.tags),
                    )
                ).lower()
                if not all(token in haystack for token in keywords):
                    continue
            found.append(posting)

        limit = max(0, int(query.limit))
        return tuple(found[:limit])

    def fetch_detail(self, source_job_id: str) -> Optional[pm.JobPosting]:
        target = str(source_job_id)
        for posting in self._postings:
            if posting.source_job_id == target:
                return posting
        return None

    def healthcheck(self) -> bool:
        try:
            self._postings = load_fixture(self.path, default_source=self.name)
            return True
        except Exception:  # noqa: BLE001 - healthchecks must never raise
            return False


def build_registry_from_env(
    env: Optional[Mapping[str, str]] = None,
    *,
    allowlist: Optional[Iterable[str]] = None,
) -> pm.ProviderRegistry:
    """Build a registry from environment values.

    Unknown/disabled values, an allowlist that excludes ``fixture`` or a
    missing fixture path all return an empty registry (never an exception).
    Selecting ``fixture`` only adds a lazy factory; the file is read when the
    provider is actually fetched by the monitor.
    """

    source = os.environ if env is None else env
    names = (
        tuple(_text(name).lower() for name in allowlist if _text(name))
        if allowlist is not None
        else _allowlist_from_env(source.get(ALLOWLIST_ENV))
    )
    registry = pm.ProviderRegistry(names)

    selected = _env_text(source, PROVIDER_ENV).lower()
    if selected in _DISABLED_VALUES or selected != PROVIDER_FIXTURE:
        return registry
    if not registry.is_allowed(PROVIDER_FIXTURE):
        return registry

    path = _env_text(source, FIXTURE_PATH_ENV)
    if not path:
        return registry

    registry.register(
        PROVIDER_FIXTURE,
        lambda: FixtureSourceProvider(path, name=PROVIDER_FIXTURE),
        capabilities=_FIXTURE_CAPABILITIES,
    )
    return registry
