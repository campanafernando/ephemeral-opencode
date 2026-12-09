"""Recent LinkedIn posts/publications via DuckDuckGo's HTML endpoint.

This is a deliberately small, dependency-free evidence provider.  It is **not**
a job board: it looks for recent public LinkedIn posts/pulse articles matching
the operator's query so the bot can show *evidence* when a LinkedIn job search
is thin.

Important honesty rules
-----------------------
* DuckDuckGo may rate-limit or block automated queries.  An empty result means
  **"no evidence found"**, never "no jobs exist".
* No credentials, cookies, tracking parameters or operator PII are sent.  The
  query is the only operator-provided value in the request.
* Result URLs are unwrapped and stripped of query strings/fragments, so
  ``utm_*``/``trk``/redirect tokens never reach the bot or logs.
* ``posted_at`` is only set when the title/snippet contains an explicit
  calendar date.  Relative ages such as ``"2d"`` are left as ``None`` rather
  than guessed.

Public API
----------
``search_recent_publications(query, *, preferred_days=7, fallback_days=30,
limit=5, fetcher=None)`` returns a JSON-safe envelope::

    {
        "query": "python backend",
        "results": [
            {
                "title": "...",
                "url": "https://www.linkedin.com/posts/...",
                "company": "...",          # explicit author prefix, else ""
                "channel": "web_post",
                "snippet": "...",
                "posted_at": "2026-11-28" | None,
                "window_days": 7,
            },
            ...
        ],
        "reason": None | "no_results" | "timeout" | "http_error" | ...,
        "window_days": 7 | 30 | None,
        "source": "duckduckgo_html",
    }

The 7-day window is tried first (DuckDuckGo ``df=w``).  If the response parses
but has no usable results, the 30-day window (``df=m``) is tried and the
returned items carry ``window_days=30``.  A hard fetch failure (timeout, HTTP
error, block) stops immediately with an empty result list and a reason code,
to avoid hammering the endpoint.

Test injection
--------------
``fetcher`` must be a callable ``fetcher(url, *, timeout) -> str | bytes``.
The default uses :mod:`urllib` and is bounded by :data:`MAX_BODY_BYTES`.  The
module performs no network I/O at import time.
"""

from __future__ import annotations

import html
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from html.parser import HTMLParser
from typing import Any, Callable, Optional

__all__ = [
    "DUCKDUCKGO_HTML_URL",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_BODY_BYTES",
    "FetchError",
    "search_recent_publications",
]

#: DuckDuckGo's no-JavaScript HTML endpoint.
DUCKDUCKGO_HTML_URL = "https://html.duckduckgo.com/html/"
#: Public posts and longer pulse publications; no jobs URLs are requested.
SITE_FILTER = "(site:linkedin.com/posts OR site:linkedin.com/pulse)"

DEFAULT_TIMEOUT_SECONDS = 8.0
#: Hard cap for a response body.  Anything beyond this is ignored.
MAX_BODY_BYTES = 512 * 1024
MAX_TITLE_CHARS = 300
MAX_SNIPPET_CHARS = 500
DEFAULT_LIMIT = 5
MAX_LIMIT = 25

#: A generic, PII-free User-Agent.  No token, e-mail or machine name.
_USER_AGENT = "Mozilla/5.0 (compatible; personal-ops-web-search/1.0)"

FetchCallable = Callable[..., object]

_REASON_EMPTY_QUERY = "empty_query"
_REASON_NO_RESULTS = "no_results"
_REASON_TIMEOUT = "timeout"
_REASON_HTTP_ERROR = "http_error"
_REASON_NETWORK = "network"
_REASON_BLOCKED = "blocked"
_REASON_EMPTY_RESPONSE = "empty_response"
_REASON_PARSE_ERROR = "parse_error"
_REASON_INVALID_RESPONSE = "invalid_response"
_REASON_FETCH_FAILED = "fetch_failed"
_REASON_INVALID_WINDOW = "invalid_window"

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ISO_DATE_RE = re.compile(r"\b(19|20)\d{2}-\d{2}-\d{2}\b")
_DMY_DATE_RE = re.compile(
    rf"\b(\d{{1,2}})\s+({_MONTH_RE})\.?\s+((?:19|20)\d{{2}})\b", re.IGNORECASE
)
_MDY_DATE_RE = re.compile(
    rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}}),?\s+((?:19|20)\d{{2}})\b", re.IGNORECASE
)

