"""Scoped, single-use approvals with audit (P0).

An approval proves that a human (or an authorised actor) accepted one specific
execute action for one specific scope/project/session, for a short TTL.
Security properties:

* the raw nonce is returned **only** by :meth:`ApprovalStore.request`; the
  store persists just its SHA-256 hash;
* consuming verifies status, expiry, nonce (``compare_digest``), scope,
  project and session, then marks the record ``used`` in the same transaction;
* every transition is appended to an audit log that never contains the nonce;
* storage defaults to memory; an optional stdlib SQLite database is created
  with restrictive permissions when a path is configured;
* all operations are guarded by an ``RLock`` and SQLite writes run in
  transactions.

P0 does not send nonces anywhere.  A bridge/panel would deliver the approval
id to a human and accept the nonce over an authenticated channel (P1).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

from .bridges.base import normalize_scope
from .config import GatewayConfig
from .errors import ApprovalExpired, ApprovalInvalid, ApprovalScopeMismatch, ApprovalUsed
from .models import Approval, ApprovalGrant, AuditEntry
from .redact import redact
from .timeutil import is_expired, to_iso, utcnow

#: Every approval status understood by the store.
APPROVAL_STATUSES: frozenset[str] = frozenset({"pending", "approved", "denied", "expired", "used"})

_DEFAULT_TTL_SECONDS = 300
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_APPROVAL_COLUMNS = (
    "id",
    "scope",
    "status",
    "requested_by",
    "requested_at",
    "expires_at",
    "nonce_hash",
    "project_id",
    "session_id",
    "reason",
    "approved_by",
    "approved_at",
    "used_at",
)

_AUDIT_COLUMNS = (
    "id",
    "timestamp",
    "action",
    "actor",
    "outcome",
    "scope",
    "project_id",
    "session_id",
    "approval_id",
    "detail",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    nonce_hash TEXT NOT NULL,
    project_id TEXT,
    session_id TEXT,
    reason TEXT NOT NULL DEFAULT '',
    approved_by TEXT,
    approved_at TEXT,
    used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status);
CREATE TABLE IF NOT EXISTS audit (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    outcome TEXT NOT NULL,
    scope TEXT,
    project_id TEXT,
    session_id TEXT,
    approval_id TEXT,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_approval ON audit(approval_id);
"""


def _clean_text(value: object, limit: int = 500) -> str:
    """Redacted, control-character-free, length-bounded text."""

    if value is None:
        return ""
    text = _CONTROL_CHARS.sub("", redact(str(value))).strip()
    return text[: max(1, limit)]


def _clean_id(value: object, limit: int = 200) -> str | None:
    text = _clean_text(value, limit)
    return text or None


def _hash_nonce(nonce: str) -> str:
    return hashlib.sha256(nonce.encode("utf-8")).hexdigest()


