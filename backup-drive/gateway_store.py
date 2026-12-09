"""Gateway job/event/approval store on the existing Redis (P1a).

The memory store is the deterministic test/demo backend.  ``RedisGatewayStore``
uses the same ``REDIS_URL`` as Celery and the prefix ``gateway:``; it never
creates a second Redis or opens a connection at import time.  The store is
fail-closed in the API: if Redis is unavailable, mutations return 503.
"""

from __future__ import annotations

import hmac
import json
import os
import threading
from typing import Any, Mapping

from gateway_contract import (
    DEFAULT_APPROVAL_TTL_SECONDS,
    DEFAULT_EVENT_MAXLEN,
    DEFAULT_IDEMPOTENCY_TTL_SECONDS,
    is_expired,
    redact_payload,
    to_iso,
    utcnow,
)

DEFAULT_REDIS_URL = "redis://localhost:6379/0"
JOB_PREFIX = "gateway:job:"
IDEM_PREFIX = "gateway:idempotency:"
INDEX_KEY = "gateway:jobs:index"
EVENT_KEY = "gateway:events"
EVENT_SEQ_KEY = "gateway:event:sequence"
APPROVAL_PREFIX = "gateway:approval:"
APPROVAL_MARKER_TTL_SECONDS = 7 * 86_400

# Single-script approval mutation.  It compares the record we read against the
# current value, refuses to overwrite a concurrent winner, then writes the new
# approval JSON *before* creating the NX+EX marker.  Because Redis executes Lua
# atomically, a :decision/:used marker can never exist without the matching
# updated JSON (the old marker-then-JSON two-step had a crash window for that).
_ATOMIC_MARK_UPDATE_LUA = """-- gateway:atomic-mark-update:v1
local record_key = KEYS[1]
local marker_key = KEYS[2]
local expected = ARGV[1]
local updated = ARGV[2]
local marker_value = ARGV[3]
local record_ttl = tonumber(ARGV[4])
local marker_ttl = tonumber(ARGV[5])

local current = redis.call('GET', record_key)
if not current then
  return {'not_found'}
end
if current ~= expected then
  return {'conflict'}
end
if redis.call('EXISTS', marker_key) == 1 then
  return {'marker_taken'}
end
redis.call('SET', record_key, updated, 'EX', record_ttl)
redis.call('SET', marker_key, marker_value, 'NX', 'EX', marker_ttl)
return {'ok'}
"""


def _normalize_session(value: Any) -> str | None:
    text = str(value).strip() if value not in (None, "") else ""
    return text or None


def _load_approval(raw: Any) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _approval_binding_matches(
    approval: Mapping[str, Any],
    *,
    kind: str,
    project_id: str,
    session_id: str | None,
    scope: str,
    params_hash: str,
    input_sha256: str,
) -> bool:
    return (
        approval.get("kind") == kind
        and approval.get("project_id") == project_id
        and _normalize_session(approval.get("session_id")) == _normalize_session(session_id)
        and approval.get("scope") == scope
        and approval.get("params_hash") == params_hash
        and str(approval.get("input_sha256") or "") == str(input_sha256 or "")
    )


def _decide_record(
    approval: Mapping[str, Any],
    *,
    decision: str,
    nonce_hash: str,
    actor: str,
    now: Any,
) -> tuple[str, dict[str, Any]]:
    record = dict(approval)
    status = str(record.get("status") or "")
    if status != "pending":
        return "not_pending", record
    if is_expired(record.get("expires_at"), now=now):
        record["status"] = "expired"
        return "expired", record
    if not hmac.compare_digest(str(record.get("nonce_hash") or ""), str(nonce_hash or "")):
        return "invalid_nonce", record
    record["status"] = decision
    record["version"] = int(record.get("version", 1)) + 1
    if decision == "approved":
        record["approved_by"] = actor
        record["approved_at"] = to_iso(now)
    else:
        record["denied_by"] = actor
        record["denied_at"] = to_iso(now)
    return "ok", record


