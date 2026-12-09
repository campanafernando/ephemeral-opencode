"""Per-chat history in SQLite on the Railway volume.

Privacy choices:

* the chat id is hashed (SHA-256) before it is written, so the database never
  stores the raw group id;
* message bodies are never logged;
* retention is bounded both by count and by age; the context window is bounded
  by characters before it reaches the LLM.

The file lives under ``/data`` (volume).  The schema is intentionally tiny.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

DEFAULT_MAX_MESSAGES = 20
DEFAULT_TTL_SECONDS = 7 * 24 * 3600
DEFAULT_MAX_CONTENT_CHARS = 4000
DEFAULT_MAX_TOTAL_CHARS = 12000

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_key TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_chat_id ON messages(chat_key, id);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def chat_key(chat_id: str | int) -> str:
    """Stable pseudonymous key for one chat; never reversible in practice."""
    return hashlib.sha256(f"telegram-chat:{chat_id}".encode("utf-8")).hexdigest()[:40]


def _clean(value: object, limit: int) -> str:
    text = str(value or "").replace("\x00", "").strip()
    if limit > 0 and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


class HistoryStore:
    def __init__(
        self,
        path: str | Path,
        *,
        max_messages: int = DEFAULT_MAX_MESSAGES,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        max_content_chars: int = DEFAULT_MAX_CONTENT_CHARS,
        max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.max_messages = max(2, int(max_messages))
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.max_content_chars = max(64, int(max_content_chars))
        self.max_total_chars = max(256, int(max_total_chars))
        self._clock = clock
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._open()

    def __repr__(self) -> str:  # noqa: D105 - no history/chat id
        return (
            f"HistoryStore(path={str(self.path)!r}, max_messages={self.max_messages!r}, "
            f"ttl_seconds={self.ttl_seconds!r})"
        )

    __str__ = __repr__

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
        for suffix in ("", "-wal", "-shm"):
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
            raise RuntimeError("history store is closed")
        return self._conn

    # -- history --------------------------------------------------------- #
    def append_turn(self, chat: str | int, user_text: str, assistant_text: str) -> None:
        now = float(self._clock())
        key = chat_key(chat) if not _looks_hashed(chat) else str(chat)
        rows = (
            (key, "user", _clean(user_text, self.max_content_chars), now),
            (key, "assistant", _clean(assistant_text, self.max_content_chars), now),
        )
        with self._lock:
            conn = self._connection()
            with conn:
                conn.executemany(
                    "INSERT INTO messages (chat_key, role, content, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
                self._prune(conn, key, now)
            self._secure_files()

    def _prune(self, conn: sqlite3.Connection, key: str, now: float) -> None:
        cutoff = now - self.ttl_seconds
        conn.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
        row = conn.execute(
            "SELECT id FROM messages WHERE chat_key = ? ORDER BY id DESC LIMIT 1 OFFSET ?",
            (key, self.max_messages - 1),
        ).fetchone()
        if row is not None:
            conn.execute(
                "DELETE FROM messages WHERE chat_key = ? AND id < ?",
                (key, int(row["id"])),
            )

    def history(
        self,
        chat: str | int,
        *,
        budget_chars: Optional[int] = None,
    ) -> list[dict[str, str]]:
        key = chat_key(chat) if not _looks_hashed(chat) else str(chat)
        budget = self.max_total_chars if budget_chars is None else max(256, int(budget_chars))
        with self._lock:
            conn = self._connection()
            rows = conn.execute(
                "SELECT role, content FROM messages WHERE chat_key = ? "
                "AND created_at >= ? ORDER BY id DESC LIMIT ?",
                (key, float(self._clock()) - self.ttl_seconds, self.max_messages),
            ).fetchall()
        selected: list[dict[str, str]] = []
        used = 0
        for row in rows:  # newest first, so dropping the tail drops oldest
            content = str(row["content"] or "")
            if used + len(content) > budget and selected:
                break
            selected.append({"role": str(row["role"]), "content": content})
            used += len(content)
        selected.reverse()
        return selected

    def clear(self, chat: str | int) -> None:
        key = chat_key(chat) if not _looks_hashed(chat) else str(chat)
        with self._lock:
            conn = self._connection()
            with conn:
                conn.execute("DELETE FROM messages WHERE chat_key = ?", (key,))
            self._secure_files()

    # -- poll offset ----------------------------------------------------- #
    def get_offset(self) -> Optional[int]:
        with self._lock:
            row = self._connection().execute(
                "SELECT value FROM meta WHERE key = 'update_offset'"
            ).fetchone()
        if row is None:
            return None
        try:
            return int(row["value"])
        except (TypeError, ValueError):
            return None

    def set_offset(self, offset: int) -> None:
        with self._lock:
            conn = self._connection()
            with conn:
                conn.execute(
                    "INSERT INTO meta (key, value) VALUES ('update_offset', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(int(offset)),),
                )
            self._secure_files()

    def stats(self) -> dict[str, int]:
        with self._lock:
            row = self._connection().execute(
                "SELECT COUNT(*) AS messages, COUNT(DISTINCT chat_key) AS chats FROM messages"
            ).fetchone()
        return {"messages": int(row["messages"]), "chats": int(row["chats"])}


def _looks_hashed(chat: str | int) -> bool:
    """Accept the 40-char digest used internally (tests/handlers may pass it)."""
    value = str(chat)
    return len(value) == 40 and all(char in "0123456789abcdef" for char in value)


__all__ = [
    "DEFAULT_MAX_CONTENT_CHARS",
    "DEFAULT_MAX_MESSAGES",
    "DEFAULT_MAX_TOTAL_CHARS",
    "DEFAULT_TTL_SECONDS",
    "HistoryStore",
    "chat_key",
]
