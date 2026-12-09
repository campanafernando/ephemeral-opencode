"""Durable operator profile for Assistant applications.

Unlike :mod:`memory`, this store is **allowed** to contain the operator's own
contact data (name, e-mail, phone, LinkedIn, CPF, ZIP, address, salary).  It
exists because those values must survive restarts and must be reused by every
LinkedIn Easy Apply and external ATS form instead of being asked again.

Security rules:
* the SQLite file lives on the private ``/data`` volume, mode ``0600``;
* values are never logged, never included in ``repr`` and never injected into
  an LLM prompt;
* only the authenticated bot process reads it; the internal ATS API receives
  the profile over the private Railway network and never persists/logs it;
* keys are bounded/normalized; values are bounded and control characters are
  stripped.

The table is created with ``IF NOT EXISTS`` so it can share the existing
``telegram-bot.sqlite3`` database.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable, Mapping, Optional

MAX_KEY_CHARS = 64
MAX_VALUE_CHARS = 2000

#: Canonical profile fields the bot/ATS adapters understand.
PROFILE_FIELDS: tuple[str, ...] = (
    "full_name",
    "first_name",
    "last_name",
    "email",
    "phone",
    "linkedin",
    "github",
    "website",
    "headline",
    "cpf",
    "postal_code",
    "address",
    "city",
    "state",
    "country",
    "salary_expectation",
    "notice_period",
)

#: Human labels/aliases accepted by ``/profile set``.
_ALIASES: dict[str, str] = {}
for _field in PROFILE_FIELDS:
    _ALIASES[_field] = _field
    _ALIASES[_field.replace("_", " ")] = _field

_ALIASES.update(
    {
        "nome": "full_name",
        "nome completo": "full_name",
        "name": "full_name",
        "your full name": "full_name",
        "primeiro nome": "first_name",
        "first name": "first_name",
        "sobrenome": "last_name",
        "surname": "last_name",
        "last name": "last_name",
        "e mail": "email",
        "e-mail": "email",
        "your best email": "email",
        "telefone": "phone",
        "celular": "phone",
        "cell phone": "phone",
        "cell phone with area code": "phone",
        "whatsapp": "phone",
        "linkedin url": "linkedin",
        "linkedinusername": "linkedin",
        "github url": "github",
        "site": "website",
        "portfolio": "website",
        "documento": "cpf",
        "document": "cpf",
        "cep": "postal_code",
        "zip": "postal_code",
        "zip code": "postal_code",
        "endereco": "address",
        "address-display": "address",
        "cidade": "city",
        "estado": "state",
        "pais": "country",
        "salary": "salary_expectation",
        "salary expectation": "salary_expectation",
        "salario": "salary_expectation",
        "pretensao": "salary_expectation",
        "pretensao salarial": "salary_expectation",
        "notice": "notice_period",
        "aviso previo": "notice_period",
    }
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS operator_profile (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _fold(text: object) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def normalize_key(key: object) -> str:
    folded = _fold(key).strip()
    folded = re.sub(r"[^a-z0-9]+", " ", folded).strip()
    if not folded:
        raise ValueError("profile key is required")
    alias = _ALIASES.get(folded)
    if alias:
        return alias
    return re.sub(r"\s+", "_", folded)[:MAX_KEY_CHARS].strip("_")


def _clean_value(value: object) -> str:
    text = unicodedata.normalize("NFC", str(value or ""))
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    text = " ".join(text.split())
    return text[:MAX_VALUE_CHARS]


class ProfileStore:
    """One durable operator profile, safe to read from application flows."""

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

    def __repr__(self) -> str:  # noqa: D105 - never print values
        return f"ProfileStore(path={str(self.path)!r})"

    __str__ = __repr__

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA)
        conn.commit()
        try:
            os.chmod(self.path, 0o600)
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

    # -- reads ------------------------------------------------------------- #
    def get_all(self) -> dict[str, str]:
        with self._lock:
            rows = self._connection().execute(
                "SELECT key, value FROM operator_profile ORDER BY key"
            ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def get(self, key: object) -> str:
        normalized = normalize_key(key)
        with self._lock:
            row = self._connection().execute(
                "SELECT value FROM operator_profile WHERE key = ?",
                (normalized,),
            ).fetchone()
        return str(row["value"]) if row is not None else ""

    def status(self) -> dict[str, bool]:
        values = self.get_all()
        return {field: bool(values.get(field, "").strip()) for field in PROFILE_FIELDS}

    def masked(self) -> dict[str, str]:
        """Return safe hints for ``/profile`` (never full PII)."""

        values = self.get_all()
        hints: dict[str, str] = {}
        for field in PROFILE_FIELDS:
            value = values.get(field, "").strip()
            if not value:
                continue
            if field == "email" and "@" in value:
                local, _, domain = value.partition("@")
                hints[field] = f"{local[:1]}***@{domain}"
            elif field in {"phone", "cpf", "postal_code"}:
                digits = re.sub(r"\D", "", value)
                hints[field] = f"***{digits[-2:]}" if digits else "definido"
            elif field == "full_name":
                parts = value.split()
                hints[field] = f"{parts[0]} ***" if parts else "definido"
            else:
                hints[field] = "definido"
        return hints

    # -- writes ------------------------------------------------------------ #
    def set(self, key: object, value: object) -> None:
        self.set_many({str(key): value})

    def set_many(self, values: Mapping[str, object]) -> None:
        if not isinstance(values, Mapping):
            raise TypeError("profile values must be a mapping")
        now = float(self._clock())
        prepared: list[tuple[str, str, float]] = []
        for raw_key, raw_value in values.items():
            key = normalize_key(raw_key)
            value = _clean_value(raw_value)
            if not value:
                continue
            prepared.append((key, value, now))
        if not prepared:
            return
        with self._lock:
            conn = self._connection()
            with conn:
                conn.executemany(
                    "INSERT INTO operator_profile (key, value, updated_at) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET "
                    "value = excluded.value, updated_at = excluded.updated_at",
                    prepared,
                )

    def delete(self, key: object) -> int:
        normalized = normalize_key(key)
        with self._lock:
            conn = self._connection()
            with conn:
                cursor = conn.execute(
                    "DELETE FROM operator_profile WHERE key = ?", (normalized,)
                )
            return int(cursor.rowcount or 0)

    def clear(self) -> None:
        with self._lock:
            conn = self._connection()
            with conn:
                conn.execute("DELETE FROM operator_profile")


__all__ = [
    "MAX_KEY_CHARS",
    "MAX_VALUE_CHARS",
    "PROFILE_FIELDS",
    "ProfileStore",
    "normalize_key",
]
