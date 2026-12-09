"""High-level, injectable LinkedIn orchestration for the personal-ops API.

This module glues the two offline building blocks together:

* :mod:`linkedin_provider` turns raw runner results into normalized
  :class:`personal_monitor.JobPosting` records.
* :mod:`linkedin_apply` is the two-phase Easy Apply state machine.

:class:`LinkedInOps` accepts a **runner** (``LinkedInBrowserRunner``) and an
**apply browser** (``ApplyBrowser``) so tests can inject in-memory fakes.  It
never imports a browser driver, Playwright, HTTP client or credentials; the
real adapters are only imported by :func:`build_runner_from_env` and
:func:`build_apply_browser_from_env`, lazily, from a module named
``browser_runner``.

The expected adapter contract is::

    browser_runner.build_runner(env)          -> LinkedInBrowserRunner
    browser_runner.build_apply_browser(env)   -> ApplyBrowser

``env`` is a mapping (the process environment by default).  A
``BrowserRunner.from_env(env)`` classmethod is accepted as a fallback.  If the
module or factory is missing, :class:`LinkedInOpsUnavailable` is raised with a
short, secret-free message.

Nothing here logs profiles, tokens, CV bytes or filesystem paths.
"""

from __future__ import annotations

import inspect
import os
import threading
from dataclasses import dataclass
from typing import Any, Mapping, Optional

import personal_monitor as pm
from application_channels import derive_channel
from linkedin_apply import ApplyBrowser, LinkedInEasyApply
from linkedin_provider import (
    DEFAULT_KEYWORDS,
    DEFAULT_LIMIT,
    SALARY_MAX_USD_MONTH,
    SALARY_MIN_USD_MONTH,
    LinkedInBrowserRunner,
    LinkedInRunnerError,
    LinkedInSourceProvider,
)

__all__ = [
    "LinkedInOps",
    "LinkedInOpsError",
    "LinkedInOpsUnavailable",
    "build_apply_browser_from_env",
    "build_ops_from_env",
    "build_runner_from_env",
    "normalize_search_query",
]

#: Environment variable used for the CV filename passed to Easy Apply.
CV_FILENAME_ENV = "LINKEDIN_CV_FILENAME"
#: Environment variable used for an optional local CV upload path.
CV_PATH_ENV = "LINKEDIN_CV_PATH"
#: Environment variable capping the Easy Apply modal navigation.
MAX_STEPS_ENV = "LINKEDIN_APPLY_MAX_STEPS"
#: Environment variable capping search results.
SEARCH_LIMIT_ENV = "LINKEDIN_SEARCH_LIMIT"

DEFAULT_MAX_STEPS = 10
DEFAULT_SEARCH_LIMIT = DEFAULT_LIMIT


class LinkedInOpsError(RuntimeError):
    """Base class for secret-free LinkedIn orchestration errors."""


class LinkedInOpsUnavailable(LinkedInOpsError):
    """Raised when an optional browser adapter or capability is unavailable."""


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _env(env: Optional[Mapping[str, str]] = None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    return ""


def _truthy(value: object) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y", "t"}


def _int(value: object, default: int, *, minimum: int = 0) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed)


