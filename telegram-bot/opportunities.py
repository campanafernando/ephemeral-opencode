"""Durable opportunity inbox for Assistant.

The store keeps the canonical LinkedIn job/post URLs the bot has seen, queued,
applied to or skipped.  It is intentionally separate from the PII-free memory:
URLs/titles/companies are public job metadata, never CV or contact data.

Statuses:
- ``new``      ingested but not shown/applied yet
- ``seen``     shown in a digest/search
- ``applied``  the application was confirmed as sent
- ``skipped``  the job was dead / the operator rejected it
- ``failed``   an attempt failed and should not be retried by the digest

The table lives in the same SQLite file as history/memory/profile, on the
persistent ``/data`` volume.  No values are logged; ``repr`` hides rows.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional
from urllib.parse import urlsplit, urlunsplit

__all__ = ["OpportunityStore", "normalize_url", "STATUSES"]

STATUSES = frozenset({"new", "seen", "applied", "skipped", "failed"})
MAX_URL_CHARS = 2048
MAX_TEXT_CHARS = 300

_SCHEMA = """
CREATE TABLE IF NOT EXISTS opportunities (
    url TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    source TEXT NOT NULL DEFAULT 'bot',
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    applied_at REAL
);
CREATE INDEX IF NOT EXISTS idx_opportunities_status_seen
    ON opportunities(status, last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_opportunities_applied
    ON opportunities(applied_at);
"""

_TRACKING_PREFIXES = (
    "utm_",
    "trk",
    "trackingid",
    "refid",
    "src",
    "source",
    "urlhash",
    "mt",
    "issdui",
)


def _clean(value: object, limit: int = MAX_TEXT_CHARS) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit].strip()


def normalize_url(value: object) -> str:
    """Canonical public URL: http(s), no query/fragment, no trailing slash."""

    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    if host in {"javascript", "data", "file"}:
        return ""
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")
    try:
        port = parts.port
    except ValueError:
        return ""
    netloc = f"{host}:{port}" if port else host
    cleaned = urlunsplit((parts.scheme, netloc, path, "", ""))
    return cleaned[:MAX_URL_CHARS]


def _card_value(card: Any, *names: str) -> str:
    if isinstance(card, Mapping):
        for name in names:
            value = card.get(name)
            if value is not None and str(value).strip():
                return _clean(value)
        return ""
    for name in names:
        value = getattr(card, name, None)
        if value is not None and str(value).strip():
            return _clean(value)
    return ""


class OpportunityStore:
    """Thread-safe durable inbox of job/post URLs."""

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self._clock = clock
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._open()

    def __repr__(self) -> str:  # noqa: D105 - never print rows
        return f"OpportunityStore(path={str(self.path)!r})"

    __str__ = __repr__

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(_SCHEMA)
        conn.commit()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(f"{self.path}{suffix}", 0o600)
            except OSError:
                pass
        self._conn = conn

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._open()
        assert self._conn is not None
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    # -- writes ------------------------------------------------------------ #
    def upsert(
        self,
        url: object,
        *,
        title: object = "",
        company: object = "",
        channel: object = "",
        status: str = "new",
        source: str = "bot",
    ) -> bool:
        canonical = normalize_url(url)
        if not canonical:
            return False
        state = str(status or "new").lower()
        if state not in STATUSES:
            state = "new"
        now = float(self._clock())
        with self._lock:
            conn = self._connection()
            existing = conn.execute(
                "SELECT url FROM opportunities WHERE url = ?", (canonical,)
            ).fetchone()
            with conn:
                conn.execute(
                    "INSERT INTO opportunities "
                    "(url, title, company, channel, status, source, first_seen, "
                    " last_seen, applied_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(url) DO UPDATE SET "
                    "title = CASE WHEN excluded.title != '' THEN excluded.title "
                    "ELSE opportunities.title END, "
                    "company = CASE WHEN excluded.company != '' THEN excluded.company "
                    "ELSE opportunities.company END, "
                    "channel = CASE WHEN excluded.channel != '' THEN excluded.channel "
                    "ELSE opportunities.channel END, "
                    "status = CASE WHEN opportunities.status = 'applied' THEN 'applied' "
                    "ELSE excluded.status END, "
                    "source = excluded.source, last_seen = excluded.last_seen, "
                    "applied_at = CASE WHEN excluded.status = 'applied' "
                    "THEN excluded.applied_at ELSE opportunities.applied_at END",
                    (
                        canonical,
                        _clean(title),
                        _clean(company),
                        _clean(channel),
                        state,
                        _clean(source, 40),
                        now,
                        now,
                        now if state == "applied" else None,
                    ),
                )
            return existing is None

    def upsert_many(
        self,
        items: Iterable[Any],
        *,
        status: str = "new",
        source: str = "bot",
    ) -> list[str]:
        inserted: list[str] = []
        for item in items or ():
            url = _card_value(item, "url", "job_url", "href")
            if not url:
                continue
            if self.upsert(
                url,
                title=_card_value(item, "title", "role"),
                company=_card_value(item, "company", "company_name"),
                channel=_card_value(item, "channel", "apply_channel"),
                status=status,
                source=source,
            ):
                inserted.append(normalize_url(url))
        return inserted

    def mark(self, url: object, status: str) -> bool:
        canonical = normalize_url(url)
        state = str(status or "").lower()
        if not canonical or state not in STATUSES:
            return False
        now = float(self._clock())
        with self._lock:
            conn = self._connection()
            with conn:
                cursor = conn.execute(
                    "UPDATE opportunities SET "
                    "status = CASE WHEN status = 'applied' AND ? != 'applied' "
                    "THEN 'applied' ELSE ? END, last_seen = ?, "
                    "applied_at = CASE WHEN ? = 'applied' THEN ? ELSE applied_at END "
                    "WHERE url = ?",
                    (state, state, now, state, now, canonical),
                )
            if cursor.rowcount:
                return True
            # "já apliquei nessa" may reference a URL the digest never stored.
            return self.upsert(
                canonical, status=state, source="operator"
            )

    def mark_seen(self, urls: Iterable[object]) -> int:
        return sum(1 for url in urls if self.mark(url, "seen"))

    def mark_applied(self, url: object) -> bool:
        return self.mark(url, "applied")

    def mark_skipped(self, url: object) -> bool:
        return self.mark(url, "skipped")

    def mark_failed(self, url: object) -> bool:
        return self.mark(url, "failed")

    # -- reads ------------------------------------------------------------- #
    def status(self, url: object) -> str:
        canonical = normalize_url(url)
        if not canonical:
            return ""
        with self._lock:
            row = self._connection().execute(
                "SELECT status FROM opportunities WHERE url = ?", (canonical,)
            ).fetchone()
        return str(row["status"]) if row is not None else ""

    def is_applied(self, url: object) -> bool:
        canonical = normalize_url(url)
        if not canonical:
            return False
        with self._lock:
            row = self._connection().execute(
                "SELECT status FROM opportunities WHERE url = ?", (canonical,)
            ).fetchone()
        return bool(row is not None and row["status"] == "applied")

    def applied_urls(self) -> set[str]:
        with self._lock:
            rows = self._connection().execute(
                "SELECT url FROM opportunities WHERE status = 'applied'"
            ).fetchall()
        return {str(row["url"]) for row in rows}

    def new(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.list(limit=limit, status="new")

    def list(
        self, limit: int = 100, status: Optional[str] = None
    ) -> list[dict[str, Any]]:
        bounded = max(1, min(500, int(limit)))
        with self._lock:
            if status:
                rows = self._connection().execute(
                    "SELECT * FROM opportunities WHERE status = ? "
                    "ORDER BY last_seen DESC, url ASC LIMIT ?",
                    (str(status).lower(), bounded),
                ).fetchall()
            else:
                rows = self._connection().execute(
                    "SELECT * FROM opportunities ORDER BY last_seen DESC, url ASC "
                    "LIMIT ?",
                    (bounded,),
                ).fetchall()
        return [dict(row) for row in rows]
