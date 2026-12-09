"""Postgres-backed history store (additive; SQLite stays the fallback).

Same duck-typed surface as :class:`store.HistoryStore`.  Every query is
scoped by ``bot_slug`` (one shared database, one row-set per bot) with
``%s`` placeholders.  ``psycopg`` is imported lazily, only when a real pool
is created; injecting a pool (tests) never touches the driver.

The store never closes the shared pool: ``close()`` only marks the store
closed.  The app owns the pool lifecycle and closes it once at shutdown.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Optional

from store import _clean, _looks_hashed, chat_key

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS bots (
        bot_slug TEXT PRIMARY KEY
                CHECK (bot_slug ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
        telegram_bot_id BIGINT UNIQUE,
        telegram_username TEXT,
        session_id TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bot_messages (
        id BIGSERIAL PRIMARY KEY,
        bot_slug TEXT NOT NULL REFERENCES bots(bot_slug) ON DELETE CASCADE,
        chat_key TEXT NOT NULL CHECK (chat_key ~ '^[0-9a-f]{40}$'),
        role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
        content TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_bot_messages_ctx "
    "ON bot_messages (bot_slug, chat_key, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_bot_messages_age "
    "ON bot_messages (bot_slug, created_at)",
    """
    CREATE TABLE IF NOT EXISTS bot_poll_offsets (
        bot_slug TEXT PRIMARY KEY REFERENCES bots(bot_slug) ON DELETE CASCADE,
        "offset" BIGINT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
)

_pool: Any = None
_pool_key: tuple[Any, ...] | None = None
_pool_lock = threading.Lock()


def get_pool(url: str, min_size: int = 1, max_size: int = 3, *, pool_factory: Any = None) -> Any:
    """Return the process-wide pool, creating it once (lazy psycopg import)."""
    global _pool, _pool_key
    key = (url, int(min_size), int(max_size), id(pool_factory) if pool_factory else None)
    with _pool_lock:
        if _pool is not None and _pool_key == key:
            return _pool
        if _pool is not None:
            raise RuntimeError("pg pool already configured with different settings")
        if pool_factory is not None:
            _pool = pool_factory(url, int(min_size), int(max_size))
        else:
            try:
                from psycopg.rows import dict_row
                from psycopg_pool import ConnectionPool
            except ImportError as exc:
                raise RuntimeError("psycopg is required for DATABASE_URL mode") from exc
            _pool = ConnectionPool(
                conninfo=url,
                min_size=int(min_size),
                max_size=max(int(min_size), int(max_size)),
                kwargs={"row_factory": dict_row},
                open=True,
            )
        _pool_key = key
        return _pool


def close_pool() -> None:
    """Close the shared pool once and forget it (shutdown / tests)."""
    global _pool, _pool_key
    with _pool_lock:
        pool, _pool, _pool_key = _pool, None, None
    if pool is not None:
        try:
            pool.close()
        except Exception:  # noqa: BLE001 - shutdown must not raise
            pass


# -- shared helpers (also used by pg_memory) -------------------------------- #

def _epoch_to_dt(value: Optional[float]) -> Optional[datetime]:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), tz=timezone.utc)


