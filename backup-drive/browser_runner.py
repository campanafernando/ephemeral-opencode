"""Playwright/CDP adapter for LinkedIn (read + Easy Apply primitives).

This module is the *only* place that talks to a real browser.  It is written so
that importing it never imports Playwright, launches a browser or opens a
socket; the driver is imported lazily the first time a page is needed.

Safety rules baked in here:

* connect to the **existing** Chromium exposed over CDP and reuse
  ``browser.contexts[0]`` -- never launch a browser, never create a context,
  never clear cookies and never close the browser;
* open one page per job and close only that page when done;
* keep the browser's user agent untouched (no UA override, no stealth tricks);
* never solve CAPTCHA / checkpoint challenges -- detect them and surface a
  ``needs_human`` reason instead;
* return plain data / human-readable errors, never a DOM dump.

The two public adapters are:

:class:`PlaywrightLinkedInRunner`
    Implements :class:`linkedin_provider.LinkedInBrowserRunner`
    (``search(query) -> list[dict]`` and ``detail(url) -> dict``).

:class:`PlaywrightApplyBrowser`
    Implements :class:`linkedin_apply.ApplyBrowser` primitives used by the
    Easy Apply state machine.

Both accept an injected ``session``/``page`` so tests can run without the
``playwright`` package or a browser binary.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence
from urllib.parse import urlencode, urljoin, urlsplit

__all__ = [
    "DEFAULT_CDP_URL",
    "BrowserRunnerConfig",
    "BrowserRunnerError",
    "BrowserAttachError",
    "BrowserRendererUnavailableError",
    "BrowserNeedsHumanError",
    "PageLease",
    "ATTACH_TIMEOUT",
    "ATTACH_CONNECT_ERROR",
    "RENDERER_UNAVAILABLE",
    "CdpBrowserSession",
    "PlaywrightLinkedInRunner",
    "PlaywrightApplyBrowser",
    "build_runner",
    "build_apply_browser",
    "detect_needs_human",
    "build_search_url",
    # selectors
    "SEARCH_CARD_SELECTOR",
    "SEARCH_CARD_LINK_SELECTOR",
    "SEARCH_TITLE_SELECTOR",
    "SEARCH_COMPANY_SELECTOR",
    "SEARCH_LOCATION_SELECTOR",
    "SEARCH_SALARY_SELECTOR",
    "SEARCH_EASY_APPLY_SELECTOR",
    "DETAIL_TITLE_SELECTOR",
    "DETAIL_COMPANY_SELECTOR",
    "DETAIL_LOCATION_SELECTOR",
    "DETAIL_SALARY_SELECTOR",
    "DETAIL_DESCRIPTION_SELECTOR",
    "DETAIL_EASY_APPLY_SELECTOR",
    "MODAL_SELECTOR",
    "INPUT_SELECTOR",
    "CAPTCHA_SELECTOR",
    "CHECKPOINT_SELECTOR",
    "LOGIN_SELECTOR",
]

DEFAULT_CDP_URL = "http://browser:9223"

LINKEDIN_BASE = "https://www.linkedin.com"
LINKEDIN_JOBS_PATH = "/jobs/search/"

#: Hard cap on text handed back to the state machine / results.  This is a
#: text-length cap, not a DOM dump: only normalized inner text is returned.
MAX_MODAL_TEXT_CHARS = 20_000
MAX_DESCRIPTION_CHARS = 4_000

#: ``needs_human`` reason codes (same vocabulary as ``linkedin_apply``).
REASON_CAPTCHA = "captcha"
REASON_LOGIN = "login"
REASON_CHECKPOINT = "checkpoint"

# --------------------------------------------------------------------------- #
# selectors (kept as constants so a fake/test or a future caller can override)
# --------------------------------------------------------------------------- #
SEARCH_CARD_SELECTOR = (
    "div[role='button'][componentkey^='job-card-component-ref-'], "
    "li.jobs-search-results__list-item, "
    "li.scaffold-layout__list-item, "
    "div.job-card-container"
)
SEARCH_CARD_LINK_SELECTOR = (
    "a.job-card-container__link, "
    "a.job-card-list__title, "
    "a[href*='/jobs/view/']"
)
SEARCH_TITLE_SELECTOR = (
    "a.job-card-container__link, "
    "a.job-card-list__title, "
    "a[href*='/jobs/view/']"
)
SEARCH_COMPANY_SELECTOR = (
    ".job-card-container__company-name, "
    ".job-card-container__primary-description, "
    ".artdeco-entity-lockup__subtitle"
)
SEARCH_LOCATION_SELECTOR = (
    ".job-card-container__metadata-item, "
    ".artdeco-entity-lockup__caption, "
    ".job-card-container__metadata-wrapper"
)
SEARCH_SALARY_SELECTOR = (
    ".job-card-container__salary-info, "
    ".job-card-list__salary, "
    "[class*='salary']"
)
SEARCH_EASY_APPLY_SELECTOR = (
    ".job-card-container__footer-item--easy-apply, "
    ".job-card-container__apply-method, "
    "[class*='easy-apply']"
)

DETAIL_TITLE_SELECTOR = (
    "h1.job-details-jobs-unified-top-card__job-title, "
    "h1.t-24.t-bold.inline, "
    "h1"
)
DETAIL_COMPANY_SELECTOR = (
    ".job-details-jobs-unified-top-card__company-name, "
    ".jobs-unified-top-card__company-name, "
    ".topcard__org-name-link"
)
DETAIL_LOCATION_SELECTOR = (
    ".job-details-jobs-unified-top-card__primary-description, "
    ".job-details-jobs-unified-top-card__workplace-type, "
    ".jobs-unified-top-card__bullet, "
    ".topcard__flavor--bullet"
)
DETAIL_SALARY_SELECTOR = (
    ".jobs-unified-top-card__salary-info, "
    ".job-details-jobs-unified-top-card__salary-info, "
    "[class*='salary']"
)
DETAIL_DESCRIPTION_SELECTOR = (
    "#job-details, "
    ".jobs-description-content__text, "
    ".jobs-box__html-content, "
    "article.jobs-description__container"
)
DETAIL_EASY_APPLY_SELECTOR = (
    "button.jobs-apply-button, "
    "button[aria-label*='Easy Apply' i]"
)

MODAL_SELECTOR = (
    ".jobs-easy-apply-modal, "
    ".artdeco-modal, "
    "dialog[open], "
    "div[role='dialog']"
)
INPUT_SELECTOR = "input, select, textarea"

# LinkedIn renders radio option text in a sibling ``<p>`` rather than in the
# input's accessible label (the aria-label is the question).  Walk up to the
# first ancestor row that contains exactly one non-empty paragraph.
_RADIO_OPTION_TEXT_JS = """
el => {
  let node = el.parentElement;
  while (node && node.tagName && node.tagName.toLowerCase() !== 'fieldset') {
    const texts = Array.from(node.querySelectorAll('p'))
      .map(p => (p.innerText || '').trim())
      .filter(Boolean);
    if (texts.length === 1) return texts[0];
    node = node.parentElement;
  }
  return '';
}
"""

# A native radio group often has no ``required`` attribute.  LinkedIn marks
# the question with a trailing ``*`` and may use ``aria-required`` on the
# fieldset/legend instead.
_RADIO_GROUP_REQUIRED_JS = """
el => {
  if (el.required || el.getAttribute('aria-required') === 'true') return true;
  const fs = el.closest('fieldset');
  if (!fs) return false;
  if (fs.getAttribute('aria-required') === 'true') return true;
  const legend = fs.querySelector('legend');
  if (legend && (legend.innerText || '').trim().endsWith('*')) return true;
  const radios = fs.querySelectorAll('input[type=radio]');
  if (Array.from(radios).some(r => r.required ||
      r.getAttribute('aria-required') === 'true')) return true;
  const prev = fs.previousElementSibling;
  if (prev && (prev.innerText || '').trim().endsWith('*')) return true;
  return false;
}
"""

CAPTCHA_SELECTOR = (
    "iframe[src*='captcha' i], "
    "div.g-recaptcha, "
    "div.h-captcha, "
    "#captcha-internal, "
    "[data-sitekey]"
)
CHECKPOINT_SELECTOR = (
    "form[action*='checkpoint' i], "
    "#checkpoint, "
    "[data-test-id*='checkpoint' i], "
    "[data-test-id*='challenge' i]"
)
LOGIN_SELECTOR = (
    "form.login-form, "
    "input[name='session_key'], "
    "input[name='session_password']"
)

# --------------------------------------------------------------------------- #
# errors
# --------------------------------------------------------------------------- #
class BrowserRunnerError(RuntimeError):
    """Human-readable browser error that never includes credentials.

    Only the exception *type* is copied into the message so tokens, cookies or
    URLs with tracking parameters cannot leak into logs.  The original
    exception is still chained for debugging.
    """

    def __init__(self, message: str, *, cause: Optional[BaseException] = None) -> None:
        self.cause_type = type(cause).__name__ if cause is not None else ""
        suffix = f" ({self.cause_type})" if self.cause_type else ""
        super().__init__(f"{message}{suffix}")


#: Stable, safe attach/renderer failure reasons (never contain URL/token text).
ATTACH_TIMEOUT = "attach_timeout"
ATTACH_CONNECT_ERROR = "connect_error"
RENDERER_UNAVAILABLE = "renderer_unavailable"
_ATTACH_REASONS = frozenset({ATTACH_TIMEOUT, ATTACH_CONNECT_ERROR})


def _attach_reason(exc: Optional[BaseException]) -> str:
    """Classify an attach failure by exception *type* only."""

    if exc is None:
        return ATTACH_CONNECT_ERROR
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return ATTACH_TIMEOUT
    return ATTACH_CONNECT_ERROR


class BrowserAttachError(BrowserRunnerError):
    """Playwright could not attach to the existing CDP endpoint.

    ``reason`` is one of ``attach_timeout`` or ``connect_error`` so the health
    watchdog can report a stuck attach as ``stale`` instead of ``unknown``.
    Only the exception type is copied into the message, never the endpoint or
    token.
    """

    def __init__(
        self,
        reason: str,
        *,
        cause: Optional[BaseException] = None,
        attempts: int = 0,
    ) -> None:
        self.reason = reason if reason in _ATTACH_REASONS else ATTACH_CONNECT_ERROR
        self.attempts = max(0, int(attempts))
        super().__init__(
            f"could not connect to the existing browser over CDP ({self.reason})",
            cause=cause,
        )


class BrowserRendererUnavailableError(BrowserRunnerError):
    """No renderer can be used: new pages crash and no safe page is available.

    This is a *stale* browser condition (``renderer_unavailable``) that needs a
    human restart; every existing page may still answer, but creating a new
    renderer fails.  The message never includes a URL/token.
    """

    reason = RENDERER_UNAVAILABLE

    def __init__(self, *, cause: Optional[BaseException] = None) -> None:
        super().__init__(
            f"no usable browser page ({RENDERER_UNAVAILABLE}); "
            "refusing to keep creating renderers",
            cause=cause,
        )


class BrowserNeedsHumanError(BrowserRunnerError):
    """A challenge or auth wall requires a human; automated work must stop."""

    def __init__(self, reason: str) -> None:
        self.reason = str(reason)
        # The reason word is part of the message on purpose: linkedin_apply's
        # click-failure classifier reads "captcha" / "login" / "checkpoint".
        super().__init__(f"needs human: {self.reason}")


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #
def _env_text(env: Mapping[str, str], name: str, default: str = "") -> str:
    value = env.get(name)
    if value is None:
        return default
    return str(value).strip()


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return max(0, value)


@dataclass(frozen=True)
class BrowserRunnerConfig:
    """Runtime configuration, normally built with :meth:`from_env`.

    ``user_agent`` is intentionally absent: this adapter never changes the
    existing browser's user agent.
    """

    cdp_url: str = DEFAULT_CDP_URL
    cdp_token: str = ""
    connect_timeout_ms: int = 15_000
    #: Bounded retries for the CDP attach.  A stuck page can make the first
    #: Playwright handshake time out even though the endpoint is healthy; one
    #: retry recovers without ever opening a context or touching cookies.
    connect_attempts: int = 2
    navigation_timeout_ms: int = 45_000
    selector_timeout_ms: int = 10_000
    action_timeout_ms: int = 15_000
    max_page_size: int = 25

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "BrowserRunnerConfig":
        source: Mapping[str, str] = os.environ if env is None else env
        return cls(
            cdp_url=(_env_text(source, "BROWSER_CDP_URL", DEFAULT_CDP_URL) or DEFAULT_CDP_URL).rstrip("/"),
            # BROWSER_CDP_TOKEN is the production name; CDP_TOKEN is accepted
            # for parity with the panel / browser service.
            cdp_token=(
                _env_text(source, "BROWSER_CDP_TOKEN")
                or _env_text(source, "CDP_TOKEN")
            ),
            connect_timeout_ms=_env_int(source, "BROWSER_CONNECT_TIMEOUT_MS", 15_000),
            connect_attempts=max(
                1, _env_int(source, "BROWSER_CONNECT_ATTEMPTS", 2)
            ),
            navigation_timeout_ms=_env_int(source, "BROWSER_NAVIGATION_TIMEOUT_MS", 45_000),
            selector_timeout_ms=_env_int(source, "BROWSER_SELECTOR_TIMEOUT_MS", 10_000),
            action_timeout_ms=_env_int(source, "BROWSER_ACTION_TIMEOUT_MS", 15_000),
            max_page_size=max(1, _env_int(source, "BROWSER_MAX_PAGE_SIZE", 25)),
        )


# --------------------------------------------------------------------------- #
# challenge detection
# --------------------------------------------------------------------------- #
_CAPTCHA_MARKERS = (
    "complete the captcha",
    "solve the captcha",
    "not a robot",
    "prove you are human",
    "prove you re human",
    "verify you are human",
    "verify you re human",
    "verify that you are human",
    "human verification",
    "checking your browser",
    "cf-challenge",
)
_LOGIN_MARKERS = (
    "/login",
    "/uas/login",
    "/signin",
    "/auth/",
    "authwall",
    "sign in to continue",
    "log in to continue",
    "sign in to apply",
    "log in to apply",
    "session expired",
)
_CHECKPOINT_MARKERS = (
    "checkpoint",
    "security check",
    "security verification",
    "verify your identity",
    "confirm your identity",
    "unusual activity",
    "authwall",
)


def _contains_any(haystack: str, needles: Sequence[str]) -> bool:
    return any(needle in haystack for needle in needles)


def detect_needs_human(
    url: object,
    text: object = "",
    *,
    has_captcha: bool = False,
    has_checkpoint: bool = False,
    has_login: bool = False,
) -> Optional[str]:
    """Return a ``needs_human`` reason code or ``None``.

    CAPTCHA wins over login, which wins over checkpoint, matching the
    ``linkedin_apply`` classifier.  The caller never solves the challenge.
    """

    haystack = f"{url or ''}\n{text or ''}".lower()
    if has_captcha or _contains_any(haystack, _CAPTCHA_MARKERS):
        return REASON_CAPTCHA
    # A login wall often lives at /checkpoint/.../login; classify it as login
    # because the required action is authentication.
    if has_login or _contains_any(haystack, _LOGIN_MARKERS):
        return REASON_LOGIN
    if has_checkpoint or _contains_any(haystack, _CHECKPOINT_MARKERS):
        return REASON_CHECKPOINT
    return None


# --------------------------------------------------------------------------- #
# small locator helpers (all failures are treated as "not found")
# --------------------------------------------------------------------------- #
def _clean_card_lines(lines: Sequence[str]) -> list[str]:
    """Normalize LinkedIn's duplicated/annotated card lines."""

    cleaned: list[str] = []
    for raw in lines:
        line = str(raw or "").strip()
        if not line:
            continue
        lowered = line.lower()
        if lowered.startswith("selecionada,"):
            line = line.split(",", 1)[1].strip()
            lowered = line.lower()
        if lowered in {"·", "visto", "candidatura simplificada", "avaliando candidaturas"}:
            continue
        if lowered.startswith(
            ("anunciada ", "há ", "ha ", "seja uma ", "benefício", "beneficio")
        ):
            continue
        if not cleaned or cleaned[-1].lower() != lowered:
            cleaned.append(line)
    return cleaned


