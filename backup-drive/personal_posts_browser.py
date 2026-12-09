"""LinkedIn content search through the shared browser.

This is the fallback for :mod:`personal_web_search` when DuckDuckGo blocks or
returns no results.  It opens LinkedIn's content search (last month, sorted by
date), scrolls a few times and returns public post text plus any opportunity
links found in the post.  No credentials, tokens or tracking parameters are
logged or returned.

The function is best-effort: browser/renderer failures return an empty result
with a stable reason instead of raising into the API.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote_plus

MAX_POSTS = 10
MAX_TEXT_CHARS = 4000
MAX_SNIPPET_CHARS = 1200
DEFAULT_TIMEOUT_MS = 45_000
SCROLLS = 4

_URL_RE = re.compile(r"https?://[^\s<>'\"\)\]]+", re.IGNORECASE)
_AGE_RE = re.compile(r"\b(\d+)\s*(h|d|w|m|min|hora|horas|dia|dias)\b", re.IGNORECASE)
_BOILERPLATE = {
    "publicação no feed",
    "publicacao no feed",
    "seguir",
    "follow",
    "• 1º",
    "• 2º",
    "• 3º",
    "• 3º e +",
    "• seguindo",
}


def _search_url(query: str) -> str:
    return (
        "https://www.linkedin.com/search/results/content/"
        f"?keywords={quote_plus(query)}"
        "&datePosted=%22past-month%22"
        "&sortBy=%22date_posted%22"
    )


def _clean(value: object, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _author(lines: list[str]) -> str:
    for line in lines[:10]:
        low = line.lower()
        if low in _BOILERPLATE or "•" in line or line.startswith("#") or not line:
            continue
        if _AGE_RE.search(line) and len(line) < 20:
            continue
        if low.startswith(("acesse", "disponível", "available now")):
            continue
        return _clean(line, 80)
    return ""


def _posted(lines: list[str]) -> str:
    for line in lines[:15]:
        match = _AGE_RE.search(line)
        if match:
            return match.group(0)
    return ""


def _title(lines: list[str], author: str) -> str:
    candidates = []
    found_author = not author
    for line in lines:
        if not found_author:
            if line == author:
                found_author = True
            continue
        low = line.lower()
        if low in _BOILERPLATE or "•" in line or _AGE_RE.fullmatch(line):
            continue
        candidates.append(line)
    for line in candidates:
        low = line.lower()
        if line.startswith("#") or any(
            marker in low
            for marker in (
                "hiring",
                "opening",
                "oportunidade",
                "vaga",
                "remote",
                "latam",
                "we are looking",
                "job",
            )
        ):
            if len(line) >= 10:
                return line
    for line in candidates:
        if len(line) >= 30 and not _URL_RE.fullmatch(line):
            return line
    return candidates[0] if candidates else (author or "Publicação no LinkedIn")


def _parse_posts(raw: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    seen_texts: list[str] = []
    results: list[dict[str, Any]] = []
    # Search results render nested containers; the outer one carries the
    # author.  Process larger texts first and drop exact/nested duplicates.
    ordered = sorted(
        raw,
        key=lambda item: len(str(item.get("t") or "")),
        reverse=True,
    )
    for item in ordered:
        text = str(item.get("t") or "").strip()
        if len(text) < 250:
            continue
        normalized = re.sub(r"\s+", " ", text).strip()
        if any(
            normalized in previous or previous in normalized
            for previous in seen_texts
        ):
            continue
        seen_texts.append(normalized)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        urls = []
        for url in _URL_RE.findall(text):
            cleaned = url.rstrip(".,;:")
            if cleaned not in urls:
                urls.append(cleaned)
        author = _author(lines)
        results.append(
            {
                "title": _clean(_title(lines, author), 180),
                "url": urls[0] if urls else "",
                "company": author,
                "channel": "web_post",
                "snippet": _clean(text, MAX_SNIPPET_CHARS),
                "posted_at": _posted(lines),
                "window_days": 30,
                "links": urls[:10],
            }
        )
        if len(results) >= limit:
            break
    return results


def search_linkedin_posts(
    query: str,
    *,
    limit: int = 5,
    posted_within_days: int = 30,
) -> dict[str, Any]:
    """Search recent LinkedIn posts in the shared browser."""

    text = _clean(query, 500)
    if not text:
        return {"results": [], "reason": "empty_query", "window_days": None, "source": "browser"}
    try:
        wanted = max(1, min(MAX_POSTS, int(limit)))
    except (TypeError, ValueError):
        wanted = 5
    try:
        days = 30 if int(posted_within_days or 30) >= 30 else 7
    except (TypeError, ValueError):
        days = 30

    session = None
    try:
        from browser_runner import CdpBrowserSession

        session = CdpBrowserSession()
        lease = session.acquire_page(prefer_new=True)
        page = lease.page
        page.goto(
            _search_url(text),
            wait_until="domcontentloaded",
            timeout=DEFAULT_TIMEOUT_MS,
        )
        page.wait_for_timeout(2500)
        for _ in range(SCROLLS):
            try:
                page.mouse.wheel(0, 2200)
            except Exception:  # noqa: BLE001 - fakes/older drivers
                pass
            page.wait_for_timeout(900)
        raw = page.evaluate(
            """() => [...document.querySelectorAll('[componentkey]')]
              .filter(e => e.tagName === 'DIV')
              .map(e => ({t: (e.innerText || '').trim()}))
              .filter(x => x.t.length > 250)"""
        )
        if not isinstance(raw, list):
            return {
                "results": [],
                "reason": "invalid_response",
                "window_days": days,
                "source": "browser",
            }
        results = _parse_posts(raw, limit=wanted)
        return {
            "results": results,
            "reason": None if results else "no_results",
            "window_days": days,
            "source": "browser",
        }
    except Exception:  # noqa: BLE001 - browser failures stay opaque
        return {
            "results": [],
            "reason": "browser_search_failed",
            "window_days": days,
            "source": "browser",
        }
    finally:
        if session is not None:
            try:
                session.disconnect()
            except Exception:  # noqa: BLE001
                pass


__all__ = ["search_linkedin_posts"]
