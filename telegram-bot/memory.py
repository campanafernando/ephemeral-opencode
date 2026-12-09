"""Durable per-chat memory for Assistant.

The SQLite file lives on the same volume as the short history
(``/data/telegram-bot.sqlite3``).  This module deliberately keeps the design
deterministic and offline:

* the raw chat id is hashed with :func:`store.chat_key` before it is written;
* retrieval is token based (no embeddings, no network calls);
* secrets and obvious personal data are rejected before a write and redacted
  again when text is rendered into a prompt;
* all values are bounded, both per field and per chat.

The table is created with ``IF NOT EXISTS`` so the store can share a database
with :class:`store.HistoryStore`.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from store import chat_key

KINDS = frozenset(
    {"fact", "preference", "decision", "project", "session", "task", "note"}
)

MAX_KEY_CHARS = 120
MAX_VALUE_CHARS = 2000
MAX_TAG_CHARS = 48
MAX_TAGS = 8
MAX_SOURCE_CHARS = 40
MAX_SUMMARY_CHARS = 8000
MAX_SUMMARIES_PER_CHAT = 20
MAX_CANDIDATES = 8
MAX_CANDIDATE_VALUE_CHARS = 500

DEFAULT_CONFIDENCE = 0.8

_KIND_ALIASES = {
    "fato": "fact",
    "preferencia": "preference",
    "decisao": "decision",
    "projeto": "project",
    "sessao": "session",
    "tarefa": "task",
    "nota": "note",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (
        kind IN ('fact', 'preference', 'decision', 'project', 'session', 'task', 'note')
    ),
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'user',
    confidence REAL NOT NULL DEFAULT 0.8,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL,
    last_used_at REAL,
    UNIQUE (chat_key, kind, key)
);
CREATE INDEX IF NOT EXISTS idx_memories_chat_updated
    ON memories(chat_key, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_memories_chat_kind
    ON memories(chat_key, kind);
CREATE INDEX IF NOT EXISTS idx_memories_expires
    ON memories(expires_at);
CREATE TABLE IF NOT EXISTS memory_summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_key TEXT NOT NULL,
    summary TEXT NOT NULL,
    covers_until_id INTEGER,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_summaries_chat
    ON memory_summaries(chat_key, id DESC);
"""


@dataclass(frozen=True)
class MemoryItem:
    """One durable memory row.  ``value`` is hidden from ``repr`` on purpose."""

    id: int
    chat_key: str
    kind: str
    key: str
    value: str = field(repr=False)
    tags: tuple[str, ...] = ()
    source: str = "user"
    confidence: float = DEFAULT_CONFIDENCE
    created_at: float = 0.0
    updated_at: float = 0.0
    expires_at: Optional[float] = None
    last_used_at: Optional[float] = None


# -- text normalisation ---------------------------------------------------- #

_SPACE_RE = re.compile(r"\s+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "com",
        "da",
        "das",
        "de",
        "do",
        "dos",
        "e",
        "em",
        "eu",
        "is",
        "it",
        "my",
        "na",
        "nas",
        "no",
        "nos",
        "o",
        "of",
        "os",
        "para",
        "que",
        "the",
        "to",
        "um",
        "uma",
    }
)

_SECRET_LABELS = (
    r"(?:api[\s_-]*key|access[\s_-]*key|private[\s_-]*key|"
    r"token|secret|senha|password|passwd|credencial|credential|"
    r"authorization|chave)"
)
_SECRET_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "access_key",
        "private_key",
        "secret",
        "senha",
        "chave",
        "chave_api",
        "password",
        "passwd",
        "token",
        "credencial",
        "credential",
        "authorization",
    }
)
_PII_KEY_NAMES = frozenset(
    {
        "email",
        "e_mail",
        "telefone",
        "phone",
        "celular",
        "whatsapp",
        "cpf",
        "documento",
        "contato",
    }
)

_SECRET_LINE_RE = re.compile(
    rf"\b{_SECRET_LABELS}\b\s*(?:[:=]|->)[^\n]*",
    re.IGNORECASE,
)
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
    re.compile(
        rf"\b{_SECRET_LABELS}\b\s*(?:[:=]|->)\s*\S+",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:senha|password|passwd)\b\s*(?:é|e|is)\s+\S+",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:token|secret|api[\s_-]*key|chave|credencial|credential)\b"
        r"\s*(?:é|e|is)\s+"
        r"(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{6,}",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:telefone|phone|celular|whatsapp|tel)\b"
        r"\s*(?:[:=]|é|e|is)?\s*\+?[\d(][\d\s().-]{6,}\d",
        re.IGNORECASE,
    ),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"),
)