def _looks_like_salary(text: str) -> bool:
    value = str(text or "").lower()
    if not value:
        return False
    if any(token in value for token in ("$", "€", "£", "r$", "usd", "brl", "eur", "gbp")):
        return True
    if re.search(r"\b\d+\s*[kK]\b", value):
        return True
    return any(
        token in value
        for token in ("/h", "/hr", "/hour", "/year", "/yr", "/month", "/mo", "por hora", "por ano", "por mês")
    )


def _safe_count(locator: Any) -> int:
    if locator is None:
        return 0
    try:
        return int(locator.count())
    except Exception:  # noqa: BLE001 - locator APIs vary across fakes/versions
        return 0


def _first_locator(scope: Any, selectors: Iterable[str]) -> Any:
    if scope is None:
        return None
    for selector in selectors:
        try:
            locator = scope.locator(selector)
        except Exception:  # noqa: BLE001
            continue
        count = _safe_count(locator)
        if count <= 0:
            continue
        # ATS pages often render a hidden duplicate form before the visible
        # one (Inhire does this).  Always prefer a visible match so clicks and
        # fills hit the form the operator is actually looking at.
        if count > 1:
            for index in range(count):
                try:
                    candidate = locator.nth(index)
                    if candidate.is_visible():
                        return candidate
                except Exception:  # noqa: BLE001
                    continue
        try:
            return locator.first
        except Exception:  # noqa: BLE001
            return locator
    return None