#: Structural markers seen on DuckDuckGo's anti-bot/challenge pages.  Avoid a
#: bare "captcha" match so a normal post *about* captchas is not misclassified.
_BLOCK_MARKERS = (
    "anomaly-modal",
    "challenge-form",
    "unusual traffic",
    "bots use duckduckgo",
)


class FetchError(RuntimeError):
    """A secret-free fetch failure carrying a stable reason code.

    The message is intentionally generic; callers must not expect the request
    URL (which may contain a query) in it.
    """

    def __init__(self, reason: str, message: str = "web search fetch failed") -> None:
        super().__init__(message)
        self.reason = str(reason or "fetch_failed")


# --------------------------------------------------------------------------- #
# public entry point
# --------------------------------------------------------------------------- #
def search_recent_publications(
    query: str,
    *,
    preferred_days: int = 7,
    fallback_days: int = 30,
    limit: int = DEFAULT_LIMIT,
    fetcher: Optional[FetchCallable] = None,
) -> dict[str, Any]:
    """Search recent public LinkedIn posts/pulse articles for ``query``.

    See the module docstring for the return envelope, honesty rules and the
    injectable ``fetcher(url, *, timeout)`` contract.  This function never
    raises for network/parse failures; inspect ``reason`` instead.
    """

    text = _sanitize_text(query, 500)
    if not text:
        return _outcome("", [], reason=_REASON_EMPTY_QUERY, window_days=None)

    try:
        wanted = int(limit)
    except (TypeError, ValueError):
        wanted = DEFAULT_LIMIT
    wanted = max(1, min(wanted, MAX_LIMIT))

    windows = _windows(preferred_days, fallback_days)
    if not windows:
        return _outcome(text, [], reason=_REASON_INVALID_WINDOW, window_days=None)

    fetch = fetcher if fetcher is not None else _default_fetch
    last_reason = _REASON_NO_RESULTS

    for window_days in windows:
        url = _build_search_url(text, window_days)
        try:
            body = fetch(url, timeout=DEFAULT_TIMEOUT_SECONDS)
        except FetchError as exc:
            # A hard failure is unlikely to improve on the next window; stop
            # instead of sending a second request immediately.
            return _outcome(text, [], reason=exc.reason, window_days=window_days)
        except (TimeoutError, socket.timeout):
            return _outcome(text, [], reason=_REASON_TIMEOUT, window_days=window_days)
        except Exception:  # noqa: BLE001 - never leak URLs/tokens in errors
            return _outcome(text, [], reason=_REASON_FETCH_FAILED, window_days=window_days)

        page = _coerce_body(body)
        if page is None:
            return _outcome(
                text, [], reason=_REASON_INVALID_RESPONSE, window_days=window_days
            )
        # Bound even an injected fetcher that ignores the default read cap.
        if len(page) > MAX_BODY_BYTES:
            page = page[:MAX_BODY_BYTES]
        if not page.strip():
            last_reason = _REASON_EMPTY_RESPONSE
            continue
        if _looks_blocked(page):
            return _outcome(text, [], reason=_REASON_BLOCKED, window_days=window_days)

        parsed, parse_reason = _parse_results(page, window_days=window_days, limit=wanted)
        if parsed:
            return _outcome(text, parsed, reason=None, window_days=window_days)
        if parse_reason == _REASON_PARSE_ERROR:
            return _outcome(text, [], reason=parse_reason, window_days=window_days)
        last_reason = _REASON_NO_RESULTS

    return _outcome(text, [], reason=last_reason, window_days=windows[-1])


# --------------------------------------------------------------------------- #
# request construction
# --------------------------------------------------------------------------- #
def _windows(preferred_days: object, fallback_days: object) -> list[int]:
    result: list[int] = []
    for candidate, fallback in ((preferred_days, 7), (fallback_days, 30)):
        try:
            value = int(candidate)
        except (TypeError, ValueError):
            value = fallback
        if value > 0 and value not in result:
            result.append(value)
    return result