def _consume_record(
    approval: Mapping[str, Any],
    *,
    nonce_hash: str,
    job_id: str,
    kind: str,
    project_id: str,
    session_id: str | None,
    scope: str,
    params_hash: str,
    input_sha256: str,
    now: Any,
) -> tuple[str, dict[str, Any]]:
    record = dict(approval)
    status = str(record.get("status") or "")
    if status == "used":
        return "used", record
    if status != "approved":
        return "not_approved", record
    if is_expired(record.get("expires_at"), now=now):
        record["status"] = "expired"
        return "expired", record
    if not hmac.compare_digest(str(record.get("nonce_hash") or ""), str(nonce_hash or "")):
        return "invalid_nonce", record
    if not _approval_binding_matches(
        record,
        kind=kind,
        project_id=project_id,
        session_id=session_id,
        scope=scope,
        params_hash=params_hash,
        input_sha256=input_sha256,
    ):
        return "scope_mismatch", record
    record["status"] = "used"
    record["used_at"] = to_iso(now)
    record["used_by_job_id"] = job_id
    record["version"] = int(record.get("version", 1)) + 1
    return "ok", record


def check_consume(
    approval: Mapping[str, Any] | None,
    *,
    nonce_hash: str,
    job_id: str,
    kind: str,
    project_id: str,
    session_id: str | None,
    scope: str,
    params_hash: str,
    input_sha256: str,
) -> tuple[str, dict[str, Any] | None]:
    """Read-only preview of ``consume_approval`` used before a job is created.

    A later ``consume_approval`` still wins the race atomically: the preview can
    only reject, never reserve.
    """
    if approval is None:
        return "not_found", None
    return _consume_record(
        approval,
        nonce_hash=nonce_hash,
        job_id=job_id,
        kind=kind,
        project_id=project_id,
        session_id=session_id,
        scope=scope,
        params_hash=params_hash,
        input_sha256=input_sha256,
        now=utcnow(),
    )