_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)
_CPF_RE = re.compile(r"(?<!\d)\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?!\d)")
# Require the usual ``98765-4321`` shape so plain ids/numbers are not flagged.
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?55[\s-]?)?(?:\(?\d{2}\)?[\s-]?)?9?\d{4}-\d{4}(?!\d)"
)


def _strip_control(text: str) -> str:
    return "".join(
        char
        for char in text
        if char in "\n\t" or not unicodedata.category(char).startswith("C")
    )


def _clean(value: object, limit: int) -> str:
    text = unicodedata.normalize("NFC", str(value or ""))
    text = _strip_control(text)
    text = _SPACE_RE.sub(" ", text).strip()
    if limit > 0 and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _truncate(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[: limit - 1].rstrip() + "…"


def _fold(text: object) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    without_marks = "".join(
        char for char in decomposed if not unicodedata.combining(char)
    )
    return without_marks.casefold()


def _tokens(text: object) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", _fold(text)))


def _normalize_kind(kind: object) -> str:
    value = _fold(_clean(kind, 40)).replace(" ", "_").replace("-", "_")
    value = _KIND_ALIASES.get(value, value)
    if value not in KINDS:
        raise ValueError("invalid memory kind")
    return value


def _normalize_key(key: object) -> str:
    # Fold before enforcing the length cap.  NFKD expands characters such as
    # the ellipsis inserted by ``_clean`` into three ASCII dots, so truncating
    # first can produce a key longer than MAX_KEY_CHARS and make two distinct
    # long question keys collide on the same prefix.  Overlong folded keys get
    # a deterministic digest suffix instead.
    value = _fold(_clean(key, 0))
    value = _SPACE_RE.sub("_", value).strip("_")
    if not value:
        raise ValueError("memory key is required")
    if len(value) > MAX_KEY_CHARS:
        digest = hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]
        head = value[: MAX_KEY_CHARS - len(digest) - 1].rstrip("_")
        value = f"{head}_{digest}" if head else digest
    return value


def _normalize_tags(tags: object) -> tuple[str, ...]:
    if tags is None:
        return ()
    if isinstance(tags, str):
        raw: Iterable[object] = tags.split(",")
    elif isinstance(tags, (list, tuple, set, frozenset)):
        raw = tags
    else:
        raw = (tags,)
    cleaned: list[str] = []
    seen: set[str] = set()
    for tag in raw:
        text = _clean(tag, MAX_TAG_CHARS)
        if not text:
            continue
        folded = _fold(text)
        if folded in seen:
            continue
        seen.add(folded)
        cleaned.append(text)
        if len(cleaned) >= MAX_TAGS:
            break
    return tuple(cleaned)


def _normalize_chat(chat: str | int) -> str:
    value = str(chat or "").strip()
    if not value:
        raise ValueError("chat is required")
    if _looks_hashed(value):
        return value.lower()
    return chat_key(value)


def _looks_hashed(chat: str | int) -> bool:
    value = str(chat)
    return len(value) == 40 and all(char in "0123456789abcdef" for char in value)


def _clamp_confidence(confidence: object) -> float:
    try:
        value = float(confidence)
    except (TypeError, ValueError):
        return DEFAULT_CONFIDENCE
    if not math.isfinite(value):
        return DEFAULT_CONFIDENCE
    return min(1.0, max(0.0, value))


def _is_sensitive(text: object) -> bool:
    value = str(text or "")
    if any(pattern.search(value) for pattern in _SECRET_PATTERNS):
        return True
    if _EMAIL_RE.search(value):
        return True
    if _CPF_RE.search(value):
        return True
    if _PHONE_RE.search(value):
        return True
    return False


def _redact(text: object) -> str:
    value = str(text or "")
    value = _SECRET_LINE_RE.sub("[redacted]", value)
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub("[redacted]", value)
    value = _EMAIL_RE.sub("[email]", value)
    value = _CPF_RE.sub("[cpf]", value)
    value = _PHONE_RE.sub("[telefone]", value)
    return value


def _reject_sensitive() -> ValueError:
    return ValueError("memory contains a secret or personal data and was rejected")


def _tags_to_json(tags: tuple[str, ...]) -> str:
    return json.dumps(list(tags), ensure_ascii=False, separators=(",", ":"))