def _new_id(prefix: str) -> str:
    return f"{prefix}{secrets.token_hex(12)}"


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class ApprovalStore:
    """In-memory or SQLite-backed approval store.

    Args:
        config: optional :class:`gateway.config.GatewayConfig`; supplies the
            default TTL and approval DB path.
        db_path: explicit SQLite path (string or :class:`~pathlib.Path`).
            ``":memory:"`` uses a private SQLite database.  ``None`` falls back
            to ``config.approval_db_path`` and then to pure in-memory storage.
        clock: injectable UTC clock used for TTL tests and deterministic audit.
        ttl_seconds: override the default approval TTL.  The effective value is
            always at least 1 second.
        token_factory: injectable nonce factory (defaults to
            ``secrets.token_urlsafe(32)``).  Only its SHA-256 hash is stored.
    """

    def __init__(
        self,
        config: GatewayConfig | None = None,
        *,
        db_path: str | Path | None = None,
        clock: Callable[[], datetime] = utcnow,
        ttl_seconds: int | None = None,
        token_factory: Callable[[], str] | None = None,
    ) -> None:
        self._config = config
        self._clock = clock
        configured_path = db_path if db_path is not None else (config.approval_db_path if config else None)
        configured_ttl = ttl_seconds if ttl_seconds is not None else (config.approval_ttl_seconds if config else _DEFAULT_TTL_SECONDS)
        self._ttl_seconds = max(1, int(configured_ttl))
        self._token_factory = token_factory or (lambda: secrets.token_urlsafe(32))

        self._lock = threading.RLock()
        self._approvals: dict[str, Approval] = {}
        self._audit: list[AuditEntry] = []
        self._conn: sqlite3.Connection | None = None
        self.db_path: Path | None = None

        if configured_path is not None and str(configured_path) != "":
            self._open_sqlite(configured_path)

    # ------------------------------------------------------------------ setup

    @property
    def ttl_seconds(self) -> int:
        return self._ttl_seconds

    def _open_sqlite(self, raw_path: str | Path) -> None:
        try:
            conn, path = self._connect_sqlite(raw_path)
        except (sqlite3.Error, OSError):
            raise ValueError("approval database could not be opened") from None
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(_SCHEMA)
        except sqlite3.Error:
            conn.close()
            raise ValueError("approval database is not usable") from None
        self.db_path = path
        self._conn = conn

    def _connect_sqlite(self, raw_path: str | Path) -> tuple[sqlite3.Connection, Path | None]:
        if str(raw_path) == ":memory:":
            return sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None), None
        path = Path(raw_path).expanduser()
        parent = path.parent
        created_parent = not parent.exists()
        parent.mkdir(parents=True, exist_ok=True)
        if created_parent:
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass
        conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return conn, path

    def close(self) -> None:
        """Close the SQLite connection (no-op for in-memory storage)."""

        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Run a write transaction.

        SQLite uses ``BEGIN IMMEDIATE`` so two store instances cannot both
        validate and consume the same approval; the second either waits for the
        commit (then sees ``used``) or fails cleanly.  In-memory storage relies
        on the process ``RLock``.
        """

        if self._conn is None:
            yield
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    # ------------------------------------------------------------------ clock

    def _now(self) -> datetime:
        moment = self._clock()
        if not isinstance(moment, datetime):
            raise TypeError("clock must return a datetime")
        return _as_utc(moment)

    # --------------------------------------------------------------- storage

    def _fetch(self, approval_id: str) -> Approval | None:
        if self._conn is None:
            return self._approvals.get(approval_id)
        row = self._conn.execute(
            f"SELECT {', '.join(_APPROVAL_COLUMNS)} FROM approvals WHERE id = ?",
            (approval_id,),
        ).fetchone()
        return self._row_to_approval(row) if row is not None else None

    def _fetch_all(self) -> list[Approval]:
        if self._conn is None:
            return list(self._approvals.values())
        rows = self._conn.execute(
            f"SELECT {', '.join(_APPROVAL_COLUMNS)} FROM approvals"
        ).fetchall()
        return [self._row_to_approval(row) for row in rows]

    def _put(self, approval: Approval) -> None:
        if self._conn is None:
            self._approvals[approval.id] = approval
            return
        values = tuple(getattr(approval, column) for column in _APPROVAL_COLUMNS)
        placeholders = ", ".join("?" for _ in _APPROVAL_COLUMNS)
        self._conn.execute(
            f"INSERT OR REPLACE INTO approvals ({', '.join(_APPROVAL_COLUMNS)}) VALUES ({placeholders})",
            values,
        )

    def _delete(self, approval_id: str) -> None:
        if self._conn is None:
            self._approvals.pop(approval_id, None)
            return
        self._conn.execute("DELETE FROM approvals WHERE id = ?", (approval_id,))

    def _mark_used(self, approval: Approval, used_at: str) -> Approval | None:
        """Atomically move an approved record to used.

        Returns ``None`` when another writer already consumed it.
        """

        if self._conn is None:
            current = self._approvals.get(approval.id)
            if current is None or current.status != "approved":
                return None
            updated = replace(current, status="used", used_at=used_at)
            self._approvals[approval.id] = updated
            return updated
        cursor = self._conn.execute(
            "UPDATE approvals SET status = 'used', used_at = ? WHERE id = ? AND status = 'approved'",
            (used_at, approval.id),
        )
        if cursor.rowcount != 1:
            return None
        return replace(approval, status="used", used_at=used_at)

    def _insert_audit(self, entry: AuditEntry) -> None:
        if self._conn is None:
            self._audit.append(entry)
            return
        values = tuple(getattr(entry, column) for column in _AUDIT_COLUMNS)
        placeholders = ", ".join("?" for _ in _AUDIT_COLUMNS)
        self._conn.execute(
            f"INSERT INTO audit ({', '.join(_AUDIT_COLUMNS)}) VALUES ({placeholders})",
            values,
        )

    def _fetch_audit(self) -> list[AuditEntry]:
        if self._conn is None:
            return list(self._audit)
        rows = self._conn.execute(
            f"SELECT {', '.join(_AUDIT_COLUMNS)} FROM audit ORDER BY rowid"
        ).fetchall()
        return [self._row_to_audit(row) for row in rows]

    @staticmethod
    def _row_to_approval(row: sqlite3.Row) -> Approval:
        return Approval(**{column: row[column] for column in _APPROVAL_COLUMNS})

    @staticmethod
    def _row_to_audit(row: sqlite3.Row) -> AuditEntry:
        return AuditEntry(**{column: row[column] for column in _AUDIT_COLUMNS})

    # ----------------------------------------------------------------- audit

    def audit(
        self,
        action: str,
        actor: str,
        outcome: str,
        *,
        scope: str | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
        approval_id: str | None = None,
        detail: str = "",
    ) -> AuditEntry:
        """Append one redacted audit entry and return it.

        Audit entries are append-only; :meth:`purge_expired` never removes
        them.  The nonce and its hash are never accepted nor stored here.
        """

        entry = self._make_audit(
            action=action,
            actor=actor,
            outcome=outcome,
            scope=scope,
            project_id=project_id,
            session_id=session_id,
            approval_id=approval_id,
            detail=detail,
        )
        with self._lock:
            with self._transaction():
                self._insert_audit(entry)
        return entry

    def audit_entries(self) -> list[AuditEntry]:
        """Return audit entries in append order."""

        with self._lock:
            return self._fetch_audit()

    def _make_audit(
        self,
        *,
        action: str,
        actor: str,
        outcome: str,
        scope: str | None,
        project_id: str | None,
        session_id: str | None,
        approval_id: str | None,
        detail: str = "",
    ) -> AuditEntry:
        normalized = normalize_scope(scope)
        stored_scope = normalized if normalized is not None else (_clean_text(scope, 80) or None)
        return AuditEntry(
            id=_new_id("aud_"),
            timestamp=to_iso(self._now()),
            action=_clean_text(action, 64) or "unknown",
            actor=_clean_text(actor, 120) or "system",
            outcome=_clean_text(outcome, 64) or "unknown",
            scope=stored_scope,
            project_id=_clean_id(project_id),
            session_id=_clean_id(session_id),
            approval_id=_clean_id(approval_id),
            detail=_clean_text(detail, 500),
        )

    def _record(
        self,
        *,
        action: str,
        actor: str,
        outcome: str,
        scope: str | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
        approval_id: str | None = None,
        detail: str = "",
    ) -> None:
        """Insert an audit entry; caller must hold the lock/transaction."""

        self._insert_audit(
            self._make_audit(
                action=action,
                actor=actor,
                outcome=outcome,
                scope=scope,
                project_id=project_id,
                session_id=session_id,
                approval_id=approval_id,
                detail=detail,
            )
        )

    # ------------------------------------------------------------- lifecycle

    def request(
        self,
        scope: str,
        requested_by: str,
        project_id: str | None = None,
        session_id: str | None = None,
        reason: str = "",
        ttl: int | None = None,
    ) -> ApprovalGrant:
        """Create a pending approval and return it with the raw nonce.

        The raw nonce is returned exactly once; the persisted record contains
        only its hash.  ``ttl`` overrides the store TTL for this approval and is
        clamped to a minimum of 1 second.
        """

        normalized = normalize_scope(scope)
        if normalized is None:
            raise ValueError("scope must be a known canonical scope")
        actor = _clean_text(requested_by, 120)
        if not actor:
            raise ValueError("requested_by must not be empty")
        cleaned_project = _clean_id(project_id)
        cleaned_session = _clean_id(session_id)
        cleaned_reason = _clean_text(reason, 500)
        effective_ttl = self._ttl_seconds if ttl is None else max(1, int(ttl))

        nonce = str(self._token_factory())
        if not nonce:
            raise ValueError("token_factory returned an empty nonce")

        with self._lock:
            now = self._now()
            approval = Approval(
                id=_new_id("apr_"),
                scope=normalized,
                status="pending",
                requested_by=actor,
                requested_at=to_iso(now),
                expires_at=to_iso(now + timedelta(seconds=effective_ttl)),
                nonce_hash=_hash_nonce(nonce),
                project_id=cleaned_project,
                session_id=cleaned_session,
                reason=cleaned_reason,
            )
            with self._transaction():
                self._put(approval)
                self._record(
                    action="approval.request",
                    actor=actor,
                    outcome="pending",
                    scope=normalized,
                    project_id=cleaned_project,
                    session_id=cleaned_session,
                    approval_id=approval.id,
                    detail=cleaned_reason,
                )
        return ApprovalGrant(approval=approval, nonce=nonce)

    def create(
        self,
        scope: str,
        requested_by: str,
        project_id: str | None = None,
        session_id: str | None = None,
        reason: str = "",
        ttl: int | None = None,
    ) -> ApprovalGrant:
        """Compatibility alias for :meth:`request` (acceptance vocabulary).

        Both names return the same :class:`~gateway.models.ApprovalGrant`; the
        raw nonce appears only in that grant.
        """

        return self.request(
            scope,
            requested_by,
            project_id=project_id,
            session_id=session_id,
            reason=reason,
            ttl=ttl,
        )

    def get(self, approval_id: str) -> Approval | None:
        """Return an approval, lazily marking a pending expired one."""

        with self._lock:
            with self._transaction():
                approval = self._fetch(str(approval_id))
                if approval is None:
                    return None
                return self._expire_if_needed(approval, self._now())

    def list(self, status: str | None = None) -> list[Approval]:
        """List approvals, newest first, optionally filtered by status."""

        if status is not None and status not in APPROVAL_STATUSES:
            raise ValueError("unknown approval status")
        with self._lock:
            with self._transaction():
                now = self._now()
                approvals = [self._expire_if_needed(item, now) for item in self._fetch_all()]
        if status is not None:
            approvals = [item for item in approvals if item.status == status]
        return sorted(approvals, key=lambda item: (item.requested_at, item.id), reverse=True)

    def _expire_if_needed(self, approval: Approval, now: datetime) -> Approval:
        if approval.status not in {"pending", "approved"} or not is_expired(
            approval.expires_at, now=now
        ):
            return approval
        expired = replace(approval, status="expired")
        self._put(expired)
        self._record(
            action="approval.expire",
            actor="system",
            outcome="expired",
            scope=expired.scope,
            project_id=expired.project_id,
            session_id=expired.session_id,
            approval_id=expired.id,
            detail="ttl elapsed",
        )
        return expired

    def approve(self, approval_id: str, approved_by: str) -> Approval:
        """Transition ``pending`` to ``approved`` (human decision).

        P0 records the actor but does not require the approver to differ from
        the requester; a future panel/policy may enforce separation of duties.
        """

        actor = _clean_text(approved_by, 120)
        if not actor:
            raise ValueError("approved_by must not be empty")
        failure: Exception | None = None
        updated: Approval | None = None
        with self._lock:
            with self._transaction():
                approval = self._fetch(str(approval_id))
                if approval is None:
                    failure = ApprovalInvalid("approval not found")
                else:
                    approval = self._expire_if_needed(approval, self._now())
                    if approval.status == "used":
                        failure = ApprovalUsed("approval has already been used")
                    elif approval.status == "expired":
                        failure = ApprovalExpired("approval has expired")
                    elif approval.status == "denied":
                        failure = ApprovalInvalid("approval was denied")
                    elif approval.status == "approved":
                        failure = ApprovalInvalid("approval is not pending")
                    elif approval.status != "pending":
                        failure = ApprovalInvalid("approval is not pending")
                    else:
                        updated = replace(
                            approval,
                            status="approved",
                            approved_by=actor,
                            approved_at=to_iso(self._now()),
                        )
                        self._put(updated)
                        self._record(
                            action="approval.approve",
                            actor=actor,
                            outcome="approved",
                            scope=updated.scope,
                            project_id=updated.project_id,
                            session_id=updated.session_id,
                            approval_id=updated.id,
                        )
                if failure is not None:
                    self._record(
                        action="approval.approve",
                        actor=actor,
                        outcome="denied",
                        scope=approval.scope if approval else None,
                        project_id=approval.project_id if approval else None,
                        session_id=approval.session_id if approval else None,
                        approval_id=str(approval_id),
                        detail=failure.message,
                    )
        if failure is not None:
            raise failure
        assert updated is not None
        return updated

    def deny(self, approval_id: str, denied_by: str) -> Approval:
        """Transition ``pending`` to ``denied``."""

        actor = _clean_text(denied_by, 120)
        if not actor:
            raise ValueError("denied_by must not be empty")
        failure: Exception | None = None
        updated: Approval | None = None
        with self._lock:
            with self._transaction():
                approval = self._fetch(str(approval_id))
                if approval is None:
                    failure = ApprovalInvalid("approval not found")
                else:
                    approval = self._expire_if_needed(approval, self._now())
                    if approval.status == "used":
                        failure = ApprovalUsed("approval has already been used")
                    elif approval.status == "expired":
                        failure = ApprovalExpired("approval has expired")
                    elif approval.status == "denied":
                        failure = ApprovalInvalid("approval is already denied")
                    elif approval.status == "approved":
                        failure = ApprovalInvalid("approval is already approved")
                    elif approval.status != "pending":
                        failure = ApprovalInvalid("approval is not pending")
                    else:
                        updated = replace(approval, status="denied")
                        self._put(updated)
                        self._record(
                            action="approval.deny",
                            actor=actor,
                            outcome="denied",
                            scope=updated.scope,
                            project_id=updated.project_id,
                            session_id=updated.session_id,
                            approval_id=updated.id,
                        )
                if failure is not None:
                    self._record(
                        action="approval.deny",
                        actor=actor,
                        outcome="denied",
                        scope=approval.scope if approval else None,
                        project_id=approval.project_id if approval else None,
                        session_id=approval.session_id if approval else None,
                        approval_id=str(approval_id),
                        detail=failure.message,
                    )
        if failure is not None:
            raise failure
        assert updated is not None
        return updated

    def consume(
        self,
        approval_id: str,
        nonce: str,
        *,
        scope: str,
        project_id: str | None = None,
        session_id: str | None = None,
        actor: str = "",
    ) -> Approval:
        """Validate and single-use an approval for an exact target.

        Raises :class:`~gateway.errors.ApprovalInvalid`,
        :class:`~gateway.errors.ApprovalExpired`,
        :class:`~gateway.errors.ApprovalUsed` or
        :class:`~gateway.errors.ApprovalScopeMismatch`.  A failed attempt does
        not consume the approval; a valid attempt marks it ``used`` atomically
        and appends an audit entry.
        """

        normalized = normalize_scope(scope)
        raw_scope = scope.strip() if isinstance(scope, str) else None
        cleaned_project = _clean_id(project_id)
        cleaned_session = _clean_id(session_id)
        cleaned_actor = _clean_text(actor, 120) or "unknown"
        failure: Exception | None = None
        updated: Approval | None = None
        outcome = "denied"
        detail = ""

        with self._lock:
            with self._transaction():
                approval = self._fetch(str(approval_id))
                if approval is None:
                    failure = ApprovalInvalid("approval not found")
                    outcome = "invalid"
                    detail = failure.message
                elif approval.status == "used":
                    failure = ApprovalUsed("approval has already been used")
                    outcome = "used"
                    detail = failure.message
                else:
                    approval = self._expire_if_needed(approval, self._now())
                    if approval.status == "expired":
                        failure = ApprovalExpired("approval has expired")
                        outcome = "expired"
                        detail = failure.message
                    elif approval.status == "denied":
                        failure = ApprovalInvalid("approval was denied")
                        outcome = "denied"
                        detail = failure.message
                    elif approval.status != "approved":
                        failure = ApprovalInvalid("approval is not approved")
                        outcome = "invalid"
                        detail = failure.message
                    elif normalized is None or raw_scope != approval.scope:
                        failure = ApprovalScopeMismatch("approval scope does not match")
                        outcome = "scope_mismatch"
                        detail = failure.message
                    elif cleaned_project != approval.project_id or cleaned_session != approval.session_id:
                        failure = ApprovalScopeMismatch("approval project/session does not match")
                        outcome = "scope_mismatch"
                        detail = failure.message
                    elif not nonce or not hmac.compare_digest(
                        approval.nonce_hash, _hash_nonce(str(nonce))
                    ):
                        failure = ApprovalInvalid("invalid approval nonce")
                        outcome = "invalid"
                        detail = failure.message
                    else:
                        updated = self._mark_used(approval, to_iso(self._now()))
                        if updated is None:
                            failure = ApprovalUsed("approval has already been used")
                            outcome = "used"
                            detail = failure.message
                        else:
                            self._record(
                                action="approval.consume",
                                actor=cleaned_actor,
                                outcome="allowed",
                                scope=updated.scope,
                                project_id=updated.project_id,
                                session_id=updated.session_id,
                                approval_id=updated.id,
                            )
                if failure is not None:
                    self._record(
                        action="approval.consume",
                        actor=cleaned_actor,
                        outcome=outcome,
                        scope=normalized if normalized is not None else scope,
                        project_id=cleaned_project,
                        session_id=cleaned_session,
                        approval_id=str(approval_id),
                        detail=detail,
                    )
        if failure is not None:
            raise failure
        assert updated is not None
        return updated

    def purge_expired(self) -> int:
        """Mark pending expired records and delete expired ones.

        Returns the number of approval records removed.  Audit entries are
        append-only and are never purged.
        """

        with self._lock:
            with self._transaction():
                now = self._now()
                removed = 0
                for item in self._fetch_all():
                    current = self._expire_if_needed(item, now)
                    if current.status == "expired":
                        self._delete(current.id)
                        removed += 1
                if removed:
                    self._record(
                        action="approval.purge",
                        actor="system",
                        outcome="purged",
                        detail=f"{removed} expired approval(s) removed",
                    )
        return removed


__all__ = ["APPROVAL_STATUSES", "ApprovalStore"]
