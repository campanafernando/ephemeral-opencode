"""Postgres-backed durable memory (additive; SQLite stays the fallback).

Same duck-typed surface and helpers as :class:`memory.MemoryStore`:
normalisation, sensitive-value rejection, redaction, token scoring and
pruning logic are imported from ``memory.py``, never copied.  Every query
is scoped by ``bot_slug`` with ``%s`` placeholders.  ``close()`` marks the
store closed only; the app owns the shared pool and closes it once.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Iterable, Optional

from memory import (
    DEFAULT_CONFIDENCE,
    MAX_SOURCE_CHARS,
    MAX_SUMMARIES_PER_CHAT,
    MAX_SUMMARY_CHARS,
    MAX_VALUE_CHARS,
    MemoryItem,
    _SECRET_KEY_NAMES,
    _STOPWORDS,
    _clamp_confidence,
    _clean,
    _is_sensitive,
    _normalize_chat,
    _normalize_key,
    _normalize_kind,
    _normalize_kinds,
    _normalize_tags,
    _redact,
    _reject_sensitive,
    _score_item,
    _tags_from_json,
    _tags_to_json,
    _tokens,
    _truncate,
)
from pg_store import SCHEMA_STATEMENTS as _BASE_SCHEMA_STATEMENTS
from pg_store import _cursor, _dt_to_epoch, _epoch_to_dt, _pool_conn, _row_get, _tx

SCHEMA_STATEMENTS: tuple[str, ...] = _BASE_SCHEMA_STATEMENTS + (
    """
    CREATE TABLE IF NOT EXISTS bot_memories (
        id BIGSERIAL PRIMARY KEY,
        bot_slug TEXT NOT NULL REFERENCES bots(bot_slug) ON DELETE CASCADE,
        chat_key TEXT NOT NULL CHECK (chat_key ~ '^[0-9a-f]{40}$'),
        kind TEXT NOT NULL CHECK (kind IN
            ('fact', 'preference', 'decision', 'project', 'session', 'task', 'note')),
        "key" TEXT NOT NULL,
        value TEXT NOT NULL CHECK (char_length(value) <= 2000),
        tags JSONB NOT NULL DEFAULT '[]'::jsonb,
        source TEXT NOT NULL DEFAULT 'user',
        confidence double precision NOT NULL DEFAULT 0.8
            CHECK (confidence BETWEEN 0 AND 1),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        expires_at TIMESTAMPTZ,
        last_used_at TIMESTAMPTZ,
        UNIQUE (bot_slug, chat_key, kind, "key")
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_bot_memories_ctx "
    "ON bot_memories (bot_slug, chat_key, updated_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_bot_memories_kind "
    "ON bot_memories (bot_slug, chat_key, kind)",
    "CREATE INDEX IF NOT EXISTS idx_bot_memories_expires "
    "ON bot_memories (expires_at) WHERE expires_at IS NOT NULL",
    """
    CREATE TABLE IF NOT EXISTS bot_memory_summaries (
        id BIGSERIAL PRIMARY KEY,
        bot_slug TEXT NOT NULL REFERENCES bots(bot_slug) ON DELETE CASCADE,
        chat_key TEXT NOT NULL,
        summary TEXT NOT NULL,
        covers_until_id BIGINT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_bot_memory_summaries_ctx "
    "ON bot_memory_summaries (bot_slug, chat_key, id DESC)",
)

_COLUMNS = (
    'id, chat_key, kind, "key", value, tags, source, confidence, '
    "created_at, updated_at, expires_at, last_used_at"
)


def _tags_value(tags: tuple[str, ...]) -> Any:
    """JSONB value for psycopg when available; JSON text otherwise (fakes)."""
    try:
        from psycopg.types.json import Jsonb

        return Jsonb(list(tags))
    except Exception:  # noqa: BLE001 - driver absent (SQLite-only/test envs)
        return _tags_to_json(tags)


class PgMemoryStore:
    """Bounded durable memory over Postgres, scoped by ``bot_slug``."""

    def __init__(
        self,
        pool: Any,
        bot_slug: str,
        *,
        max_items: int = 500,
        default_ttl_seconds: Optional[int] = None,
        clock: Callable[[], float] = time.time,
        ensure_schema: bool = True,
        session_id: str = "",
    ) -> None:
        if not str(bot_slug or "").strip():
            raise ValueError("bot_slug is required for PgMemoryStore")
        self.pool = pool
        self.bot_slug = str(bot_slug).strip().lower()
        self.max_items = max(1, int(max_items))
        self.default_ttl_seconds = (
            None if default_ttl_seconds is None else max(1, int(default_ttl_seconds))
        )
        self._clock = clock
        self._closed = False
        if ensure_schema:
            self._ensure_schema(session_id)

    def __repr__(self) -> str:  # noqa: D105 - no chat ids or values
        return (
            f"PgMemoryStore(bot_slug={self.bot_slug!r}, max_items={self.max_items!r}, "
            f"ttl={self.default_ttl_seconds!r})"
        )

    __str__ = __repr__

    def __enter__(self) -> "PgMemoryStore":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("memory store is closed")

    def close(self) -> None:
        # Deliberately does NOT close the shared pool (app owns it, once).
        self._closed = True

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

    # -- row mapping ------------------------------------------------------- #
    def _row_to_item(self, row: Any) -> MemoryItem:
        tags_raw = _row_get(row, "tags", 5)
        if isinstance(tags_raw, (list, tuple)):
            tags = tuple(str(tag) for tag in tags_raw if str(tag))
        else:
            tags = _tags_from_json(tags_raw)
        return MemoryItem(
            id=int(_row_get(row, "id", 0) or 0),
            chat_key=str(_row_get(row, "chat_key", 1) or ""),
            kind=str(_row_get(row, "kind", 2) or ""),
            key=str(_row_get(row, "key", 3) or ""),
            value=str(_row_get(row, "value", 4) or ""),
            tags=tags,
            source=str(_row_get(row, "source", 6) or "user"),
            confidence=float(_row_get(row, "confidence", 7) or DEFAULT_CONFIDENCE),
            created_at=float(_dt_to_epoch(_row_get(row, "created_at", 8)) or 0.0),
            updated_at=float(_dt_to_epoch(_row_get(row, "updated_at", 9)) or 0.0),
            expires_at=_dt_to_epoch(_row_get(row, "expires_at", 10)),
            last_used_at=_dt_to_epoch(_row_get(row, "last_used_at", 11)),
        )

    # -- writes ------------------------------------------------------------ #
    def remember(
        self,
        chat: str | int,
        kind: str,
        key: str,
        value: str,
        *,
        tags: object = (),
        source: str = "user",
        confidence: object = DEFAULT_CONFIDENCE,
        ttl_seconds: Optional[int] = None,
    ) -> MemoryItem:
        self._check_open()
        chat_key = _normalize_chat(chat)
        normalized_kind = _normalize_kind(kind)
        normalized_key = _normalize_key(key)
        normalized_value = _clean(value, MAX_VALUE_CHARS)
        if not normalized_value:
            raise ValueError("memory value is required")
        normalized_tags = _normalize_tags(tags)
        if (
            normalized_key in _SECRET_KEY_NAMES
            or _is_sensitive(normalized_key)
            or _is_sensitive(normalized_value)
            or any(_is_sensitive(tag) for tag in normalized_tags)
        ):
            raise _reject_sensitive()

        ttl = self.default_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
        now = float(self._clock())
        expires_at = now + max(1, ttl) if ttl is not None else None
        normalized_source = _clean(_redact(source), MAX_SOURCE_CHARS) or "user"
        normalized_confidence = _clamp_confidence(confidence)

        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    cur.execute(
                        "INSERT INTO bot_memories "
                        '(bot_slug, chat_key, kind, "key", value, tags, source, '
                        "confidence, created_at, updated_at, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        'ON CONFLICT (bot_slug, chat_key, kind, "key") DO UPDATE SET '
                        "value = EXCLUDED.value, tags = EXCLUDED.tags, "
                        "source = EXCLUDED.source, "
                        "confidence = EXCLUDED.confidence, "
                        "updated_at = EXCLUDED.updated_at, "
                        "expires_at = EXCLUDED.expires_at "
                        f"RETURNING {_COLUMNS}",
                        (
                            self.bot_slug,
                            chat_key,
                            normalized_kind,
                            normalized_key,
                            normalized_value,
                            _tags_value(normalized_tags),
                            normalized_source,
                            normalized_confidence,
                            _epoch_to_dt(now),
                            _epoch_to_dt(now),
                            _epoch_to_dt(expires_at),
                        ),
                    )
                    row = cur.fetchone()
                    if row is None:  # defensive: should be impossible
                        raise RuntimeError("memory write failed")
                    self._prune_chat(cur, chat_key, now, keep_id=int(_row_get(row, "id", 0) or 0))
        return self._row_to_item(row)

    def forget(
        self,
        chat: str | int,
        *,
        id: Optional[int] = None,
        key: Optional[str] = None,
        kind: Optional[str] = None,
    ) -> int:
        self._check_open()
        if id is None and key is None and kind is None:
            raise ValueError("forget requires id, key or kind")
        chat_key = _normalize_chat(chat)
        clauses = ["bot_slug = %s", "chat_key = %s"]
        params: list[object] = [self.bot_slug, chat_key]
        if id is not None:
            clauses.append("id = %s")
            params.append(int(id))
        if key is not None:
            clauses.append('"key" = %s')
            params.append(_normalize_key(key))
        if kind is not None:
            clauses.append("kind = %s")
            params.append(_normalize_kind(kind))
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    cur.execute(
                        f"DELETE FROM bot_memories WHERE {' AND '.join(clauses)}",
                        tuple(params),
                    )
                    removed = int(cur.rowcount or 0)
        return removed

    # -- retrieval --------------------------------------------------------- #
    def search(
        self,
        chat: str | int,
        query: str,
        *,
        limit: int = 8,
        kinds: Optional[Iterable[str] | str] = None,
    ) -> list[MemoryItem]:
        self._check_open()
        chat_key = _normalize_chat(chat)
        limit = max(1, min(self.max_items, int(limit)))
        normalized_kinds = _normalize_kinds(kinds)
        now = float(self._clock())
        clauses = ["bot_slug = %s", "chat_key = %s", "(expires_at IS NULL OR expires_at > %s)"]
        params: list[object] = [self.bot_slug, chat_key, _epoch_to_dt(now)]
        if normalized_kinds:
            placeholders = ", ".join("%s" for _ in normalized_kinds)
            clauses.append(f"kind IN ({placeholders})")
            params.extend(normalized_kinds)
        with _pool_conn(self.pool) as conn:
            with _cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_COLUMNS} FROM bot_memories WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY updated_at DESC, id DESC",
                    tuple(params),
                )
                rows = cur.fetchall()

        query_tokens = tuple(
            token for token in _tokens(query) if token not in _STOPWORDS
        )
        scored: list[tuple[int, float, int, MemoryItem]] = []
        for row in rows:
            item = self._row_to_item(row)
            score = _score_item(item, query_tokens)
            if query_tokens and score <= 0:
                continue
            scored.append((score, item.updated_at, item.id, item))
        scored.sort(key=lambda entry: (-entry[0], -entry[1], -entry[2]))
        return [entry[3] for entry in scored[:limit]]

    def context(
        self,
        chat: str | int,
        query: str = "",
        *,
        limit: int = 8,
        max_chars: int = 4000,
    ) -> str:
        self._check_open()
        max_chars = max(0, int(max_chars))
        if max_chars == 0:
            return ""
        limit = max(1, min(self.max_items, int(limit)))
        summary = self.latest_summary(chat)
        items = self.search(chat, query, limit=limit)
        if not summary and not items:
            return ""

        rendered: list[tuple[str, Optional[MemoryItem]]] = []
        if summary:
            rendered.append((f"resumo: {_redact(summary)}", None))
        for item in items:
            line = f"- {item.kind}: {_redact(item.key)} = {_redact(item.value)}"
            if item.tags:
                line += " | tags: " + ", ".join(_redact(tag) for tag in item.tags)
            rendered.append((line, item))

        header = "<memory>\n"
        footer = "</memory>"
        body_budget = max_chars - len(header) - len(footer) - 1
        if body_budget <= 0:
            return (header + "\n" + footer)[:max_chars]

        body_parts: list[str] = []
        body_len = 0
        used: list[MemoryItem] = []
        for line, item in rendered:
            separator = "" if not body_parts else "\n"
            candidate_len = len(separator) + len(line)
            if body_len + candidate_len > body_budget:
                remaining = body_budget - body_len - len(separator)
                if remaining >= 8:
                    truncated = _truncate(line, remaining)
                    if truncated:
                        body_parts.append(separator + truncated)
                        body_len += len(separator) + len(truncated)
                        if item is not None:
                            used.append(item)
                break
            body_parts.append(separator + line)
            body_len += candidate_len
            if item is not None:
                used.append(item)

        text = header + "".join(body_parts) + "\n" + footer
        if len(text) > max_chars:  # defensive; the budget math above is exact
            text = text[:max_chars]
        if used:
            self._mark_used(used)
        return text

    def _mark_used(self, items: list[MemoryItem]) -> None:
        now_dt = _epoch_to_dt(float(self._clock()))
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    for item in items:
                        cur.execute(
                            "UPDATE bot_memories SET last_used_at = %s "
                            "WHERE bot_slug = %s AND id = %s AND chat_key = %s",
                            (now_dt, self.bot_slug, item.id, item.chat_key),
                        )

    def list(self, chat: str | int, *, limit: int = 100) -> list[MemoryItem]:
        self._check_open()
        chat_key = _normalize_chat(chat)
        limit = max(1, min(self.max_items, int(limit)))
        now = float(self._clock())
        with _pool_conn(self.pool) as conn:
            with _cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_COLUMNS} FROM bot_memories WHERE bot_slug = %s "
                    "AND chat_key = %s "
                    "AND (expires_at IS NULL OR expires_at > %s) "
                    "ORDER BY updated_at DESC, id DESC LIMIT %s",
                    (self.bot_slug, chat_key, _epoch_to_dt(now), limit),
                )
                rows = cur.fetchall()
        return [self._row_to_item(row) for row in rows]

    # -- summaries --------------------------------------------------------- #
    def remember_summary(
        self,
        chat: str | int,
        summary: str,
        *,
        covers_until_id: Optional[int] = None,
        max_chars: int = 2000,
    ) -> int:
        self._check_open()
        chat_key = _normalize_chat(chat)
        limit = max(1, min(MAX_SUMMARY_CHARS, int(max_chars)))
        cleaned = _clean(summary, limit)
        cleaned = _clean(_redact(cleaned), limit)
        if not cleaned:
            raise ValueError("summary is required")
        covers = None if covers_until_id is None else max(0, int(covers_until_id))
        now = float(self._clock())
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    cur.execute(
                        "INSERT INTO bot_memory_summaries "
                        "(bot_slug, chat_key, summary, covers_until_id, created_at) "
                        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                        (self.bot_slug, chat_key, cleaned, covers, _epoch_to_dt(now)),
                    )
                    row = cur.fetchone()
                    if row is None:
                        raise RuntimeError("memory summary write failed")
                    summary_id = int(_row_get(row, "id", 0) or 0)
                    cur.execute(
                        "DELETE FROM bot_memory_summaries "
                        "WHERE bot_slug = %s AND chat_key = %s AND id NOT IN "
                        "(SELECT id FROM bot_memory_summaries "
                        "WHERE bot_slug = %s AND chat_key = %s "
                        "ORDER BY id DESC LIMIT %s)",
                        (self.bot_slug, chat_key, self.bot_slug, chat_key, MAX_SUMMARIES_PER_CHAT),
                    )
        return summary_id

    def latest_summary(self, chat: str | int) -> Optional[str]:
        self._check_open()
        chat_key = _normalize_chat(chat)
        with _pool_conn(self.pool) as conn:
            with _cursor(conn) as cur:
                cur.execute(
                    "SELECT summary FROM bot_memory_summaries "
                    "WHERE bot_slug = %s AND chat_key = %s "
                    "ORDER BY id DESC LIMIT %s",
                    (self.bot_slug, chat_key, 1),
                )
                row = cur.fetchone()
        if row is None:
            return None
        value = _clean(_row_get(row, "summary", 0), MAX_SUMMARY_CHARS)
        return value or None

    # -- maintenance ------------------------------------------------------- #
    def stats(self, chat: str | int) -> dict[str, int]:
        self._check_open()
        chat_key = _normalize_chat(chat)
        now_dt = _epoch_to_dt(float(self._clock()))
        with _pool_conn(self.pool) as conn:
            with _cursor(conn) as cur:
                cur.execute(
                    "SELECT COUNT(*) AS items, COUNT(DISTINCT kind) AS kinds "
                    "FROM bot_memories WHERE bot_slug = %s AND chat_key = %s "
                    "AND (expires_at IS NULL OR expires_at > %s)",
                    (self.bot_slug, chat_key, now_dt),
                )
                row = cur.fetchone()
                cur.execute(
                    "SELECT COUNT(*) AS total FROM bot_memories "
                    "WHERE bot_slug = %s AND chat_key = %s "
                    "AND expires_at IS NOT NULL AND expires_at <= %s",
                    (self.bot_slug, chat_key, now_dt),
                )
                expired = cur.fetchone()
                cur.execute(
                    "SELECT COUNT(*) AS total FROM bot_memory_summaries "
                    "WHERE bot_slug = %s AND chat_key = %s",
                    (self.bot_slug, chat_key),
                )
                summaries = cur.fetchone()
        return {
            "items": int(_row_get(row, "items", 0) or 0),
            "kinds": int(_row_get(row, "kinds", 1) or 0),
            "expired": int(_row_get(expired, "total", 0) or 0),
            "summaries": int(_row_get(summaries, "total", 0) or 0),
        }

    def prune(self) -> int:
        self._check_open()
        now = float(self._clock())
        removed = 0
        with _pool_conn(self.pool) as conn:
            with _tx(conn):
                with _cursor(conn) as cur:
                    cur.execute(
                        "DELETE FROM bot_memories WHERE bot_slug = %s "
                        "AND expires_at IS NOT NULL AND expires_at <= %s",
                        (self.bot_slug, _epoch_to_dt(now)),
                    )
                    removed += int(cur.rowcount or 0)
                    cur.execute(
                        "SELECT DISTINCT chat_key FROM bot_memories "
                        "WHERE bot_slug = %s",
                        (self.bot_slug,),
                    )
                    chats = [str(_row_get(r, "chat_key", 0)) for r in cur.fetchall()]
                    for chat_key in chats:
                        removed += self._prune_chat(cur, chat_key, now)
        return removed

    def _prune_chat(
        self,
        cur: Any,
        chat_key: str,
        now: float,
        *,
        keep_id: Optional[int] = None,
    ) -> int:
        cur.execute(
            "DELETE FROM bot_memories WHERE bot_slug = %s AND chat_key = %s "
            "AND expires_at IS NOT NULL AND expires_at <= %s",
            (self.bot_slug, chat_key, _epoch_to_dt(now)),
        )
        removed = int(cur.rowcount or 0)
        cur.execute(
            "SELECT id FROM bot_memories WHERE bot_slug = %s AND chat_key = %s "
            "ORDER BY updated_at DESC, id DESC",
            (self.bot_slug, chat_key),
        )
        ids = [int(_row_get(row, "id", 0) or 0) for row in cur.fetchall()]
        keep = ids[: self.max_items]
        if keep_id is not None and keep_id not in keep:
            if self.max_items > 1:
                keep = keep[: self.max_items - 1] + [keep_id]
            else:
                keep = [keep_id]
        keep_set = set(keep)
        drop = [item_id for item_id in ids if item_id not in keep_set]
        if drop:
            placeholders = ", ".join("%s" for _ in drop)
            cur.execute(
                "DELETE FROM bot_memories WHERE bot_slug = %s AND chat_key = %s "
                f"AND id IN ({placeholders})",
                (self.bot_slug, chat_key, *drop),
            )
            removed += int(cur.rowcount or 0)
        return removed


__all__ = ["PgMemoryStore", "SCHEMA_STATEMENTS"]