def _tags_from_json(raw: object) -> tuple[str, ...]:
    try:
        decoded = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return ()
    if not isinstance(decoded, list):
        return ()
    return tuple(str(item) for item in decoded if str(item))


class MemoryStore:
    """Bounded durable memory keyed by pseudonymous chat hash."""

    def __init__(
        self,
        path: str | Path,
        *,
        max_items: int = 500,
        default_ttl_seconds: Optional[int] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.max_items = max(1, int(max_items))
        self.default_ttl_seconds = (
            None if default_ttl_seconds is None else max(1, int(default_ttl_seconds))
        )
        self._clock = clock
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._open()

    def __repr__(self) -> str:  # noqa: D105 - no chat ids or values
        return (
            f"MemoryStore(path={str(self.path)!r}, max_items={self.max_items!r}, "
            f"ttl={self.default_ttl_seconds!r})"
        )

    __str__ = __repr__

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        conn = sqlite3.connect(str(self.path), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
        except sqlite3.DatabaseError:
            pass
        conn.executescript(SCHEMA)
        conn.commit()
        self._conn = conn
        self._secure_files()

    def _secure_files(self) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                candidate = Path(f"{self.path}{suffix}")
                if candidate.exists():
                    os.chmod(candidate, 0o600)
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("memory store is closed")
        return self._conn

    # -- reads ----------------------------------------------------------- #
    def _row_to_item(self, row: sqlite3.Row) -> MemoryItem:
        return MemoryItem(
            id=int(row["id"]),
            chat_key=str(row["chat_key"]),
            kind=str(row["kind"]),
            key=str(row["key"]),
            value=str(row["value"]),
            tags=_tags_from_json(row["tags"]),
            source=str(row["source"]),
            confidence=float(row["confidence"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            expires_at=(
                None if row["expires_at"] is None else float(row["expires_at"])
            ),
            last_used_at=(
                None if row["last_used_at"] is None else float(row["last_used_at"])
            ),
        )

    def _fetch(
        self, conn: sqlite3.Connection, chat_key: str, kind: str, key: str
    ) -> Optional[sqlite3.Row]:
        return conn.execute(
            "SELECT * FROM memories WHERE chat_key = ? AND kind = ? AND key = ?",
            (chat_key, kind, key),
        ).fetchone()

    # -- writes ---------------------------------------------------------- #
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
        tags_json = _tags_to_json(normalized_tags)

        with self._lock:
            conn = self._connection()
            with conn:
                conn.execute(
                    "INSERT INTO memories "
                    "(chat_key, kind, key, value, tags, source, confidence, "
                    " created_at, updated_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(chat_key, kind, key) DO UPDATE SET "
                    "value = excluded.value, "
                    "tags = excluded.tags, "
                    "source = excluded.source, "
                    "confidence = excluded.confidence, "
                    "updated_at = excluded.updated_at, "
                    "expires_at = excluded.expires_at",
                    (
                        chat_key,
                        normalized_kind,
                        normalized_key,
                        normalized_value,
                        tags_json,
                        normalized_source,
                        normalized_confidence,
                        now,
                        now,
                        expires_at,
                    ),
                )
                row = self._fetch(conn, chat_key, normalized_kind, normalized_key)
                if row is None:  # defensive: should be impossible
                    raise RuntimeError("memory write failed")
                self._prune_chat(
                    conn, chat_key, now, keep_id=int(row["id"])
                )
                row = self._fetch(conn, chat_key, normalized_kind, normalized_key)
            self._secure_files()
        if row is None:
            raise RuntimeError("memory write failed")
        return self._row_to_item(row)

    def forget(
        self,
        chat: str | int,
        *,
        id: Optional[int] = None,
        key: Optional[str] = None,
        kind: Optional[str] = None,
    ) -> int:
        if id is None and key is None and kind is None:
            raise ValueError("forget requires id, key or kind")
        chat_key = _normalize_chat(chat)
        clauses = ["chat_key = ?"]
        params: list[object] = [chat_key]
        if id is not None:
            clauses.append("id = ?")
            params.append(int(id))
        if key is not None:
            clauses.append("key = ?")
            params.append(_normalize_key(key))
        if kind is not None:
            clauses.append("kind = ?")
            params.append(_normalize_kind(kind))
        with self._lock:
            conn = self._connection()
            with conn:
                cursor = conn.execute(
                    f"DELETE FROM memories WHERE {' AND '.join(clauses)}",
                    tuple(params),
                )
                removed = int(cursor.rowcount)
            self._secure_files()
        return removed

    # -- retrieval ------------------------------------------------------- #
    def search(
        self,
        chat: str | int,
        query: str,
        *,
        limit: int = 8,
        kinds: Optional[Iterable[str] | str] = None,
    ) -> list[MemoryItem]:
        chat_key = _normalize_chat(chat)
        limit = max(1, min(self.max_items, int(limit)))
        normalized_kinds = _normalize_kinds(kinds)
        now = float(self._clock())
        clauses = ["chat_key = ?", "(expires_at IS NULL OR expires_at > ?)"]
        params: list[object] = [chat_key, now]
        if normalized_kinds:
            placeholders = ", ".join("?" for _ in normalized_kinds)
            clauses.append(f"kind IN ({placeholders})")
            params.extend(normalized_kinds)
        with self._lock:
            rows = self._connection().execute(
                "SELECT * FROM memories WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, id DESC",
                tuple(params),
            ).fetchall()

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
        now = float(self._clock())
        with self._lock:
            conn = self._connection()
            with conn:
                conn.executemany(
                    "UPDATE memories SET last_used_at = ? "
                    "WHERE id = ? AND chat_key = ?",
                    [(now, item.id, item.chat_key) for item in items],
                )
            self._secure_files()

    def list(self, chat: str | int, *, limit: int = 100) -> list[MemoryItem]:
        chat_key = _normalize_chat(chat)
        limit = max(1, min(self.max_items, int(limit)))
        now = float(self._clock())
        with self._lock:
            rows = self._connection().execute(
                "SELECT * FROM memories WHERE chat_key = ? "
                "AND (expires_at IS NULL OR expires_at > ?) "
                "ORDER BY updated_at DESC, id DESC LIMIT ?",
                (chat_key, now, limit),
            ).fetchall()
        return [self._row_to_item(row) for row in rows]

    # -- summaries ------------------------------------------------------- #
    def remember_summary(
        self,
        chat: str | int,
        summary: str,
        *,
        covers_until_id: Optional[int] = None,
        max_chars: int = 2000,
    ) -> int:
        chat_key = _normalize_chat(chat)
        limit = max(1, min(MAX_SUMMARY_CHARS, int(max_chars)))
        cleaned = _clean(summary, limit)
        cleaned = _clean(_redact(cleaned), limit)
        if not cleaned:
            raise ValueError("summary is required")
        covers = None if covers_until_id is None else max(0, int(covers_until_id))
        now = float(self._clock())
        with self._lock:
            conn = self._connection()
            with conn:
                cursor = conn.execute(
                    "INSERT INTO memory_summaries "
                    "(chat_key, summary, covers_until_id, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (chat_key, cleaned, covers, now),
                )
                summary_id = int(cursor.lastrowid)
                conn.execute(
                    "DELETE FROM memory_summaries WHERE chat_key = ? AND id NOT IN "
                    "(SELECT id FROM memory_summaries WHERE chat_key = ? "
                    " ORDER BY id DESC LIMIT ?)",
                    (chat_key, chat_key, MAX_SUMMARIES_PER_CHAT),
                )
            self._secure_files()
        return summary_id

    def latest_summary(self, chat: str | int) -> Optional[str]:
        chat_key = _normalize_chat(chat)
        with self._lock:
            row = self._connection().execute(
                "SELECT summary FROM memory_summaries WHERE chat_key = ? "
                "ORDER BY id DESC LIMIT 1",
                (chat_key,),
            ).fetchone()
        if row is None:
            return None
        value = _clean(row["summary"], MAX_SUMMARY_CHARS)
        return value or None

    # -- maintenance ----------------------------------------------------- #
    def stats(self, chat: str | int) -> dict[str, int]:
        chat_key = _normalize_chat(chat)
        now = float(self._clock())
        with self._lock:
            conn = self._connection()
            row = conn.execute(
                "SELECT COUNT(*) AS items, COUNT(DISTINCT kind) AS kinds "
                "FROM memories WHERE chat_key = ? "
                "AND (expires_at IS NULL OR expires_at > ?)",
                (chat_key, now),
            ).fetchone()
            expired = conn.execute(
                "SELECT COUNT(*) AS total FROM memories WHERE chat_key = ? "
                "AND expires_at IS NOT NULL AND expires_at <= ?",
                (chat_key, now),
            ).fetchone()
            summaries = conn.execute(
                "SELECT COUNT(*) AS total FROM memory_summaries WHERE chat_key = ?",
                (chat_key,),
            ).fetchone()
        return {
            "items": int(row["items"]),
            "kinds": int(row["kinds"]),
            "expired": int(expired["total"]),
            "summaries": int(summaries["total"]),
        }

    def prune(self) -> int:
        now = float(self._clock())
        removed = 0
        with self._lock:
            conn = self._connection()
            with conn:
                removed += int(
                    conn.execute(
                        "DELETE FROM memories WHERE expires_at IS NOT NULL "
                        "AND expires_at <= ?",
                        (now,),
                    ).rowcount
                )
                chats = [
                    str(row["chat_key"])
                    for row in conn.execute(
                        "SELECT DISTINCT chat_key FROM memories"
                    ).fetchall()
                ]
                for chat_key in chats:
                    removed += self._prune_chat(conn, chat_key, now)
            self._secure_files()
        return removed

    def _prune_chat(
        self,
        conn: sqlite3.Connection,
        chat_key: str,
        now: float,
        *,
        keep_id: Optional[int] = None,
    ) -> int:
        removed = int(
            conn.execute(
                "DELETE FROM memories WHERE chat_key = ? AND expires_at IS NOT NULL "
                "AND expires_at <= ?",
                (chat_key, now),
            ).rowcount
        )
        rows = conn.execute(
            "SELECT id FROM memories WHERE chat_key = ? "
            "ORDER BY updated_at DESC, id DESC",
            (chat_key,),
        ).fetchall()
        ids = [int(row["id"]) for row in rows]
        keep = ids[: self.max_items]
        if keep_id is not None and keep_id not in keep:
            if self.max_items > 1:
                keep = keep[: self.max_items - 1] + [keep_id]
            else:
                keep = [keep_id]
        keep_set = set(keep)
        drop = [item_id for item_id in ids if item_id not in keep_set]
        if drop:
            placeholders = ", ".join("?" for _ in drop)
            removed += int(
                conn.execute(
                    f"DELETE FROM memories WHERE id IN ({placeholders})",
                    tuple(drop),
                ).rowcount
            )
        return removed


def _normalize_kinds(kinds: Optional[Iterable[str] | str]) -> tuple[str, ...]:
    if kinds is None:
        return ()
    if isinstance(kinds, str):
        raw: Iterable[object] = (kinds,)
    else:
        raw = kinds
    normalized: list[str] = []
    for kind in raw:
        value = _normalize_kind(kind)
        if value not in normalized:
            normalized.append(value)
    return tuple(normalized)


def _score_item(item: MemoryItem, query_tokens: tuple[str, ...]) -> int:
    if not query_tokens:
        return 0
    key_tokens = set(_tokens(item.key))
    value_tokens = set(_tokens(item.value))
    tag_tokens = set(_tokens(" ".join(item.tags)))
    score = 0
    for token in query_tokens:
        if token in key_tokens:
            score += 4
        elif len(token) >= 4 and any(tag.startswith(token) for tag in key_tokens):
            score += 2
        if token in tag_tokens:
            score += 3
        elif len(token) >= 4 and any(tag.startswith(token) for tag in tag_tokens):
            score += 1
        if token in value_tokens:
            score += 1
        elif len(token) >= 4 and any(word.startswith(token) for word in value_tokens):
            score += 1
    return score


# -- deterministic extraction --------------------------------------------- #

_EXTRACTION_RULES: tuple[
    tuple[str, str, tuple[str, ...], float, re.Pattern[str]], ...
] = (
    (
        "note",
        "lembrete",
        ("lembrete",),
        0.8,
        re.compile(
            r"(?i)\b(?:lembre(?:-se)?|lembra(?:-se)?|memoriz[ea]|remember)"
            r"\s*(?:que\s+|that\s+|:\s*)?"
        ),
    ),
    (
        "decision",
        "decisao",
        ("decisao",),
        0.9,
        re.compile(r"(?i)\b(?:decidimos|we\s+decided)\s+(?:que\s+|that\s+)?"),
    ),
    (
        "decision",
        "regra",
        ("regra",),
        0.9,
        re.compile(r"(?i)\b(?:regra|rule)\s*:\s*"),
    ),
    (
        "preference",
        "preferencia",
        ("preferencia",),
        0.85,
        re.compile(r"(?i)\b(?:eu\s+)?(?:prefiro|i\s+prefer)\s+"),
    ),
    (
        "project",
        "projeto",
        ("projeto",),
        0.85,
        re.compile(
            r"(?i)\b(?:meu\s+projeto|my\s+project)\s*"
            r"(?:[eé]|is|se\s+chama|:)?\s*(?:o\s+|a\s+|the\s+)?"
        ),
    ),
)

_EXPLICIT_RE = re.compile(
    r"(?<![A-Za-z0-9_./?&=:|+-])"
    r"([A-Za-z][A-Za-z0-9_.-]{0,39})"
    r"\s*=\s*"
    r"(\"[^\"\n]{1,200}\"|'[^'\n]{1,200}'|[^\s,;]{1,200})"
)

_SENTENCE_END_RE = re.compile(r"(?:[.!?](?=\s|$))|[\n;]")


def _sentence_tail(text: str, start: int, limit: int = 300) -> str:
    chunk = text[start : start + limit]
    match = _SENTENCE_END_RE.search(chunk)
    if match:
        chunk = chunk[: match.start()]
    return chunk.strip(" \t,:-")


def _candidate_key(prefix: str, value: str) -> str:
    words = [
        token for token in _tokens(value) if token not in _STOPWORDS
    ][:4]
    slug = "_".join(words)[:60].strip("_")
    key = f"{prefix}_{slug}" if slug else prefix
    return key[:MAX_KEY_CHARS].strip("_") or prefix


def _candidate(
    kind: str,
    key: str,
    value: str,
    tags: tuple[str, ...],
    confidence: float,
) -> Optional[dict[str, object]]:
    clean_key = _clean(key, MAX_KEY_CHARS)
    clean_value = _clean(value, MAX_CANDIDATE_VALUE_CHARS)
    if len(clean_key) < 1 or len(clean_value) < 2:
        return None
    folded_key = _fold(clean_key).replace(" ", "_")
    if folded_key in _SECRET_KEY_NAMES or folded_key in _PII_KEY_NAMES:
        return None
    if _is_sensitive(clean_key) or _is_sensitive(clean_value):
        return None
    if _normalize_kind(kind) not in KINDS:  # defensive
        return None
    return {
        "kind": _normalize_kind(kind),
        "key": clean_key,
        "value": clean_value,
        "tags": tags,
        "confidence": float(confidence),
    }


def extract_memory_candidates(text: str) -> list[dict[str, object]]:
    """Extract explicit memory candidates without inventing content.

    The function is intentionally conservative and deterministic.  It only
    returns statements introduced by explicit markers (PT-BR/EN) or
    ``key=value`` pairs, caps the number/size of candidates and drops anything
    that looks like a secret or personal data.
    """
    source = _strip_control(str(text or ""))
    if not source.strip():
        return []

    events: list[tuple[int, dict[str, object]]] = []
    for kind, prefix, tags, confidence, pattern in _EXTRACTION_RULES:
        for match in pattern.finditer(source):
            value = _sentence_tail(source, match.end())
            candidate = _candidate(
                kind,
                _candidate_key(prefix, value),
                value,
                tags,
                confidence,
            )
            if candidate is not None:
                events.append((match.start(), candidate))

    for match in _EXPLICIT_RE.finditer(source):
        raw_key = match.group(1)
        raw_value = match.group(2).strip()
        if len(raw_value) >= 2 and raw_value[0] == raw_value[-1] and raw_value[0] in "\"'":
            raw_value = raw_value[1:-1]
        candidate = _candidate(
            "fact",
            _normalize_key(raw_key),
            raw_value,
            ("explicit",),
            0.95,
        )
        if candidate is not None:
            events.append((match.start(), candidate))

    events.sort(key=lambda entry: entry[0])
    seen: set[tuple[str, str, str]] = set()
    results: list[dict[str, object]] = []
    for _position, candidate in events:
        fingerprint = (
            str(candidate["kind"]),
            str(candidate["key"]),
            _fold(candidate["value"]),
        )
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        results.append(candidate)
        if len(results) >= MAX_CANDIDATES:
            break
    return results


__all__ = [
    "DEFAULT_CONFIDENCE",
    "KINDS",
    "MAX_CANDIDATES",
    "MAX_KEY_CHARS",
    "MAX_TAG_CHARS",
    "MAX_TAGS",
    "MAX_VALUE_CHARS",
    "MemoryItem",
    "MemoryStore",
    "chat_key",
    "extract_memory_candidates",
]