def _float(value: object, default: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _mapping(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    return {}


# --------------------------------------------------------------------------- #
# query normalization
# --------------------------------------------------------------------------- #
def normalize_search_query(
    query: object = None,
    *,
    default_limit: int = DEFAULT_SEARCH_LIMIT,
) -> pm.SearchQuery:
    """Return a :class:`personal_monitor.SearchQuery` from flexible input.

    Accepted inputs are a bare keyword string, a mapping with
    ``keywords``/``query``, ``location``/``geo``, ``remote``/``remote_only``,
    ``limit``, ``page``, ``easy_apply`` and salary bounds, or an existing
    :class:`personal_monitor.SearchQuery`.
    """

    if isinstance(query, pm.SearchQuery):
        return query

    if query is None:
        return pm.SearchQuery(limit=max(0, int(default_limit)))

    if isinstance(query, str):
        return pm.SearchQuery(keywords=query.strip(), limit=max(0, int(default_limit)))

    if not isinstance(query, Mapping):
        raise TypeError("query must be a string, mapping or SearchQuery")

    raw = dict(query)
    keywords = _text(raw.get("keywords") or raw.get("query") or "")
    location = _text(raw.get("location") or raw.get("geo") or "")
    remote = _truthy(raw.get("remote_only", raw.get("remote", False)))

    limit_raw = raw.get("limit", default_limit)
    limit = _int(limit_raw, default_limit)

    page = _int(raw.get("page", 0), 0)

    extra = _mapping(raw.get("extra"))
    if "easy_apply" in raw:
        extra["easy_apply"] = bool(raw.get("easy_apply"))
    if "broad" in raw:
        extra["broad"] = bool(raw.get("broad"))
    if "posted_within_days" in raw:
        extra["posted_within_days"] = _int(raw.get("posted_within_days"), 0)
    elif "recent_days" in raw:
        extra["posted_within_days"] = _int(raw.get("recent_days"), 0)
    if "salary_min_usd_month" in raw:
        extra["salary_min_usd_month"] = raw.get("salary_min_usd_month")
    if "salary_max_usd_month" in raw:
        extra["salary_max_usd_month"] = raw.get("salary_max_usd_month")

    return pm.SearchQuery(
        keywords=keywords,
        location=location,
        remote_only=remote,
        limit=limit,
        page=page,
        extra=extra,
    )


# --------------------------------------------------------------------------- #
# orchestration
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class _Settings:
    keywords: str = DEFAULT_KEYWORDS
    salary_min_usd_month: float = SALARY_MIN_USD_MONTH
    salary_max_usd_month: float = SALARY_MAX_USD_MONTH
    limit: int = DEFAULT_SEARCH_LIMIT


class LinkedInOps:
    """High-level LinkedIn search and Easy Apply orchestration.

    One instance owns at most one pending application, so ``prepare_apply``
    and ``submit`` must be served by the same instance (the API keeps a
    process-wide singleton for this reason).  All public calls are serialized
    by an internal lock because runner/browser objects are not guaranteed to
    be thread-safe.
    """

    def __init__(
        self,
        runner: Optional[LinkedInBrowserRunner] = None,
        apply_browser: Optional[ApplyBrowser] = None,
        *,
        cv_filename: Optional[str] = None,
        cv_path: Optional[str] = None,
        default_keywords: str = DEFAULT_KEYWORDS,
        salary_min_usd_month: float = SALARY_MIN_USD_MONTH,
        salary_max_usd_month: float = SALARY_MAX_USD_MONTH,
        limit: int = DEFAULT_SEARCH_LIMIT,
        max_steps: int = DEFAULT_MAX_STEPS,
    ) -> None:
        self._lock = threading.RLock()
        self._settings = _Settings(
            keywords=_text(default_keywords) or DEFAULT_KEYWORDS,
            salary_min_usd_month=float(salary_min_usd_month),
            salary_max_usd_month=float(salary_max_usd_month),
            limit=max(0, int(limit)),
        )
        self._provider: Optional[LinkedInSourceProvider] = None
        if runner is not None:
            self._provider = LinkedInSourceProvider(
                runner,
                default_keywords=self._settings.keywords,
                salary_min_usd_month=self._settings.salary_min_usd_month,
                salary_max_usd_month=self._settings.salary_max_usd_month,
                limit=max(1, self._settings.limit),
            )

        self._apply: Optional[LinkedInEasyApply] = None
        if apply_browser is not None:
            self._apply = LinkedInEasyApply(
                apply_browser,
                cv_filename=_text(cv_filename) or None,
                cv_path=_text(cv_path) or None,
                max_steps=max(1, int(max_steps)),
            )

    # -- search ------------------------------------------------------------ #
    def search(self, query: object = None) -> list[dict[str, Any]]:
        """Return normalized job postings as plain dictionaries.

        The runner receives a :class:`linkedin_provider.LinkedInSearchQuery`
        built by :class:`LinkedInSourceProvider`; only safe posting fields are
        returned to the caller.
        """

        if self._provider is None:
            raise LinkedInOpsUnavailable("linkedin search is not configured")

        # Only one Playwright sync connection may be active in this thread.
        # Drop any apply session/page before the search runner connects.
        self._close_apply_page()
        pm_query = normalize_search_query(query, default_limit=self._settings.limit)
        try:
            try:
                postings = self._provider.search(pm_query)
            except LinkedInRunnerError:
                # A long-lived API process can keep a stale CDP/Playwright page.
                # Reconnect once and retry; a second failure is real.
                runner = getattr(self._provider, "_runner", None)
                disconnect = getattr(runner, "disconnect", None)
                if not callable(disconnect):
                    raise
                try:
                    disconnect()
                except Exception:  # noqa: BLE001 - cleanup is best-effort
                    pass
                postings = self._provider.search(pm_query)
            except Exception as exc:  # noqa: BLE001 - normalize provider boundary
                raise LinkedInRunnerError("search", cause=exc) from exc
        finally:
            # Free the Playwright connection before the apply adapter runs.
            self._disconnect_runner()

        results: list[dict[str, Any]] = []
        for posting in postings:
            data = posting.to_dict()
            tags = data.get("tags") or []
            data["channel"] = derive_channel(
                data.get("url", ""),
                easy_apply="easy_apply" in tags,
                source=data.get("source", ""),
            )
            results.append(data)
        return results

    # -- Easy Apply -------------------------------------------------------- #
    def prepare_apply(
        self,
        job_url: str,
        profile: Optional[Mapping[str, Any]] = None,
        answers: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        """Open the job and stop at the review page.

        Returns the state-machine result as a dictionary, including the
        one-time ``confirmation_token`` when ``status == "preview_ready"``.
        The token is only a capability for :meth:`submit`; it is never logged.
        """

        if self._apply is None:
            raise LinkedInOpsUnavailable("linkedin apply is not configured")

        url = _text(job_url)
        if not url:
            raise ValueError("job_url is required")
        if profile is None:
            profile = {}
        if not isinstance(profile, Mapping):
            raise TypeError("profile must be a mapping")

        with self._lock:
            # Start every prepare from a clean apply page/session.  A previous
            # failed or abandoned prepare (or a search runner connection) must
            # not leave a modal/lease/extra Playwright sync in this thread.
            self._disconnect_runner()
            self._close_apply_page()
            result = self._apply.prepare(url, profile, answers=answers)
            if result.status != "preview_ready":
                self._close_apply_page()
            return result.to_dict(include_confirmation_token=True)

    def submit(self, confirmation_token: object = None) -> dict[str, Any]:
        """Consume the pending token and submit at most once.

        A missing, invalid or already-consumed token yields a ``needs_human``
        result and never clicks Submit.  The token is excluded from the
        returned dictionary.
        """

        if self._apply is None:
            raise LinkedInOpsUnavailable("linkedin apply is not configured")

        with self._lock:
            try:
                result = self._apply.submit(_text(confirmation_token))
            finally:
                # Preserve no page/token state after a terminal submit attempt.
                self._close_apply_page()
            # Never echo the token, even if a future state machine keeps it.
            return result.to_dict(include_confirmation_token=False)

    def _close_apply_page(self) -> None:
        """Best-effort close of the apply adapter's owned page (never third-party)."""

        apply_engine = self._apply
        browser = getattr(apply_engine, "browser", None)
        reset = getattr(browser, "reset", None)
        if callable(reset):
            try:
                reset()
                return
            except Exception:  # noqa: BLE001 - fall back to close
                pass
        closer = getattr(browser, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # noqa: BLE001 - cleanup must never break prepare
                pass

    def _disconnect_runner(self) -> None:
        """Best-effort disconnect of the read-only search runner."""

        provider = self._provider
        runner = getattr(provider, "_runner", None)
        disconnect = getattr(runner, "disconnect", None)
        if callable(disconnect):
            try:
                disconnect()
            except Exception:  # noqa: BLE001 - cleanup is best-effort
                pass


# --------------------------------------------------------------------------- #
# lazy browser_runner factories
# --------------------------------------------------------------------------- #
def _import_browser_runner():
    try:
        import browser_runner  # noqa: PLC0415 - intentionally lazy
    except Exception as exc:  # noqa: BLE001 - browser adapters are optional
        raise LinkedInOpsUnavailable("browser runner is not available") from exc
    return browser_runner


def _call_factory(factory: Any, env: Mapping[str, str]) -> Any:
    """Call a zero- or one-argument factory without swallowing its errors."""

    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory(env)

    positional = [
        parameter
        for parameter in signature.parameters.values()
        if parameter.kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    varargs = any(
        parameter.kind is inspect.Parameter.VAR_POSITIONAL
        for parameter in signature.parameters.values()
    )
    if positional or varargs:
        return factory(env)
    return factory()


def _factory_from_module(module: Any, names: tuple[str, ...]) -> Any:
    for name in names:
        candidate = getattr(module, name, None)
        if callable(candidate):
            return candidate
    return None


def build_runner_from_env(
    env: Optional[Mapping[str, str]] = None,
) -> LinkedInBrowserRunner:
    """Build the LinkedIn browser runner lazily from ``browser_runner``.

    The browser adapter module is imported only when this function is called,
    so importing :mod:`personal_linkedin` (or the API) never requires
    Playwright or any browser dependency.
    """

    module = _import_browser_runner()
    source = _env(env)

    factory = _factory_from_module(
        module,
        ("build_runner", "runner_from_env", "build_linkedin_runner"),
    )
    if factory is not None:
        return _call_factory(factory, source)

    runner_cls = getattr(module, "BrowserRunner", None)
    from_env = getattr(runner_cls, "from_env", None) if runner_cls is not None else None
    if callable(from_env):
        return _call_factory(from_env, source)

    raise LinkedInOpsUnavailable("browser runner factory is not configured")


def build_apply_browser_from_env(
    env: Optional[Mapping[str, str]] = None,
) -> ApplyBrowser:
    """Build the Easy Apply browser lazily from ``browser_runner``."""

    module = _import_browser_runner()
    source = _env(env)

    factory = _factory_from_module(
        module,
        ("build_apply_browser", "apply_browser_from_env", "build_browser"),
    )
    if factory is not None:
        return _call_factory(factory, source)

    browser_cls = getattr(module, "ApplyBrowserAdapter", None)
    from_env = getattr(browser_cls, "from_env", None) if browser_cls is not None else None
    if callable(from_env):
        return _call_factory(from_env, source)

    raise LinkedInOpsUnavailable("apply browser factory is not configured")


def build_ops_from_env(env: Optional[Mapping[str, str]] = None) -> LinkedInOps:
    """Build a :class:`LinkedInOps` from environment-selected adapters.

    Search and apply are independent: if only the runner is available, search
    still works and ``prepare_apply`` fails closed with
    :class:`LinkedInOpsUnavailable`.  This keeps a missing apply adapter from
    disabling read-only search.
    """

    source = _env(env)
    runner = build_runner_from_env(source)

    try:
        apply_browser: Optional[ApplyBrowser] = build_apply_browser_from_env(source)
    except LinkedInOpsUnavailable:
        # A single adapter may implement both protocols.
        apply_browser = runner if isinstance(runner, ApplyBrowser) else None

    return LinkedInOps(
        runner=runner,
        apply_browser=apply_browser,
        cv_filename=_text(source.get(CV_FILENAME_ENV)) or None,
        cv_path=_text(source.get(CV_PATH_ENV)) or None,
        default_keywords=_text(source.get("LINKEDIN_SEARCH_KEYWORDS"))
        or DEFAULT_KEYWORDS,
        salary_min_usd_month=_float(
            source.get("LINKEDIN_SALARY_MIN_USD_MONTH"), SALARY_MIN_USD_MONTH
        ),
        salary_max_usd_month=_float(
            source.get("LINKEDIN_SALARY_MAX_USD_MONTH"), SALARY_MAX_USD_MONTH
        ),
        limit=_int(source.get(SEARCH_LIMIT_ENV), DEFAULT_SEARCH_LIMIT),
        max_steps=_int(source.get(MAX_STEPS_ENV), DEFAULT_MAX_STEPS, minimum=1),
    )