def _locator_text(locator: Any, *, timeout: Optional[int] = None) -> str:
    if locator is None:
        return ""
    try:
        text = locator.inner_text(timeout=timeout) if timeout is not None else locator.inner_text()
    except TypeError:
        try:
            text = locator.inner_text()
        except Exception:  # noqa: BLE001
            return ""
    except Exception:  # noqa: BLE001
        return ""
    return " ".join(str(text or "").split())


def _first_text(scope: Any, selectors: Iterable[str], *, timeout: Optional[int] = None) -> str:
    return _locator_text(_first_locator(scope, selectors), timeout=timeout)


def _first_attr(scope: Any, selectors: Iterable[str], name: str) -> str:
    locator = _first_locator(scope, selectors)
    if locator is None:
        return ""
    try:
        return str(locator.get_attribute(name) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _safe_eval(locator: Any, expression: str, default: Any = None) -> Any:
    if locator is None:
        return default
    try:
        return locator.evaluate(expression)
    except Exception:  # noqa: BLE001
        return default


def _selector_present(page: Any, selector: str) -> bool:
    if page is None:
        return False
    try:
        return _safe_count(page.locator(selector)) > 0
    except Exception:  # noqa: BLE001
        return False


def _css_attr(value: object) -> str:
    return str(value or "").replace("\\", "\\\\").replace('"', '\\"')


def _norm(value: object) -> str:
    text = str(value or "").strip().lower()
    return re.sub(r"\s+", " ", text)


# --------------------------------------------------------------------------- #
# connection
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PageLease:
    """A page handed to a caller plus whether this session created it.

    ``owned`` pages may be closed by :meth:`CdpBrowserSession.close_page`;
    borrowed pages (an existing tab) are never closed by automation.
    """

    page: Any
    owned: bool


#: URL fragments that mean a tab belongs to a human (Telegram/auth/challenge),
#: never to automation.  Borrowing these would disturb the operator.
_UNSAFE_PAGE_MARKERS = (
    "telegram",
    "t.me/",
    "whatsapp",
    "web.whatsapp.com",
    "discord",
    "/login",
    "/uas/login",
    "/checkpoint",
    "authwall",
    "captcha",
    "challenge",
)


def _page_url(page: Any) -> str:
    try:
        return str(getattr(page, "url", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def _page_is_open(page: Any) -> bool:
    if page is None:
        return False
    try:
        closed = page.is_closed()
    except Exception:  # noqa: BLE001 - fakes/older drivers lack is_closed
        closed = False
    return not bool(closed)


def _page_has_open_dialog(page: Any) -> bool:
    """Best-effort check for an open modal (Easy Apply/consent) on a tab."""

    try:
        locator = page.locator("dialog[open]")
        return int(locator.count()) > 0
    except Exception:  # noqa: BLE001 - fakes/older drivers
        return False


_CAPTCHA_OVERLAY_SELECTORS = (
    "[data-captcha-widget]",
    "[data-sentry-component='TurnstileChallenge']",
    "[data-captcha-widget='turnstile' i]",
)


def _page_has_captcha_overlay(page: Any) -> bool:
    """True when a tab is blocked by a visible verification card."""

    if page is None:
        return False
    for selector in _CAPTCHA_OVERLAY_SELECTORS:
        try:
            locator = page.locator(selector)
            if int(locator.count()) > 0 and locator.first.is_visible():
                return True
        except Exception:  # noqa: BLE001 - probe is best effort
            continue
    return False


def _same_job_page(current: str, target: str) -> bool:
    """Compare host + stable job id, ignoring the human-readable slug."""

    def key(value: str):
        try:
            parts = urlsplit(str(value or ""))
        except ValueError:
            return None
        host = (parts.hostname or "").lower()
        if parts.scheme not in {"http", "https"} or not host:
            return None
        segments = [item for item in (parts.path or "").split("/") if item]
        for index, segment in enumerate(segments):
            if re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                segment,
                re.IGNORECASE,
            ) or segment.isdigit():
                segments = segments[: index + 1]
                break
        return host, tuple(segments)

    left, right = key(current), key(target)
    return bool(left and right and left == right)


def _page_is_safe_to_borrow(page: Any) -> bool:
    """True when an existing tab is not a human/auth tab we must not disturb."""

    if not _page_is_open(page):
        return False
    if _page_has_open_dialog(page):
        # A page holding an Easy Apply/consent dialog must not be leased to a
        # search or a second prepare; let the caller create/reuse another tab.
        return False
    if _page_has_captcha_overlay(page):
        # Never borrow a tab that is stuck on a verification card; the caller
        # may still use a clean same-host tab.
        return False
    url = _page_url(page)
    lowered = url.lower()
    if lowered.startswith(("about:", "chrome:", "devtools:")):
        # A blank/internal tab holds no third-party state; it is safe to reuse.
        return lowered.startswith("about:")
    if not lowered:
        return False
    return not any(marker in lowered for marker in _UNSAFE_PAGE_MARKERS)


class CdpBrowserSession:
    """Lazy connection to the already-running Chromium over CDP.

    Only the browser's existing first context is ever used.  ``disconnect``
    stops Playwright's driver process (closing our connection) and deliberately
    does **not** call ``browser.close()``.
    """

    def __init__(
        self,
        config: Optional[BrowserRunnerConfig] = None,
        *,
        playwright_factory: Any = None,
    ) -> None:
        self.config = config or BrowserRunnerConfig.from_env()
        self._playwright_factory = playwright_factory
        self._playwright: Any = None
        self._browser: Any = None
        # Pages this session created itself (the only ones it may close) and
        # the current reusable automation page.  An existing tab we borrow is
        # never added here and therefore never closed.
        self._owned_pages: list[Any] = []
        self._pool_page: Any = None
        # Once renderer creation crashes, stop retrying it for this session:
        # fall back to an existing page for every later acquire.
        self._create_disabled = False
        self._create_error: Optional[BaseException] = None

    # -- lazy connection -------------------------------------------------- #
    def _connect(self) -> Any:
        """Attach to the existing Chromium with bounded, safe retries.

        Each attempt gets a *fresh* Playwright driver (the previous one is
        always stopped, so a stuck driver can never be reused).  No context is
        created, cookies are never touched and ``browser.close()`` is never
        called.  The final failure is a typed :class:`BrowserAttachError` whose
        ``reason`` distinguishes a timeout from a connection error.
        """

        attempts = max(1, int(getattr(self.config, "connect_attempts", 1)))
        last_exc: Optional[BaseException] = None

        for _ in range(attempts):
            # Start every attempt from a clean driver/browser handle.
            self._stop_playwright()
            self._browser = None
            try:
                factory = self._playwright_factory
                if factory is None:
                    # Lazy import: importing this module must work without
                    # Playwright installed (tests, API process, health checks).
                    from playwright.sync_api import sync_playwright  # type: ignore import-not-found

                    factory = sync_playwright
                self._playwright = factory().start()
                headers = (
                    {"X-CDP-Token": self.config.cdp_token}
                    if self.config.cdp_token
                    else None
                )
                browser = self._playwright.chromium.connect_over_cdp(
                    self.config.cdp_url,
                    headers=headers,
                    timeout=self.config.connect_timeout_ms,
                )
            except Exception as exc:  # noqa: BLE001 - normalize, never leak token/URL
                last_exc = exc
                # Always tear the driver down: a half-started Playwright
                # process would otherwise stay attached to the event loop.
                self._stop_playwright()
                continue

            if not list(getattr(browser, "contexts", []) or []):
                self._stop_playwright()
                raise BrowserRunnerError(
                    "existing browser has no context; refusing to create a new one"
                )
            return browser

        raise BrowserAttachError(
            _attach_reason(last_exc),
            cause=last_exc,
            attempts=attempts,
        ) from last_exc

    @property
    def browser(self) -> Any:
        if self._browser is None:
            self._browser = self._connect()
        return self._browser

    def context(self) -> Any:
        contexts = list(getattr(self.browser, "contexts", []) or [])
        if not contexts:
            raise BrowserRunnerError(
                "existing browser has no context; refusing to create a new one"
            )
        # Reuse the existing context.  Never call new_context().
        return contexts[0]

    # -- page lease / pool ------------------------------------------------- #
    def _configure_page(self, page: Any) -> Any:
        try:
            page.set_default_navigation_timeout(self.config.navigation_timeout_ms)
            page.set_default_timeout(self.config.selector_timeout_ms)
        except Exception:  # noqa: BLE001 - timeouts are best-effort
            pass
        return page

    def list_pages(self) -> list[Any]:
        """List the browser's current tabs without navigating or closing them."""

        self.browser
        return self._list_pages()

    def _list_pages(self) -> list[Any]:
        try:
            context = self.context()
        except Exception:  # noqa: BLE001
            return []
        pages = getattr(context, "pages", None)
        if callable(pages):  # pragma: no cover - Playwright exposes a list
            try:
                pages = pages()
            except Exception:  # noqa: BLE001
                return []
        try:
            return list(pages or [])
        except Exception:  # noqa: BLE001
            return []

    def _find_existing_page(self) -> Any:
        """Return a safe existing tab to borrow, or ``None``.

        Only tabs that are open and not human/auth/challenge pages qualify.
        Nothing is navigated, closed or otherwise mutated here.
        """

        preferred = self._pool_page
        if preferred is not None and _page_is_safe_to_borrow(preferred):
            return preferred
        blank: Any = None
        for page in self._list_pages():
            if not _page_is_safe_to_borrow(page):
                continue
            # Prefer a real http(s) tab (e.g. the LinkedIn job page) over a
            # blank target: newly created blank targets can be the crashed
            # renderers we are trying to avoid.
            if _page_url(page).lower().startswith("about:"):
                blank = blank or page
                continue
            return page
        return blank

    def acquire_page(self, *, prefer_new: bool = False) -> PageLease:
        """Lease the automation page, creating at most one new renderer.

        Creating a renderer is currently fragile on the remote browser
        (``Target crashed``).  We therefore try *once* and then fall back to a
        safe existing tab.  If neither works we raise a typed
        :class:`BrowserRendererUnavailableError` so health reports
        ``stale:renderer_unavailable`` instead of ``unknown``.

        ``prefer_new=True`` makes the caller try a fresh page before reusing a
        pool/borrowed tab.  The apply adapter uses it so it never navigates a
        page currently leased by the search runner.
        """

        pool = self._pool_page
        if pool is not None and not prefer_new:
            # A pooled page can have been handed to another adapter/session
            # and now hold an Easy Apply/consent dialog.  Reusing it would make
            # the next search navigate a modal page and fail; create a fresh
            # page instead.
            if _page_is_open(pool) and _page_is_safe_to_borrow(pool):
                return PageLease(page=pool, owned=True)
            self._forget_owned(pool)

        create_error: Optional[BaseException] = self._create_error
        if not self._create_disabled:
            try:
                page = self.context().new_page()
            except Exception as exc:  # noqa: BLE001 - crash/timeout: fall back
                # Do not keep trying: a crashed renderer stays broken until a
                # human restarts the browser.
                self._create_disabled = True
                self._create_error = create_error = exc
            else:
                self._configure_page(page)
                self._owned_pages.append(page)
                self._pool_page = page
                return PageLease(page=page, owned=True)

        borrowed = self._find_existing_page()
        if borrowed is not None:
            owned = any(item is borrowed for item in self._owned_pages)
            if owned:
                # Remember it so subsequent calls reuse the same automation tab.
                self._pool_page = borrowed
            return PageLease(page=borrowed, owned=owned)

        raise BrowserRendererUnavailableError(cause=create_error)

    def current_page(self) -> Any:
        """Return the last safe http(s) tab, preferring the operator's view.

        Telegram/auth tabs are never returned.  A verification card is allowed
        here: the conversational agent must be able to read it and tell the
        operator that a human gate is blocking the form.
        """

        candidates: list[Any] = []
        for page in self._list_pages():
            if not _page_is_open(page):
                continue
            url = _page_url(page)
            lowered = url.lower()
            if not lowered.startswith(("http://", "https://")):
                continue
            if any(marker in lowered for marker in _UNSAFE_PAGE_MARKERS):
                continue
            candidates.append(page)
        return candidates[-1] if candidates else None

    def acquire_for_url(self, url: str) -> PageLease:
        """Prefer a clean existing tab on the same host (e.g. Inhire).

        Reusing the operator's already-open ATS tab avoids re-triggering the
        anti-bot challenge that a brand-new renderer often gets.  A tab with a
        visible verification card is never borrowed.
        """

        try:
            target_host = (urlsplit(str(url or "")).hostname or "").lower()
        except ValueError:
            target_host = ""
        if target_host:
            for page in self._list_pages():
                if not _page_is_safe_to_borrow(page):
                    continue
                try:
                    page_host = (urlsplit(_page_url(page)).hostname or "").lower()
                except ValueError:
                    continue
                if page_host != target_host:
                    continue
                owned = any(item is page for item in self._owned_pages)
                if owned:
                    self._pool_page = page
                return PageLease(page=page, owned=owned)
        return self.acquire_page(prefer_new=False)

    def release_page(self, lease: Optional[PageLease]) -> None:
        """Return a lease.

        Owned pages stay in the pool for reuse (creating renderers is
        expensive/fragile); borrowed pages are simply forgotten.  Nothing is
        closed here, so a third-party tab can never be closed by accident.
        """

        if lease is None or not lease.owned:
            return
        if not _page_is_open(lease.page):
            self._forget_owned(lease.page)

    def new_page(self) -> Any:
        """Backwards-compatible helper returning a leased page.

        Callers that need to know whether the page may be closed should use
        :meth:`acquire_page`; :meth:`close_page` is safe for either case.
        """

        return self.acquire_page().page

    def _forget_owned(self, page: Any) -> None:
        self._owned_pages = [item for item in self._owned_pages if item is not page]
        if self._pool_page is page:
            self._pool_page = None

    def close_page(self, page: Any) -> None:
        """Close a page this session created; never a third-party tab."""

        if page is None:
            return
        if not any(item is page for item in self._owned_pages):
            # Borrowed/external page: drop references but never close it.
            self._forget_owned(page)
            return
        self._forget_owned(page)
        try:
            page.close()
        except Exception:  # noqa: BLE001 - closing is best-effort
            pass

    @contextmanager
    def page_session(self) -> Iterator[Any]:
        """Yield a leased page and release it on every exit path."""

        lease = self.acquire_page()
        try:
            yield lease.page
        finally:
            self.release_page(lease)

    # -- teardown --------------------------------------------------------- #
    def _close_owned_pages(self) -> None:
        owned = list(self._owned_pages)
        self._owned_pages = []
        self._pool_page = None
        for page in owned:
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass

    def _stop_playwright(self) -> None:
        playwright = self._playwright
        self._playwright = None
        if playwright is not None:
            try:
                playwright.stop()
            except Exception:  # noqa: BLE001
                pass

    def disconnect(self) -> None:
        """Close our owned pages + CDP connection; the browser keeps running."""

        self._close_owned_pages()
        self._browser = None
        # A reconnect must get a fresh chance to create a page.  A previous
        # ``Target crashed`` (or a browser restart) must not latch off page
        # creation for the lifetime of this process.
        self._create_disabled = False
        self._create_error = None
        self._stop_playwright()


# --------------------------------------------------------------------------- #
# URL helpers
# --------------------------------------------------------------------------- #
def _is_apply_selector(selector: str) -> bool:
    """True for the Easy Apply button selector (not generic Next/Submit)."""

    lowered = (selector or "").lower()
    return any(
        marker in lowered
        for marker in ("jobs-apply-button", "easy apply", "candidatura simplificada")
    )


_APPLY_WAIT_SELECTOR = (
    "button[aria-label*='Easy Apply' i], "
    "button[aria-label*='candidatura simplificada' i], "
    "button:has-text('Easy Apply'), "
    "button:has-text('Candidatura simplificada')"
)

_UPLOAD_CV_INPUT_SELECTORS = (
    "input[type='file'][name*='resume' i]",
    "input[type='file']",
)
_UPLOAD_CV_BUTTON_SELECTORS = (
    "button:has-text('Carregar currículo')",
    "button:has-text('Carregar curriculo')",
    "button:has-text('Upload resume')",
    "button[aria-label*='currículo' i]",
    "button[aria-label*='resume' i]",
)
_UPLOAD_CV_BUTTON_SELECTOR = ", ".join(_UPLOAD_CV_BUTTON_SELECTORS)


def _is_linkedin_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme in {"http", "https"} and (
        host == "linkedin.com" or host.endswith(".linkedin.com")
    )


def _canonical_job_url(href: object) -> str:
    raw = str(href or "").strip()
    if not raw:
        return ""
    absolute = urljoin(LINKEDIN_BASE + "/", raw)
    if not _is_linkedin_url(absolute):
        return ""
    parts = urlsplit(absolute)
    if "/jobs/view/" not in parts.path:
        return ""
    # Drop query/fragment (tracking, session ids); the path is the job id.
    return f"https://{parts.netloc}{parts.path}"


def build_search_url(query: Any) -> str:
    """Build a LinkedIn jobs search URL from a ``LinkedInSearchQuery``."""

    params: dict[str, str] = {"keywords": str(getattr(query, "keywords", "") or "")}
    geo = str(getattr(query, "geo", "") or "").strip()
    if geo:
        params["location"] = geo
    if bool(getattr(query, "easy_apply", False)):
        params["f_AL"] = "true"
    if bool(getattr(query, "remote", False)):
        params["f_WT"] = "2"
    posted_days = int(getattr(query, "posted_within_days", 0) or 0)
    if posted_days > 0:
        # LinkedIn expects seconds; 604800 = 7 days, 2592000 = 30 days.
        params["f_TPR"] = f"r{posted_days * 86400}"
    return f"{LINKEDIN_BASE}{LINKEDIN_JOBS_PATH}?{urlencode(params)}"


# --------------------------------------------------------------------------- #
# read runner
# --------------------------------------------------------------------------- #
class PlaywrightLinkedInRunner:
    """Read-only LinkedIn runner backed by one reused CDP context."""

    def __init__(
        self,
        config: Optional[BrowserRunnerConfig] = None,
        *,
        session: Optional[CdpBrowserSession] = None,
        enrich_details: bool = True,
    ) -> None:
        self.config = config or BrowserRunnerConfig.from_env()
        self.session = session or CdpBrowserSession(self.config)
        self.enrich_details = bool(enrich_details)

    # -- lifecycle -------------------------------------------------------- #
    def healthcheck(self) -> bool:
        """True when the existing browser and context are reachable."""

        try:
            return bool(list(getattr(self.session.browser, "contexts", []) or []))
        except Exception:  # noqa: BLE001 - healthchecks never raise
            return False

    def disconnect(self) -> None:
        self.session.disconnect()

    def _close_page(self, page: Any) -> None:
        """Close only a page this runner created."""

        if page is None:
            return
        closer = getattr(self.session, "close_page", None)
        if callable(closer):
            try:
                closer(page)
                return
            except Exception:  # noqa: BLE001 - fall back to a direct close
                pass
        try:
            page.close()
        except Exception:  # noqa: BLE001
            pass

    @contextmanager
    def page_session(self) -> Iterator[Any]:
        """Yield one owned page and close it on every exit path."""

        session_cm = getattr(self.session, "page_session", None)
        if callable(session_cm):
            with session_cm() as page:
                yield page
            return
        page = self.session.new_page()
        try:
            yield page
        finally:
            self._close_page(page)

    # -- LinkedInBrowserRunner -------------------------------------------- #
    def search(self, query: Any) -> list[dict[str, Any]]:
        limit = max(
            0,
            min(
                int(getattr(query, "limit", 0) or 0),
                int(self.config.max_page_size),
            ),
        )
        if limit <= 0:
            return []

        with self.page_session() as page:
            self._goto(page, build_search_url(query))
            self._check_page_blockers(page)
            cards = self._extract_cards(page, limit)

        results: list[dict[str, Any]] = []
        for card in cards:
            if len(results) >= limit:
                break
            job_url = str(card.get("url") or "")
            if not job_url:
                continue
            merged = dict(card)
            if self.enrich_details:
                try:
                    detail = self.detail(job_url)
                except Exception:  # noqa: BLE001 - keep the card data on failure
                    detail = {}
                for key, value in detail.items():
                    if value not in (None, "", False, ()):
                        merged[key] = value
                # The card is the canonical source for identity fields; the
                # detail page may have different labels/order.
                for key in ("title", "company", "location"):
                    if card.get(key):
                        merged[key] = card[key]
                merged["easy_apply"] = bool(
                    card.get("easy_apply") or detail.get("easy_apply")
                )
                merged["url"] = job_url
            results.append(merged)
        return results

    def detail(self, url: str) -> dict[str, Any]:
        target = str(url or "").strip()
        if not _is_linkedin_url(target):
            raise BrowserRunnerError("refusing to open a non-LinkedIn URL")

        with self.page_session() as page:
            self._goto(page, target)
            self._check_page_blockers(page)
            data = self._extract_detail(page)
            data["url"] = str(getattr(page, "url", "") or target)
        return data

    # -- navigation ------------------------------------------------------- #
    def _goto(self, page: Any, url: str) -> None:
        try:
            page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=self.config.navigation_timeout_ms,
            )
        except Exception as exc:  # noqa: BLE001
            raise BrowserRunnerError("could not open LinkedIn page", cause=exc) from exc

    @staticmethod
    def _close_page(page: Any) -> None:
        if page is None:
            return
        try:
            page.close()
        except Exception:  # noqa: BLE001
            pass

    def _check_page_blockers(self, page: Any) -> None:
        """Raise only for URL/selector-level auth/challenge walls.

        Full body text is *not* scanned here: a job description could mention
        "captcha" legitimately.  The Easy Apply adapter does scan modal text
        because that text is the flow's own UI.
        """

        reason = detect_needs_human(
            getattr(page, "url", "") or "",
            "",
            has_captcha=_selector_present(page, CAPTCHA_SELECTOR),
            has_checkpoint=_selector_present(page, CHECKPOINT_SELECTOR),
            has_login=_selector_present(page, LOGIN_SELECTOR),
        )
        if reason:
            raise BrowserNeedsHumanError(reason)

    # -- extraction ------------------------------------------------------- #
    def _extract_cards(self, page: Any, limit: int) -> list[dict[str, Any]]:
        try:
            cards = page.locator(SEARCH_CARD_SELECTOR)
        except Exception:  # noqa: BLE001
            return []
        count = min(_safe_count(cards), int(self.config.max_page_size), limit)
        results: list[dict[str, Any]] = []
        for index in range(count):
            try:
                card = cards.nth(index)
            except Exception:  # noqa: BLE001
                continue
            href = _first_attr(card, (SEARCH_CARD_LINK_SELECTOR,), "href")
            job_url = _canonical_job_url(href)
            if not job_url:
                # LinkedIn's current search UI renders cards as
                # div[role=button][componentkey="job-card-component-ref-<id>"]
                # without an anchor.  Derive the canonical URL from the id.
                try:
                    componentkey = str(card.get_attribute("componentkey") or "")
                except Exception:  # noqa: BLE001
                    componentkey = ""
                match = re.search(r"(\d{5,})$", componentkey)
                if match:
                    job_url = f"{LINKEDIN_BASE}/jobs/view/{match.group(1)}/"
            if not job_url:
                continue
            try:
                lines = _clean_card_lines(
                    (card.inner_text() or "").splitlines()
                )
            except Exception:  # noqa: BLE001
                lines = []
            location = _first_text(
                card,
                (SEARCH_LOCATION_SELECTOR,),
                timeout=self.config.selector_timeout_ms,
            ) or (lines[2] if len(lines) > 2 else "")
            title = _first_text(
                card,
                (SEARCH_TITLE_SELECTOR,),
                timeout=self.config.selector_timeout_ms,
            ) or (lines[0] if lines else "")
            company = _first_text(
                card,
                (SEARCH_COMPANY_SELECTOR,),
                timeout=self.config.selector_timeout_ms,
            ) or (lines[1] if len(lines) > 1 else "")
            results.append(
                {
                    "url": job_url,
                    "title": title,
                    "company": company,
                    "location": location,
                    "remote": _remote_from(location),
                    "salary_text": _first_text(
                        card,
                        (SEARCH_SALARY_SELECTOR,),
                        timeout=self.config.selector_timeout_ms,
                    )
                    or (
                        lines[3]
                        if len(lines) > 3 and _looks_like_salary(lines[3])
                        else ""
                    ),
                    "easy_apply": _safe_count(
                        card.locator(SEARCH_EASY_APPLY_SELECTOR)
                    )
                    > 0
                    or "candidatura simplificada" in " ".join(lines).lower(),
                }
            )
        return results

    def _extract_detail(self, page: Any) -> dict[str, Any]:
        location = _first_text(
            page,
            (DETAIL_LOCATION_SELECTOR,),
            timeout=self.config.selector_timeout_ms,
        )
        description = _first_text(
            page,
            (DETAIL_DESCRIPTION_SELECTOR,),
            timeout=self.config.selector_timeout_ms,
        )
        title = _first_text(
            page,
            (DETAIL_TITLE_SELECTOR,),
            timeout=self.config.selector_timeout_ms,
        )
        company = _first_text(
            page,
            (DETAIL_COMPANY_SELECTOR,),
            timeout=self.config.selector_timeout_ms,
        )
        body = ""
        try:
            body = str(page.inner_text("body") or "")
        except Exception:  # noqa: BLE001 - DOM fallback is best-effort
            body = ""
        if not description and body:
            lowered = body.lower()
            marker = lowered.find("sobre a vaga")
            if marker < 0:
                marker = lowered.find("descrição da vaga")
            description = body[marker:] if marker >= 0 else body
        if not title:
            try:
                title = str(page.title() or "").split(" | ", 1)[0].strip()
            except Exception:  # noqa: BLE001
                title = ""
        salary_text = _first_text(
            page,
            (DETAIL_SALARY_SELECTOR,),
            timeout=self.config.selector_timeout_ms,
        )
        if not _looks_like_salary(salary_text):
            salary_text = ""
        return {
            "url": str(getattr(page, "url", "") or ""),
            "title": title,
            "company": company,
            "location": location,
            "remote": _remote_from(location),
            "salary_text": salary_text,
            "easy_apply": _safe_count(
                page.locator(DETAIL_EASY_APPLY_SELECTOR)
            )
            > 0
            or "candidatura simplificada" in body.lower(),
            "description": description[:MAX_DESCRIPTION_CHARS],
        }


def _remote_from(location: str) -> Optional[bool]:
    lowered = str(location or "").lower()
    if not lowered:
        return None
    if any(
        marker in lowered
        for marker in ("remote", "remoto", "remota", "anywhere", "worldwide")
    ):
        return True
    return False


# --------------------------------------------------------------------------- #
# Easy Apply primitives
# --------------------------------------------------------------------------- #
class PlaywrightApplyBrowser:
    """Conservative Playwright implementation of ``linkedin_apply.ApplyBrowser``.

    Pass an existing ``page`` (recommended; the caller owns it) or a
    ``session`` to lazily lease one page.  With a real :class:`CdpBrowserSession`
    the page is taken from the page lease/pool, so a broken renderer can fall
    back to an existing tab instead of crashing on ``new_page``.  Only pages
    this adapter created are ever closed; borrowed/external pages are not.
    """

    def __init__(
        self,
        page: Any = None,
        *,
        config: Optional[BrowserRunnerConfig] = None,
        session: Optional[CdpBrowserSession] = None,
    ) -> None:
        self.config = config or BrowserRunnerConfig.from_env()
        self._session = session
        self._current_page = page
        self._owns_page = False
        self._lease: Optional[PageLease] = None
        self._pending_url = ""
        self.last_blocker: Optional[str] = None

    # -- page lifecycle --------------------------------------------------- #
    def _page(self) -> Any:
        if self._current_page is None:
            if self._session is None:
                self._session = CdpBrowserSession(self.config)
            acquire_for_url = getattr(self._session, "acquire_for_url", None)
            acquire = getattr(self._session, "acquire_page", None)
            lease = None
            if self._pending_url and callable(acquire_for_url):
                try:
                    lease = acquire_for_url(self._pending_url)
                except Exception:  # noqa: BLE001 - fall back to the pool
                    lease = None
            if lease is None and callable(acquire):
                try:
                    lease = acquire(prefer_new=True)
                except TypeError:  # injected fake/older session
                    lease = acquire()
            if lease is not None:
                self._current_page = lease.page
                self._lease = lease
                self._owns_page = bool(getattr(lease, "owned", False))
            else:
                # Injected fake session without lease support: its page is
                # treated as owned, matching the pre-lease contract.
                self._current_page = self._session.new_page()
                self._lease = None
                self._owns_page = True
        return self._current_page

    def attach_current(self) -> bool:
        """Attach to the operator's active http(s) tab without creating one."""

        if self._current_page is not None:
            return True
        if self._session is None:
            self._session = CdpBrowserSession(self.config)
        getter = getattr(self._session, "current_page", None)
        if not callable(getter):
            return False
        try:
            page = getter()
        except Exception:  # noqa: BLE001 - best effort
            page = None
        if page is None:
            return False
        self._current_page = page
        self._owns_page = False
        self._lease = None
        return True

    def close_page(self, page: Any) -> None:
        """Close a page this adapter owns; never close a caller's page."""

        if page is None:
            return
        closer = getattr(self._session, "close_page", None) if self._session else None
        if callable(closer):
            # The session only closes pages it created; borrowed tabs survive.
            closer(page)
            return
        try:
            page.close()
        except Exception:  # noqa: BLE001 - closing is best-effort
            pass

    @contextmanager
    def page_session(self) -> Iterator[Any]:
        """Yield the current page and close it only when this adapter owns it.

        An externally injected page is left untouched.  The ``finally`` block
        guarantees an owned page is closed on success, exception or timeout.
        """

        page = self._page()
        try:
            yield page
        finally:
            if self._owns_page and self._current_page is page:
                self.close()

    def close(self) -> None:
        """Close only the page this adapter created; never a borrowed tab."""

        if self._current_page is None:
            return
        if self._owns_page:
            self.close_page(self._current_page)
            self._current_page = None
            self._owns_page = False
            self._lease = None
        elif self._lease is not None:
            # Borrowed lease: forget it without closing anything.
            self._current_page = None
            self._owns_page = False
            self._lease = None
        # A caller-injected page remains the caller's responsibility.

    def reset(self) -> None:
        """Close/forget our page and reconnect on the next prepare.

        This also clears the session's "renderer creation crashed" latch so a
        later attempt (or a browser restart) can create a fresh page again.
        Borrowed/external pages and Telegram are never closed.
        """

        self.close()
        session = getattr(self, "_session", None)
        disconnect = getattr(session, "disconnect", None)
        if callable(disconnect):
            try:
                disconnect()
            except Exception:  # noqa: BLE001 - cleanup is best-effort
                pass

    def __enter__(self) -> "PlaywrightApplyBrowser":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def _owned_page(self) -> bool:
        return bool(self._owns_page and self._current_page is not None)

    # -- challenge detection --------------------------------------------- #
    def detect_blocker(self, *, include_text: bool = True) -> Optional[str]:
        """Return ``captcha``/``login``/``checkpoint`` or ``None``.

        Never attempts to solve a challenge; callers should stop and ask a
        human when this returns a reason.
        """

        page = self._current_page
        if page is None:
            return None
        text = ""
        if include_text:
            try:
                text = self.get_modal_text()
            except Exception:  # noqa: BLE001
                text = ""
        reason = detect_needs_human(
            getattr(page, "url", "") or "",
            text,
            has_captcha=_selector_present(page, CAPTCHA_SELECTOR),
            has_checkpoint=_selector_present(page, CHECKPOINT_SELECTOR),
            has_login=_selector_present(page, LOGIN_SELECTOR),
        )
        self.last_blocker = reason
        return reason

    def _raise_for_hard_blocker(self) -> None:
        # Scan text for CAPTCHA/checkpoint UI, but only trust the URL/selectors
        # for login: a logged-in LinkedIn page may legitimately contain the
        # words "sign in" in a footer, whereas an auth wall is a URL redirect.
        page = self._page()
        try:
            text = self.get_modal_text()
        except Exception:  # noqa: BLE001
            text = ""
        reason = detect_needs_human(
            getattr(page, "url", "") or "",
            text,
            has_captcha=_selector_present(page, CAPTCHA_SELECTOR),
            has_checkpoint=_selector_present(page, CHECKPOINT_SELECTOR),
            has_login=_selector_present(page, LOGIN_SELECTOR),
        )
        # detect_needs_human checks text login markers too; suppress a text-only
        # login hit unless the URL/selector proves an auth wall.
        if reason == REASON_LOGIN and not (
            _selector_present(page, LOGIN_SELECTOR)
            or _contains_any(
                str(getattr(page, "url", "") or "").lower(),
                ("/login", "/uas/login", "/signin", "/auth/", "authwall"),
            )
        ):
            reason = None
        self.last_blocker = reason
        if reason:
            raise BrowserNeedsHumanError(reason)

    # -- ApplyBrowser primitives ----------------------------------------- #
    def goto(self, url: str) -> bool:
        target = str(url or "").strip()
        if not _is_linkedin_url(target):
            raise BrowserRunnerError("refusing to open a non-LinkedIn URL")
        return self._navigate(target, "could not open LinkedIn page")

    def goto_external(self, url: str) -> bool:
        """Open an external ATS/Gupy form on the same leased page.

        Only the external-form adapter uses this method; the LinkedIn Easy
        Apply engine keeps the strict :meth:`goto` guard.  ``javascript:``,
        ``file:`` and data URLs are refused, and no cookies/context are
        changed.
        """

        target = str(url or "").strip()
        try:
            parts = urlsplit(target)
        except ValueError as exc:
            raise BrowserRunnerError("invalid external URL", cause=exc) from exc
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise BrowserRunnerError("refusing to open a non-http external URL")
        # A previous prepare may have left this adapter on a verification
        # card.  Drop that page (owned only) and prefer a clean tab on the
        # same ATS host instead of creating a fresh renderer that may be
        # challenged again.
        if self._current_page is not None and _page_has_captcha_overlay(
            self._current_page
        ):
            self._release_owned_page()
            self._current_page = None
        self._pending_url = target
        page = self._page()
        self._pending_url = ""
        if _same_job_page(_page_url(page), target):
            return True
        return self._navigate(target, "could not open external page")

    def _navigate(self, target: str, error: str) -> bool:
        # Reuse the adapter's single leased page across prepares (no new tab
        # per prepare).  A caller-injected page is never replaced or closed.
        page = self._page()
        try:
            page.goto(
                target,
                wait_until="domcontentloaded",
                timeout=self.config.navigation_timeout_ms,
            )
        except Exception as exc:  # noqa: BLE001
            # Close the page we just opened/tried to open on any failure.
            self._release_owned_page()
            raise BrowserRunnerError(error, cause=exc) from exc
        return True

    def _release_owned_page(self) -> None:
        """Close an owned page / forget a borrowed lease (never a third party)."""

        if self._current_page is None:
            return
        if self._owns_page:
            self.close()
        elif self._lease is not None:
            self._current_page = None
            self._owns_page = False
            self._lease = None

    def click(self, selector: str) -> bool:
        page = self._page()
        self._raise_for_hard_blocker()
        # LinkedIn renders the job detail/apply button asynchronously after
        # ``domcontentloaded``.  Waiting here prevents a fresh page from being
        # misclassified as "no Easy Apply" just because the SPA had not
        # hydrated the button yet.  This is a no-op for non-apply selectors.
        if _is_apply_selector(selector):
            waiter = getattr(page, "wait_for_selector", None)
            if callable(waiter):
                try:
                    waiter(
                        _APPLY_WAIT_SELECTOR,
                        timeout=self.config.selector_timeout_ms,
                        state="visible",
                    )
                except Exception:  # noqa: BLE001 - caller classifies absence
                    pass
        locator = _first_locator(page, (selector,))
        if locator is None:
            return False
        # ``button.jobs-apply-button`` is also used by external-ATS jobs
        # ("Candidatar-se").  Clicking it would leave LinkedIn; only Easy Apply
        # belongs to this state machine.
        if "jobs-apply-button" in selector or "easy apply" in selector.lower():
            label = " ".join(
                (
                    _locator_text(locator, timeout=self.config.selector_timeout_ms),
                    _attr(locator, "aria-label"),
                )
            ).lower()
            if "easy apply" not in label and "candidatura simplificada" not in label:
                return False
        try:
            locator.click(timeout=self.config.action_timeout_ms)
        except Exception:  # noqa: BLE001 - try a DOM click before failing
            # Inhire wraps the form in an invisible portal iframe that
            # intercepts pointer events.  A DOM click still reaches the real
            # button handler; disabled controls are explicitly refused.
            clicked = _safe_eval(
                locator,
                "el => { if (el.disabled || el.getAttribute('aria-disabled')"
                " === 'true') return false; el.click(); return true; }",
                False,
            )
            if not clicked:
                return False
        if "easy apply" in selector.lower() or "candidatura simplificada" in selector.lower():
            # The apply modal is rendered asynchronously; wait for its first
            # form control so the state machine doesn't read an empty dialog.
            try:
                page.wait_for_selector(
                    "dialog[open] input, dialog[open] select, dialog[open] textarea, "
                    ".jobs-easy-apply-modal input",
                    timeout=min(self.config.selector_timeout_ms, 8_000),
                )
            except Exception:  # noqa: BLE001 - caller will classify empty modal
                pass
        return True

    def fill(self, selector: str, value: str) -> bool:
        page = self._page()
        locator = _first_locator(page, (selector,))
        if locator is None:
            return False
        try:
            locator.fill(str(value), timeout=self.config.action_timeout_ms)
        except Exception:  # noqa: BLE001
            return False
        return True

    def select_dropdown(self, selector: str, value: str) -> bool:
        """Pick an option from a custom combobox (Inhire/react-dropdown-select).

        The visible control is a ``div``; the real ``input`` is often invisible
        or disabled until the country is committed.  Clicking the wrapper is
        required before a normal ``fill`` can work.
        """

        page = self._page()
        wrapper = _first_locator(page, (selector,))
        if wrapper is None:
            return False
        wanted = _norm(value)
        if not wanted:
            return False
        try:
            if wanted in _norm(_locator_text(wrapper)):
                return True
        except Exception:  # noqa: BLE001 - selection text is best effort
            pass
        trigger = _first_locator(
            wrapper,
            (
                "[aria-label='Dropdown select']",
                "[role='combobox']",
                ".react-dropdown-select",
                "div[tabindex='0']",
            ),
        )
        if trigger is None:
            return False
        try:
            trigger.click(timeout=self.config.action_timeout_ms)
        except Exception:  # noqa: BLE001 - DOM click fallback
            _safe_eval(trigger, "el => { el.click(); return true; }", False)

        try:
            page.wait_for_selector(
                "[role='option']",
                timeout=min(self.config.selector_timeout_ms, 5_000),
                state="visible",
            )
        except Exception:  # noqa: BLE001 - options may already be mounted
            pass

        search = _first_locator(
            page,
            (
                ".react-dropdown-select-dropdown input[type='text']",
                "[role='list'] input",
                "input[placeholder='Pesquisar']",
                "input[placeholder='Search the country']",
            ),
        )
        if search is not None:
            try:
                search.fill(str(value), timeout=self.config.action_timeout_ms)
            except Exception:  # noqa: BLE001 - list may filter on click only
                pass
            try:
                page.wait_for_selector(
                    "[role='option']",
                    timeout=min(self.config.selector_timeout_ms, 5_000),
                    state="visible",
                )
            except Exception:  # noqa: BLE001 - selected state may need a tick
                pass

        options = None
        try:
            options = page.locator("[role='option']")
        except Exception:  # noqa: BLE001
            return False
        count = _safe_count(options)
        fallback = None
        for index in range(count):
            try:
                option = options.nth(index)
                if not option.is_visible():
                    continue
                label = " ".join(
                    (
                        _locator_text(option),
                        _attr(option, "aria-label"),
                        _attr(option, "data-option-value"),
                    )
                )
            except Exception:  # noqa: BLE001
                continue
            normalized = _norm(label)
            if normalized and (
                normalized == wanted or wanted in normalized
            ):
                try:
                    option.click(timeout=self.config.action_timeout_ms)
                except Exception:  # noqa: BLE001
                    _safe_eval(option, "el => { el.click(); return true; }", False)
                waiter = getattr(page, "wait_for_timeout", None)
                if callable(waiter):
                    try:
                        waiter(350)
                    except Exception:  # noqa: BLE001 - no-op on fake pages
                        pass
                return True
            if fallback is None:
                fallback = option
        # A filtered single result is unambiguous; click it rather than
        # returning a misleading "field not filled".
        if search is not None and count == 1 and fallback is not None:
            try:
                fallback.click(timeout=self.config.action_timeout_ms)
            except Exception:  # noqa: BLE001
                _safe_eval(fallback, "el => { el.click(); return true; }", False)
            waiter = getattr(page, "wait_for_timeout", None)
            if callable(waiter):
                try:
                    waiter(350)
                except Exception:  # noqa: BLE001
                    pass
            return True
        return False

    def select_radio(self, selector: str, value: str) -> bool:
        page = self._page()
        try:
            group = page.locator(selector)
        except Exception:  # noqa: BLE001
            return False
        wanted = _norm(value)
        for index in range(_safe_count(group)):
            try:
                element = group.nth(index)
            except Exception:  # noqa: BLE001
                continue
            tag = str(_safe_eval(element, "el => el.tagName", "") or "").lower()
            if tag == "select":
                return _select_option(element, value)
            candidates = [
                _attr(element, "value"),
                _attr(element, "aria-label"),
            ]
            label = _safe_eval(
                element,
                "el => el.labels && el.labels.length ? el.labels[0].innerText : ''",
                "",
            )
            if label:
                candidates.append(str(label))
            visible = _safe_eval(element, _RADIO_OPTION_TEXT_JS, "")
            if visible:
                candidates.append(str(visible))
            if any(_norm(candidate) == wanted for candidate in candidates if candidate):
                try:
                    element.click(timeout=self.config.action_timeout_ms)
                except Exception:  # noqa: BLE001
                    # The real LinkedIn radio input can be visually hidden
                    # behind a styled label; a DOM click still toggles it.
                    clicked = _safe_eval(
                        element,
                        "el => { el.click(); return !!el.checked; }",
                        False,
                    )
                    if clicked:
                        return True
                    return False
                return True
        # Last resort for a <select> that was not tagged as one.
        return _select_option(group, value)

    def get_modal_text(self) -> str:
        page = self._page()
        modal = _first_locator(page, (MODAL_SELECTOR,))
        if modal is not None:
            text = _locator_text(modal, timeout=self.config.selector_timeout_ms)
            if text:
                return text[:MAX_MODAL_TEXT_CHARS]
        text = _first_text(page, ("body",), timeout=self.config.selector_timeout_ms)
        return text[:MAX_MODAL_TEXT_CHARS]

    def has_selector(self, selector: str) -> bool:
        """Return whether ``selector`` exists on the current page."""

        return _selector_present(self._page(), selector)

    def selector_enabled(self, selector: str) -> bool:
        """Return whether a selector exists, is visible and is enabled."""

        page = self._page()
        try:
            locator = page.locator(selector)
        except Exception:  # noqa: BLE001
            return False
        if _safe_count(locator) <= 0:
            return False
        try:
            first = locator.first
            return bool(first.is_visible() and first.is_enabled())
        except Exception:  # noqa: BLE001
            return False

    def has_visible_selector(self, selector: str) -> bool:
        """Return whether ``selector`` exists and is visible on the page."""

        page = self._page()
        try:
            locator = page.locator(selector)
        except Exception:  # noqa: BLE001
            return False
        if _safe_count(locator) <= 0:
            return False
        try:
            return bool(locator.first.is_visible())
        except Exception:  # noqa: BLE001
            return False

    def get_page_text(self) -> str:
        """Read the full page body (external ATS forms have no modal)."""

        page = self._page()
        text = _first_text(
            page, ("body",), timeout=self.config.selector_timeout_ms
        )
        return text[:MAX_MODAL_TEXT_CHARS]

    def get_inputs(self) -> Sequence[dict[str, Any]]:
        page = self._page()
        modal = _first_locator(page, (MODAL_SELECTOR,))
        scope = modal if modal is not None else page
        return self._collect_inputs(scope)

    def get_page_inputs(self) -> Sequence[dict[str, Any]]:
        """Read form controls from the whole page, not the first dialog."""

        return self._collect_inputs(self._page())

    def _collect_inputs(self, scope: Any) -> Sequence[dict[str, Any]]:
        try:
            fields = scope.locator(INPUT_SELECTOR)
        except Exception:  # noqa: BLE001
            return []
        count = _safe_count(fields)
        results: list[dict[str, Any]] = []
        seen_radio_groups: set[str] = set()
        tag_counters: dict[str, int] = {}

        for index in range(count):
            try:
                element = fields.nth(index)
            except Exception:  # noqa: BLE001
                continue
            tag = str(_safe_eval(element, "el => el.tagName", "") or "").lower()
            if tag not in {"input", "select", "textarea"}:
                continue
            visible = bool(
                _safe_eval(
                    element,
                    "el => { const s = getComputedStyle(el); if "
                    "(s.display === 'none' || s.visibility === 'hidden' || "
                    "s.opacity === '0') return false; const r = "
                    "el.getBoundingClientRect(); return !!(r.width || r.height); }",
                    True,
                )
            )
            tag_counters[tag] = tag_counters.get(tag, 0) + 1
            input_type = _attr(element, "type").lower()
            name = _attr(element, "name")
            element_id = _attr(element, "id")

            if tag == "select":
                field_type = "select"
            elif tag == "textarea":
                field_type = "textarea"
            else:
                field_type = input_type or "text"

            if field_type == "hidden":
                continue

            if field_type == "radio" and name:
                if name in seen_radio_groups:
                    continue
                seen_radio_groups.add(name)
                selector = f"input[type='radio'][name=\"{_css_attr(name)}\"]"
                try:
                    group = scope.locator(selector)
                except Exception:  # noqa: BLE001
                    group = None
                options = _radio_options(group)
                selected = next(
                    (option["value"] for option in options if option["selected"]),
                    "",
                )
                results.append(
                    {
                        "name": name,
                        "label": _field_label(element),
                        "type": "radio",
                        "required": bool(
                            _is_required(element)
                            or _safe_eval(
                                element, _RADIO_GROUP_REQUIRED_JS, False
                            )
                        ),
                        "value": selected,
                        "options": options,
                        "selector": selector,
                        "visible": visible,
                    }
                )
                continue

            label = _field_label(element)
            options = _select_options(element) if tag == "select" else []
            results.append(
                {
                    "name": name or element_id,
                    "label": label,
                    "type": field_type,
                    "required": _is_required(element),
                    "value": str(_safe_eval(element, "el => el.value || ''", "") or ""),
                    "options": options,
                    "selector": _element_selector(
                        tag, name, element_id, tag_counters[tag]
                    ),
                    "visible": visible,
                }
            )
        return results

    def upload_file(self, selector: str, path: str) -> bool:
        page = self._page()
        locator = _first_locator(page, (selector,))
        if locator is None:
            return False
        try:
            locator.set_input_files(str(path), timeout=self.config.action_timeout_ms)
        except Exception:  # noqa: BLE001
            return False
        return True

    def upload_resume(self, path: str) -> bool:
        """Upload the CV, handling LinkedIn's hidden file-chooser button.

        Direct file inputs are preferred.  If the step only exposes a
        "Carregar currículo" button, click it through Playwright's
        ``expect_file_chooser`` and set the selected file.  Never submits.
        """

        page = self._page()
        # The resume step mounts the upload control slightly after the modal
        # text/radios.  Wait for it before deciding the CV is unavailable.
        waiter = getattr(page, "wait_for_selector", None)
        if callable(waiter):
            try:
                waiter(
                    _UPLOAD_CV_BUTTON_SELECTOR,
                    timeout=self.config.selector_timeout_ms,
                    state="visible",
                )
            except Exception:  # noqa: BLE001 - a direct input may still exist
                pass
        locator = _first_locator(page, _UPLOAD_CV_INPUT_SELECTORS)
        if locator is not None:
            try:
                locator.set_input_files(
                    str(path), timeout=self.config.action_timeout_ms
                )
                return True
            except Exception:  # noqa: BLE001 - try the chooser path
                pass

        button = _first_locator(page, _UPLOAD_CV_BUTTON_SELECTORS)
        if button is None:
            return False
        try:
            with page.expect_file_chooser(
                timeout=self.config.action_timeout_ms
            ) as chooser_info:
                button.click(timeout=self.config.action_timeout_ms)
            chooser_info.value.set_files(str(path))
            return True
        except Exception:  # noqa: BLE001 - fall back to a revealed input
            locator = _first_locator(page, _UPLOAD_CV_INPUT_SELECTORS)
            if locator is None:
                return False
            try:
                locator.set_input_files(
                    str(path), timeout=self.config.action_timeout_ms
                )
                return True
            except Exception:  # noqa: BLE001
                return False

    def current_url(self) -> str:
        page = self._current_page
        if page is None:
            return ""
        return str(getattr(page, "url", "") or "")

    def page_title(self) -> str:
        page = self._current_page
        if page is None:
            return ""
        try:
            return str(page.title() or "")
        except Exception:  # noqa: BLE001
            return ""

    def element_text(self, selector: str) -> str:
        page = self._page()
        locator = _first_locator(page, (selector,))
        if locator is None:
            return ""
        return _locator_text(locator, timeout=self.config.selector_timeout_ms)


# --------------------------------------------------------------------------- #
# form helpers
# --------------------------------------------------------------------------- #
def _attr(element: Any, name: str) -> str:
    try:
        return str(element.get_attribute(name) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _field_label(element: Any) -> str:
    label = _attr(element, "aria-label")
    if label:
        return label
    label = _safe_eval(
        element,
        "el => el.labels && el.labels.length ? el.labels[0].innerText : ''",
        "",
    )
    if label:
        return " ".join(str(label).split())
    return _attr(element, "placeholder")


def _is_required(element: Any) -> bool:
    if bool(_safe_eval(element, "el => !!el.required", False)):
        return True
    return _attr(element, "required") != "" or _attr(element, "aria-required") == "true"


def _element_selector(tag: str, name: str, element_id: str, index: int) -> str:
    if element_id:
        escaped_id = element_id.replace(":", "\\:")
        return f"#{escaped_id}"
    if name:
        return f"{tag}[name=\"{_css_attr(name)}\"]"
    # Playwright supports :nth-match; this is a best-effort fallback for
    # anonymous inputs (LinkedIn normally gives every field a name/id).
    return f":nth-match({tag}, {index})"


def _select_options(select: Any) -> list[dict[str, Any]]:
    try:
        options = select.locator("option")
    except Exception:  # noqa: BLE001
        return []
    results: list[dict[str, Any]] = []
    for index in range(_safe_count(options)):
        try:
            option = options.nth(index)
        except Exception:  # noqa: BLE001
            continue
        value = _attr(option, "value")
        label = _locator_text(option)
        results.append(
            {
                "value": value or label,
                "label": label or value,
                "selected": bool(_safe_eval(option, "el => !!el.selected", False)),
            }
        )
    return results


def _radio_options(group: Any) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for index in range(_safe_count(group)):
        try:
            option = group.nth(index)
        except Exception:  # noqa: BLE001
            continue
        value = _attr(option, "value")
        visible = str(
            _safe_eval(option, _RADIO_OPTION_TEXT_JS, "") or ""
        ).strip()
        label = visible or _field_label(option) or value
        results.append(
            {
                "value": value or label,
                "label": label,
                "selected": bool(_safe_eval(option, "el => !!el.checked", False)),
            }
        )
    return results


def _select_option(element: Any, value: str) -> bool:
    for kwargs in ({"label": value}, {"value": value}):
        try:
            element.select_option(**kwargs)
        except Exception:  # noqa: BLE001
            continue
        return True
    return False


# --------------------------------------------------------------------------- #
# factories used by the personal-ops composition root
# --------------------------------------------------------------------------- #
def build_runner(env: Optional[Mapping[str, str]] = None) -> PlaywrightLinkedInRunner:
    """Build the LinkedIn read-only runner from env (lazy Playwright)."""

    return PlaywrightLinkedInRunner(BrowserRunnerConfig.from_env(env))


def build_apply_browser(
    env: Optional[Mapping[str, str]] = None,
) -> PlaywrightApplyBrowser:
    """Build the Easy Apply page adapter from env (lazy Playwright)."""

    return PlaywrightApplyBrowser(config=BrowserRunnerConfig.from_env(env))