def _date_filter(window_days: int) -> str:
    if window_days <= 7:
        return "w"
    if window_days <= 30:
        return "m"
    return "y"


def _build_search_url(query: str, window_days: int) -> str:
    terms = f"{SITE_FILTER} {query}".strip()
    # ``df`` is DuckDuckGo's date filter (w=week, m=month), not a tracking
    # parameter.  No ``kl``/``s``/referrer or user identifier is added.
    params = urllib.parse.urlencode({"q": terms, "df": _date_filter(window_days)})
    return f"{DUCKDUCKGO_HTML_URL}?{params}"


# --------------------------------------------------------------------------- #
# default fetcher (stdlib, bounded)
# --------------------------------------------------------------------------- #
def _default_fetch(url: str, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status is not None and int(status) >= 400:
                raise FetchError(_REASON_HTTP_ERROR)
            raw = response.read(MAX_BODY_BYTES)
    except FetchError:
        raise
    except urllib.error.HTTPError as exc:  # subclass of URLError
        raise FetchError(_REASON_HTTP_ERROR) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise FetchError(_REASON_TIMEOUT) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise FetchError(_REASON_TIMEOUT) from exc
        raise FetchError(_REASON_NETWORK) from exc
    except OSError as exc:
        raise FetchError(_REASON_NETWORK) from exc

    try:
        return raw.decode("utf-8", errors="replace")
    except Exception as exc:  # pragma: no cover - decode with replace is safe
        raise FetchError(_REASON_INVALID_RESPONSE) from exc


def _coerce_body(body: object) -> Optional[str]:
    if isinstance(body, str):
        return body
    if isinstance(body, (bytes, bytearray)):
        return bytes(body).decode("utf-8", errors="replace")
    return None


def _looks_blocked(page: str) -> bool:
    lowered = page.lower()
    return any(marker in lowered for marker in _BLOCK_MARKERS)


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #
class _DuckDuckGoParser(HTMLParser):
    """Extract ``result__a`` titles and following ``result__snippet`` blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._current: Optional[dict[str, str]] = None
        self._capture: Optional[str] = None
        self._depth = 0
        self._buf: list[str] = []

    # -- parser callbacks ---------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        classes = set((dict(attrs).get("class") or "").split())
        href = dict(attrs).get("href") or ""

        if self._capture is not None:
            if "result__a" in classes or "result__snippet" in classes:
                self._finish_capture()
            else:
                self._depth += 1
                return

        if tag == "a" and "result__a" in classes:
            self._finalize_current()
            self._current = {"title": "", "href": href, "snippet": ""}
            self._begin_capture("title")
        elif "result__snippet" in classes and self._current is not None:
            self._begin_capture("snippet")

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, Optional[str]]]
    ) -> None:
        # Void/self-closing tags inside a title/snippet must not unbalance the
        # depth counter.
        if self._capture is not None:
            return
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if self._capture is None:
            return
        self._depth -= 1
        if self._depth <= 0:
            self._finish_capture()

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._buf.append(data)

    def close(self) -> None:
        super().close()
        self._finalize_current()

    # -- helpers ------------------------------------------------------------
    def _begin_capture(self, field: str) -> None:
        self._capture = field
        self._depth = 1
        self._buf = []

    def _finish_capture(self) -> None:
        if self._capture is not None and self._current is not None:
            limit = MAX_TITLE_CHARS if self._capture == "title" else MAX_SNIPPET_CHARS
            self._current[self._capture] = _sanitize_text("".join(self._buf), limit)
        self._capture = None
        self._depth = 0
        self._buf = []

    def _finalize_current(self) -> None:
        self._finish_capture()
        if self._current is not None:
            if self._current.get("title") or self._current.get("href"):
                self.results.append(self._current)
            self._current = None


def _parse_results(
    page: str, *, window_days: int, limit: int
) -> tuple[list[dict[str, Any]], Optional[str]]:
    parser = _DuckDuckGoParser()
    try:
        parser.feed(page)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML is a normal failure
        return [], _REASON_PARSE_ERROR

    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in parser.results:
        url = _sanitize_result_url(raw.get("href", ""))
        if not url or url in seen:
            continue
        title = _sanitize_text(raw.get("title", ""), MAX_TITLE_CHARS)
        if not title:
            continue
        snippet = _sanitize_text(raw.get("snippet", ""), MAX_SNIPPET_CHARS)
        seen.add(url)
        results.append(
            {
                "title": title,
                "url": url,
                "company": _company_from_title(title),
                "channel": "web_post",
                "snippet": snippet,
                "posted_at": _extract_posted_at(f"{title} {snippet}"),
                "window_days": int(window_days),
            }
        )
        if len(results) >= limit:
            break
    return results, None


def _sanitize_text(value: object, limit: int) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]*>", " ", text)
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    text = re.sub(r"\s+", " ", text).strip()
    if limit > 0 and len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _sanitize_result_url(href: object) -> str:
    """Return a clean LinkedIn post/pulse URL, or ``""`` when unsuitable."""

    raw = html.unescape(str(href or "")).strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    if raw.startswith("/"):
        return ""

    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""

    # DuckDuckGo wraps outbound links as /l/?uddg=<encoded target>.
    host = (parsed.hostname or "").lower()
    if host == "duckduckgo.com" or host.endswith(".duckduckgo.com"):
        if parsed.path.startswith("/l/"):
            target = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
            if not target:
                return ""
            raw = target
            if raw.startswith("//"):
                raw = "https:" + raw
            try:
                parsed = urllib.parse.urlsplit(raw)
            except ValueError:
                return ""
        else:
            return ""

    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        return ""
    if not parsed.netloc or "@" in parsed.netloc:
        return ""
    host = (parsed.hostname or "").lower()
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        # The query is site-restricted; anything else is an ad/redirect.
        return ""

    path = parsed.path or "/"
    if not (path.startswith("/posts/") or path.startswith("/pulse/")):
        # Explicitly excludes /jobs/, /feed/update and other non-publication
        # LinkedIn surfaces.
        return ""
    if path in {"/posts/", "/pulse/"}:
        return ""

    # Strip query string and fragment (utm_, trk, redirect tokens, etc.).
    return urllib.parse.urlunsplit((scheme, host, path, "", ""))


def _company_from_title(title: str) -> str:
    """Use an explicit ``"Author on LinkedIn: ..."`` prefix, never guess."""

    match = re.match(r"^(.{1,120}?)\s+on\s+LinkedIn\b", title, re.IGNORECASE)
    if not match:
        return ""
    company = match.group(1).strip(" \t-–—|:,")
    return company if company else ""


def _extract_posted_at(text: str) -> Optional[str]:
    """Extract only explicit calendar dates; relative ages stay unknown."""

    for match in _ISO_DATE_RE.finditer(text):
        parsed = _safe_date_from_iso(match.group(0))
        if parsed:
            return parsed

    match = _DMY_DATE_RE.search(text)
    if match:
        parsed = _safe_date(
            int(match.group(3)),
            _MONTHS[match.group(2).lower()],
            int(match.group(1)),
        )
        if parsed:
            return parsed

    match = _MDY_DATE_RE.search(text)
    if match:
        parsed = _safe_date(
            int(match.group(3)),
            _MONTHS[match.group(1).lower()],
            int(match.group(2)),
        )
        if parsed:
            return parsed
    return None


def _safe_date_from_iso(value: str) -> Optional[str]:
    try:
        year, month, day = (int(part) for part in value.split("-"))
        return date(year, month, day).isoformat()
    except (TypeError, ValueError):
        return None


def _safe_date(year: int, month: int, day: int) -> Optional[str]:
    try:
        return date(year, month, day).isoformat()
    except (TypeError, ValueError):
        return None


def _outcome(
    query: str,
    results: list[dict[str, Any]],
    *,
    reason: Optional[str],
    window_days: Optional[int],
) -> dict[str, Any]:
    return {
        "query": query,
        "results": results,
        "reason": reason,
        "window_days": window_days,
        "source": "duckduckgo_html",
    }