class MemoryGatewayStore:
    """Thread-safe in-memory backend for tests and explicit local demos."""

    backend = "memory"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._idem: dict[str, dict[str, str]] = {}
        self._events: list[dict[str, Any]] = []
        self._event_seq = 0
        self._approvals: dict[str, dict[str, Any]] = {}

    def create_job(
        self,
        job: Mapping[str, Any],
        *,
        idempotency_key: str,
        request_hash: str,
    ) -> tuple[str, dict[str, Any]]:
        with self._lock:
            existing = self._idem.get(idempotency_key)
            if existing is not None:
                current = self._jobs.get(existing["job_id"])
                if current is None:
                    self._idem.pop(idempotency_key, None)
                elif existing["request_hash"] != request_hash:
                    return "conflict", dict(current)
                else:
                    return "duplicate", dict(current)
            record = dict(job)
            self._jobs[record["job_id"]] = record
            self._idem[idempotency_key] = {
                "job_id": record["job_id"],
                "request_hash": request_hash,
            }
            return "created", dict(record)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(str(job_id))
            return dict(job) if job is not None else None

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(str(job_id))
            if job is None:
                return None
            job.update(fields)
            job["updated_at"] = to_iso(utcnow())
            return dict(job)

    def list_jobs(
        self,
        *,
        limit: int = 20,
        status: str | None = None,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [dict(job) for job in self._jobs.values()]
        if status:
            jobs = [job for job in jobs if job.get("status") == status]
        if project_id:
            jobs = [job for job in jobs if job.get("project_id") == project_id]
        jobs.sort(key=lambda job: (job.get("created_at", ""), job.get("job_id", "")), reverse=True)
        return jobs[: max(1, min(200, int(limit)))]

    def append_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        job_id: str | None = None,
        approval_id: str | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._event_seq += 1
            sequence = self._event_seq
            event = {
                "event_id": f"evt_{sequence:012d}",
                "sequence": sequence,
                "type": str(event_type)[:120],
                "created_at": to_iso(utcnow()),
                "job_id": job_id,
                "approval_id": approval_id,
                "project_id": project_id,
                "session_id": session_id,
                "payload": redact_payload(dict(payload or {})),
            }
            self._events.append(event)
            if len(self._events) > DEFAULT_EVENT_MAXLEN:
                self._events = self._events[-DEFAULT_EVENT_MAXLEN:]
            return dict(event)

    def list_events(self, *, since: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(event)
                for event in self._events
                if int(event.get("sequence", 0)) > int(since)
            ][: max(1, min(200, int(limit)))]

    def create_approval(self, approval: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            record = dict(approval)
            self._approvals[record["approval_id"]] = record
            return dict(record)

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            approval = self._approvals.get(str(approval_id))
            return dict(approval) if approval is not None else None

    def update_approval(self, approval_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            approval = self._approvals.get(str(approval_id))
            if approval is None:
                return None
            approval.update(fields)
            return dict(approval)

    def decide_approval(
        self,
        approval_id: str,
        *,
        decision: str,
        nonce_hash: str,
        actor: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically move a pending approval to approved/denied exactly once."""
        with self._lock:
            approval = self._approvals.get(str(approval_id))
            if approval is None:
                return "not_found", None
            outcome, record = _decide_record(
                approval,
                decision=decision,
                nonce_hash=nonce_hash,
                actor=actor,
                now=utcnow(),
            )
            if outcome in {"ok", "expired"}:
                self._approvals[str(approval_id)] = record
            return outcome, dict(record)

    def consume_approval(
        self,
        approval_id: str,
        *,
        nonce_hash: str,
        job_id: str,
        kind: str,
        project_id: str,
        session_id: str | None,
        scope: str,
        params_hash: str,
        input_sha256: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically mark an approved approval used for exactly one job."""
        with self._lock:
            approval = self._approvals.get(str(approval_id))
            if approval is None:
                return "not_found", None
            outcome, record = _consume_record(
                approval,
                nonce_hash=nonce_hash,
                job_id=job_id,
                kind=kind,
                project_id=project_id,
                session_id=session_id,
                scope=scope,
                params_hash=params_hash,
                input_sha256=input_sha256,
                now=utcnow(),
            )
            if outcome in {"ok", "expired"}:
                self._approvals[str(approval_id)] = record
            return outcome, dict(record)

    def healthcheck(self) -> bool:
        return True

    def close(self) -> None:
        return None


class RedisGatewayStore:
    """Minimal Redis-backed store using the existing broker/Redis."""

    backend = "redis"

    def __init__(self, redis_url: str | None = None, *, timeout: float = 2.0) -> None:
        import redis  # lazy: importing the module never opens a connection

        self._redis = redis.Redis.from_url(
            redis_url or DEFAULT_REDIS_URL,
            decode_responses=True,
            socket_timeout=max(0.2, float(timeout)),
            socket_connect_timeout=max(0.2, float(timeout)),
        )
        self._job_ttl = int(os.environ.get("GATEWAY_TERMINAL_TTL_SECONDS", "604800"))
        self._idem_ttl = int(os.environ.get("GATEWAY_IDEMPOTENCY_TTL_SECONDS", str(DEFAULT_IDEMPOTENCY_TTL_SECONDS)))
        self._event_maxlen = int(os.environ.get("GATEWAY_EVENT_MAXLEN", str(DEFAULT_EVENT_MAXLEN)))

    def _job_key(self, job_id: str) -> str:
        return f"{JOB_PREFIX}{job_id}"

    def _approval_key(self, approval_id: str) -> str:
        return f"{APPROVAL_PREFIX}{approval_id}"

    def create_job(
        self,
        job: Mapping[str, Any],
        *,
        idempotency_key: str,
        request_hash: str,
    ) -> tuple[str, dict[str, Any]]:
        idem_key = f"{IDEM_PREFIX}{idempotency_key}"
        existing_raw = self._redis.get(idem_key)
        if existing_raw:
            return self._idem_result(existing_raw, request_hash)
        payload = json.dumps({"job_id": job["job_id"], "request_hash": request_hash})
        if not self._redis.set(idem_key, payload, nx=True, ex=self._idem_ttl):
            return self._idem_result(self._redis.get(idem_key) or "", request_hash)
        self._redis.set(
            self._job_key(str(job["job_id"])),
            json.dumps(dict(job), ensure_ascii=False),
            ex=self._job_ttl,
        )
        self._redis.zadd(INDEX_KEY, {str(job["job_id"]): float(utcnow().timestamp())})
        self._redis.zremrangebyrank(INDEX_KEY, 0, -50001)
        return "created", dict(job)

    def _idem_result(self, raw: str, request_hash: str) -> tuple[str, dict[str, Any]]:
        try:
            parsed = json.loads(raw)
            job_id = str(parsed["job_id"])
        except (ValueError, KeyError, TypeError):
            return "conflict", {}
        current = self.get_job(job_id)
        if current is None:
            return "duplicate", {"job_id": job_id}
        if parsed.get("request_hash") != request_hash:
            return "conflict", current
        return "duplicate", current

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        raw = self._redis.get(self._job_key(str(job_id)))
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        current = self.get_job(job_id)
        if current is None:
            return None
        current.update(fields)
        current["updated_at"] = to_iso(utcnow())
        self._redis.set(
            self._job_key(str(job_id)),
            json.dumps(current, ensure_ascii=False),
            ex=self._job_ttl,
        )
        return current

    def list_jobs(
        self,
        *,
        limit: int = 20,
        status: str | None = None,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        ids = self._redis.zrevrange(INDEX_KEY, 0, max(0, min(200, int(limit))) - 1)
        jobs: list[dict[str, Any]] = []
        for job_id in ids:
            job = self.get_job(str(job_id))
            if job is None:
                continue
            if status and job.get("status") != status:
                continue
            if project_id and job.get("project_id") != project_id:
                continue
            jobs.append(job)
        return jobs

    def append_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        job_id: str | None = None,
        approval_id: str | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        sequence = int(self._redis.incr(EVENT_SEQ_KEY))
        event = {
            "event_id": f"evt_{sequence:012d}",
            "sequence": sequence,
            "type": str(event_type)[:120],
            "created_at": to_iso(utcnow()),
            "job_id": job_id,
            "approval_id": approval_id,
            "project_id": project_id,
            "session_id": session_id,
            "payload": redact_payload(dict(payload or {})),
        }
        self._redis.lpush(EVENT_KEY, json.dumps(event, ensure_ascii=False))
        self._redis.ltrim(EVENT_KEY, 0, max(0, self._event_maxlen - 1))
        return event

    def list_events(self, *, since: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        raw_events = self._redis.lrange(EVENT_KEY, 0, max(0, self._event_maxlen - 1))
        events: list[dict[str, Any]] = []
        for raw in raw_events:
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if int(event.get("sequence", 0)) > int(since):
                events.append(event)
        events.sort(key=lambda event: int(event.get("sequence", 0)))
        return events[: max(1, min(200, int(limit)))]

    def _approval_ttl(self) -> int:
        return (
            int(
                os.environ.get(
                    "GATEWAY_APPROVAL_TTL_SECONDS", str(DEFAULT_APPROVAL_TTL_SECONDS)
                )
            )
            + 300
        )

    def create_approval(self, approval: Mapping[str, Any]) -> dict[str, Any]:
        record = dict(approval)
        self._redis.set(
            self._approval_key(str(record["approval_id"])),
            json.dumps(record, ensure_ascii=False),
            ex=self._approval_ttl(),
        )
        return record

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        raw = self._redis.get(self._approval_key(str(approval_id)))
        return _load_approval(raw)

    def update_approval(self, approval_id: str, **fields: Any) -> dict[str, Any] | None:
        current = self.get_approval(approval_id)
        if current is None:
            return None
        current.update(fields)
        self._redis.set(
            self._approval_key(str(approval_id)),
            json.dumps(current, ensure_ascii=False),
            ex=self._approval_ttl(),
        )
        return current

    def _write_approval(self, approval: Mapping[str, Any]) -> dict[str, Any]:
        record = dict(approval)
        self._redis.set(
            self._approval_key(str(record["approval_id"])),
            json.dumps(record, ensure_ascii=False),
            ex=self._approval_ttl(),
        )
        return record

    def _eval_atomic_marker_update(
        self,
        approval_id: str,
        *,
        expected_raw: str,
        updated: Mapping[str, Any],
        marker: str,
        marker_value: str,
    ) -> str:
        """Run the marker+JSON mutation in one atomic server-side script.

        Returns ``ok``/``not_found``/``conflict``/``marker_taken``.  If the
        client cannot run ``EVAL`` we raise instead of falling back to the old
        non-atomic two-step, so the API fails closed (503) rather than risk a
        marker without its updated record.
        """
        key = self._approval_key(str(approval_id))
        marker_key = f"{key}:{marker}"
        try:
            result = self._redis.eval(
                _ATOMIC_MARK_UPDATE_LUA,
                2,
                key,
                marker_key,
                expected_raw,
                json.dumps(dict(updated), ensure_ascii=False),
                str(marker_value),
                str(self._approval_ttl()),
                str(APPROVAL_MARKER_TTL_SECONDS),
            )
        except (AttributeError, NotImplementedError) as exc:
            raise RuntimeError(
                "Redis EVAL is unavailable; refusing non-atomic approval update"
            ) from exc
        if not isinstance(result, (list, tuple)) or not result:
            raise RuntimeError("atomic approval script returned no result")
        outcome = result[0]
        if isinstance(outcome, bytes):
            outcome = outcome.decode()
        return str(outcome)

    def decide_approval(
        self,
        approval_id: str,
        *,
        decision: str,
        nonce_hash: str,
        actor: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Single-use decision via one atomic ``EVAL`` (marker + JSON)."""
        key = self._approval_key(str(approval_id))
        for _ in range(3):
            raw = self._redis.get(key)
            approval = _load_approval(raw)
            if approval is None:
                return "not_found", None
            outcome, record = _decide_record(
                approval,
                decision=decision,
                nonce_hash=nonce_hash,
                actor=actor,
                now=utcnow(),
            )
            if outcome != "ok":
                if outcome == "expired":
                    self._write_approval(record)
                return outcome, record
            expected_raw = raw.decode() if isinstance(raw, bytes) else str(raw)
            atomic = self._eval_atomic_marker_update(
                approval_id,
                expected_raw=expected_raw,
                updated=record,
                marker="decision",
                marker_value=str(decision),
            )
            if atomic == "ok":
                return "ok", record
            if atomic == "not_found":
                return "not_found", None
            if atomic == "marker_taken":
                current = self.get_approval(approval_id) or record
                return "not_pending", current
            # conflict: another writer changed the record; re-read and retry.
        current = self.get_approval(approval_id)
        if current is None:
            return "not_found", None
        return "not_pending", current

    def consume_approval(
        self,
        approval_id: str,
        *,
        nonce_hash: str,
        job_id: str,
        kind: str,
        project_id: str,
        session_id: str | None,
        scope: str,
        params_hash: str,
        input_sha256: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Single-use consume via one atomic ``EVAL`` (marker + JSON)."""
        key = self._approval_key(str(approval_id))
        for _ in range(3):
            raw = self._redis.get(key)
            approval = _load_approval(raw)
            if approval is None:
                return "not_found", None
            outcome, record = _consume_record(
                approval,
                nonce_hash=nonce_hash,
                job_id=job_id,
                kind=kind,
                project_id=project_id,
                session_id=session_id,
                scope=scope,
                params_hash=params_hash,
                input_sha256=input_sha256,
                now=utcnow(),
            )
            if outcome != "ok":
                if outcome == "expired":
                    self._write_approval(record)
                return outcome, record
            expected_raw = raw.decode() if isinstance(raw, bytes) else str(raw)
            atomic = self._eval_atomic_marker_update(
                approval_id,
                expected_raw=expected_raw,
                updated=record,
                marker="used",
                marker_value=str(job_id),
            )
            if atomic == "ok":
                return "ok", record
            if atomic == "not_found":
                return "not_found", None
            if atomic == "marker_taken":
                current = self.get_approval(approval_id) or record
                return "used", current
            # conflict: another writer changed the record; re-read and retry.
        current = self.get_approval(approval_id)
        if current is None:
            return "not_found", None
        return "used", current

    def healthcheck(self) -> bool:
        try:
            return bool(self._redis.ping())
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        try:
            self._redis.close()
        except Exception:  # noqa: BLE001
            return None


_store: Any = None
_store_lock = threading.Lock()


def get_store(env: Mapping[str, str] | None = None) -> Any:
    """Return the process store; Redis is the production default."""
    global _store
    source = os.environ if env is None else env
    with _store_lock:
        if _store is None:
            if (source.get("GATEWAY_STORE") or "").strip().lower() == "memory":
                _store = MemoryGatewayStore()
            else:
                _store = RedisGatewayStore(
                    source.get("REDIS_URL") or source.get("BROKER_URL") or DEFAULT_REDIS_URL,
                    timeout=float(source.get("GATEWAY_REDIS_TIMEOUT", "2")),
                )
        return _store


def reset_store() -> None:
    global _store
    with _store_lock:
        if _store is not None:
            close = getattr(_store, "close", None)
            if callable(close):
                close()
        _store = None


__all__ = [
    "APPROVAL_MARKER_TTL_SECONDS",
    "APPROVAL_PREFIX",
    "DEFAULT_REDIS_URL",
    "EVENT_KEY",
    "EVENT_SEQ_KEY",
    "IDEM_PREFIX",
    "INDEX_KEY",
    "JOB_PREFIX",
    "MemoryGatewayStore",
    "RedisGatewayStore",
    "check_consume",
    "get_store",
    "reset_store",
]