def _dt_to_epoch(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _row_get(row: Any, name: str, index: Optional[int] = None) -> Any:
    try:
        return row[name]
    except (KeyError, TypeError, IndexError):
        pass
    if index is not None:
        try:
            return row[index]
        except (TypeError, IndexError, KeyError):
            return None
    return None


@contextmanager
def _pool_conn(pool: Any) -> Iterator[Any]:
    with pool.connection() as conn:
        yield conn


@contextmanager
def _tx(conn: Any) -> Iterator[None]:
    transaction = getattr(conn, "transaction", None)
    if callable(transaction):
        with transaction():
            yield
    else:
        yield


@contextmanager
def _cursor(conn: Any) -> Iterator[Any]:
    cursor = conn.cursor()
    if hasattr(cursor, "__enter__"):
        with cursor as cur:
            yield cur
    else:
        yield cursor


class PgHistoryStore:
    """History + poll offset over Postgres, scoped by ``bot_slug``."""

    def __init__(
        self,
        pool: Any,
        bot_slug: str,
        *,
        max_messages: int = 20,
        ttl_seconds: int = 7 * 24 * 3600,
        max_content_chars: int = 4000,
        max_total_chars: int = 12000,
        clock: Callable[[], float] = time.time,
        ensure_schema: bool = True,
        session_id: str = "",
    ) -> None:
        if not str(bot_slug or "").strip():
            raise ValueError("bot_slug is required for PgHistoryStore")
        self.pool = pool
        self.bot_slug = str(bot_slug).strip().lower()
        self.max_messages = max(2, int(max_messages))
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.max_content_chars = max(64, int(max_content_chars))
        self.max_total_chars = max(256, int(max_total_chars))
        self._clock = clock
        self._closed = False
        if ensure_schema:
            self._ensure_schema(session_id)

    def __repr__(self) -> str:  # noqa: D105 - no content/chat ids
        return (
            f"PgHistoryStore(bot_slug={self.bot_slug!r}, "
            f"max_messages={self.max_messages!r}, ttl_seconds={self.ttl_seconds!r})"
        )

    __str__ = __repr__

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("history store is closed")

    def _key(self, chat: str | int) -> str:
        return str(chat) if _looks_hashed(chat) else chat_key(chat)

    def _ensure_schema(self, session_id: str = "") -> None:
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    for statement in SCHEMA_STATEMENTS:
                        cur.execute(statement)
                    cur.execute(
                        "INSERT INTO bots (bot_slug, session_id) VALUES (%s, %s) "
                        "ON CONFLICT (bot_slug) DO UPDATE SET "
                        "session_id = EXCLUDED.session_id, updated_at = now()",
                        (self.bot_slug, session_id or None),
                    )

    def ping(self) -> None:
        """Fail-fast boot check (``SELECT 1``)."""
        self._check_open()
        with _pool_conn(self.pool) as conn:
            with _cursor(conn) as cur:
                cur.execute("SELECT 1")

    def close(self) -> None:
        # Deliberately does NOT close the shared pool (app owns it, once).
        self._closed = True

    # -- history --------------------------------------------------------- #
    def append_turn(self, chat: str | int, user_text: str, assistant_text: str) -> None:
        self._check_open()
        now = float(self._clock())
        now_dt = _epoch_to_dt(now)
        key = self._key(chat)
        rows = (
            (self.bot_slug, key, "user", _clean(user_text, self.max_content_chars), now_dt),
            (self.bot_slug, key, "assistant", _clean(assistant_text, self.max_content_chars), now_dt),
        )
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    for row in rows:
                        cur.execute(
                            "INSERT INTO bot_messages "
                            "(bot_slug, chat_key, role, content, created_at) "
                            "VALUES (%s, %s, %s, %s, %s)",
                            row,
                        )
                    self._prune(cur, key, now)

    def _prune(self, cur: Any, key: str, now: float) -> None:
        cutoff = _epoch_to_dt(now - self.ttl_seconds)
        batches = 0
        while batches < 10:  # bounded TTL sweep, never unbounded on write path
            cur.execute(
                "DELETE FROM bot_messages WHERE id IN ("
                "SELECT id FROM bot_messages "
                "WHERE bot_slug = %s AND created_at < %s "
                "ORDER BY created_at LIMIT 5000)",
                (self.bot_slug, cutoff),
            )
            if int(getattr(cur, "rowcount", 0) or 0) < 5000:
                break
            batches += 1
        cur.execute(
            "DELETE FROM bot_messages m WHERE m.bot_slug = %s AND m.chat_key = %s "
            "AND m.id < (SELECT id FROM bot_messages "
            "WHERE bot_slug = %s AND chat_key = %s "
            "ORDER BY id DESC LIMIT 1 OFFSET %s)",
            (self.bot_slug, key, self.bot_slug, key, self.max_messages - 1),
        )

    def prune(self) -> None:
        """Periodic TTL sweep for this bot (bounded batches)."""
        self._check_open()
        now = float(self._clock())
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    # Reuse the TTL half of _prune with a dummy chat cap skipped:
                    # cap delete with an impossible key is a no-op, so instead
                    # just run the bounded sweep directly.
                    cutoff = _epoch_to_dt(now - self.ttl_seconds)
                    for _ in range(10):
                        cur.execute(
                            "DELETE FROM bot_messages WHERE id IN ("
                            "SELECT id FROM bot_messages "
                            "WHERE bot_slug = %s AND created_at < %s "
                            "ORDER BY created_at LIMIT 5000)",
                            (self.bot_slug, cutoff),
                        )
                        if int(getattr(cur, "rowcount", 0) or 0) < 5000:
                            break

    def history(
        self,
        chat: str | int,
        *,
        budget_chars: Optional[int] = None,
    ) -> list[dict[str, str]]:
        self._check_open()
        key = self._key(chat)
        budget = self.max_total_chars if budget_chars is None else max(256, int(budget_chars))
        since = _epoch_to_dt(float(self._clock()) - self.ttl_seconds)
        with _pool_conn(self.pool) as conn:
            with _cursor(conn) as cur:
                cur.execute(
                    "SELECT role, content FROM bot_messages "
                    "WHERE bot_slug = %s AND chat_key = %s AND created_at >= %s "
                    "ORDER BY id DESC LIMIT %s",
                    (self.bot_slug, key, since, self.max_messages),
                )
                rows = cur.fetchall()
        selected: list[dict[str, str]] = []
        used = 0
        for row in rows:  # newest first, so dropping the tail drops oldest
            content = str(_row_get(row, "content", 1) or "")
            if used + len(content) > budget and selected:
                break
            selected.append({"role": str(_row_get(row, "role", 0) or ""), "content": content})
            used += len(content)
        selected.reverse()
        return selected

    def clear(self, chat: str | int) -> None:
        self._check_open()
        key = self._key(chat)
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    cur.execute(
                        "DELETE FROM bot_messages WHERE bot_slug = %s AND chat_key = %s",
                        (self.bot_slug, key),
                    )

    # -- poll offset ----------------------------------------------------- #
    def get_offset(self) -> Optional[int]:
        self._check_open()
        with _pool_conn(self.pool) as conn:
            with _cursor(conn) as cur:
                cur.execute(
                    'SELECT "offset" FROM bot_poll_offsets WHERE bot_slug = %s',
                    (self.bot_slug,),
                )
                row = cur.fetchone()
        if row is None:
            return None
        try:
            value = _row_get(row, "offset", 0)
            return None if value is None else int(value)
        except (TypeError, ValueError):
            return None

    def set_offset(self, offset: int) -> None:
        self._check_open()
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    cur.execute(
                        'INSERT INTO bot_poll_offsets (bot_slug, "offset", updated_at) '
                        "VALUES (%s, %s, now()) "
                        "ON CONFLICT (bot_slug) DO UPDATE SET "
                        '"offset" = EXCLUDED."offset", updated_at = now()',
                        (self.bot_slug, int(offset)),
                    )

    def stats(self) -> dict[str, int]:
        self._check_open()
        with _pool_conn(self.pool) as conn:
            with _cursor(conn) as cur:
                cur.execute(
                    "SELECT COUNT(*) AS messages, COUNT(DISTINCT chat_key) AS chats "
                    "FROM bot_messages WHERE bot_slug = %s",
                    (self.bot_slug,),
                )
                row = cur.fetchone()
        return {
            "messages": int(_row_get(row, "messages", 0) or 0),
            "chats": int(_row_get(row, "chats", 1) or 0),
        }


__all__ = ["PgHistoryStore", "SCHEMA_STATEMENTS", "close_pool", "get_pool"]
