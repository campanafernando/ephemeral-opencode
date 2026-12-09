from __future__ import annotations

import hashlib
import itertools
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gateway.approvals import APPROVAL_STATUSES, ApprovalStore
from gateway.config import GatewayConfig
from gateway.errors import (
    ApprovalExpired,
    ApprovalInvalid,
    ApprovalScopeMismatch,
    ApprovalUsed,
)


class FakeClock:
    def __init__(self, moment: datetime | None = None) -> None:
        self.moment = moment or datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment += timedelta(seconds=seconds)


def nonce_factory(prefix: str = "nonce"):
    counter = itertools.count(1)
    return lambda: f"{prefix}-{next(counter)}-test"


def make_store(**kwargs) -> tuple[ApprovalStore, FakeClock]:
    clock = FakeClock()
    ttl_seconds = kwargs.pop("ttl_seconds", 60)
    store = ApprovalStore(
        clock=clock,
        ttl_seconds=ttl_seconds,
        token_factory=nonce_factory(),
        **kwargs,
    )
    return store, clock


def test_request_returns_grant_and_stores_only_hash() -> None:
    store, _clock = make_store()
    grant = store.request(
        "session:prompt",
        "alice",
        project_id="personal/alpha",
        session_id="s1",
        reason="teste",
    )
    approval = grant.approval
    assert approval.id.startswith("apr_")
    assert approval.status == "pending"
    assert approval.scope == "session:prompt"
    assert approval.requested_by == "alice"
    assert approval.requested_at == "2026-01-01T12:00:00Z"
    assert approval.expires_at == "2026-01-01T12:01:00Z"
    assert approval.project_id == "personal/alpha"
    assert approval.session_id == "s1"
    assert approval.reason == "teste"
    assert grant.nonce
    assert approval.nonce_hash == hashlib.sha256(grant.nonce.encode()).hexdigest()
    assert grant.nonce not in repr(approval)
    assert grant.nonce not in repr(store.get(approval.id))
    assert grant.nonce not in repr(store.list())
    assert grant.nonce not in repr(store.audit_entries())


def test_create_alias_and_per_request_ttl() -> None:
    store, _clock = make_store()
    grant = store.create("repo:write", "alice", ttl=5)
    assert grant.approval.expires_at == "2026-01-01T12:00:05Z"
    assert store.ttl_seconds == 60

    positional = store.create("repo:write", "alice", "personal/alpha", "s1", "motivo", 5)
    assert positional.approval.project_id == "personal/alpha"
    assert positional.approval.session_id == "s1"
    assert positional.approval.reason == "motivo"
    assert positional.approval.expires_at == "2026-01-01T12:00:05Z"

    clamped = store.create("repo:write", "alice", ttl=0)
    assert clamped.approval.expires_at == "2026-01-01T12:00:01Z"


def test_approve_get_list_and_audit() -> None:
    store, _clock = make_store()
    grant = store.request("session:create", "alice", project_id="z2/beta")
    assert store.get(grant.approval.id).status == "pending"  # type: ignore[union-attr]

    approved = store.approve(grant.approval.id, "bob")
    assert approved.status == "approved"
    assert approved.approved_by == "bob"
    assert approved.approved_at == "2026-01-01T12:00:00Z"
    assert store.list("approved")[0].id == grant.approval.id
    assert store.list("denied") == []
    with pytest.raises(ValueError):
        store.list("bogus")

    actions = [entry.action for entry in store.audit_entries()]
    assert actions == ["approval.request", "approval.approve"]
    assert store.audit_entries()[1].actor == "bob"
    assert store.audit_entries()[1].outcome == "approved"


def test_consume_is_single_use_and_audited() -> None:
    store, _clock = make_store()
    grant = store.request("session:prompt", "alice", project_id="personal/alpha", session_id="s1")
    store.approve(grant.approval.id, "bob")

    used = store.consume(
        grant.approval.id,
        grant.nonce,
        scope="session:prompt",
        project_id="personal/alpha",
        session_id="s1",
        actor="carol",
    )
    assert used.status == "used"
    assert used.used_at == "2026-01-01T12:00:00Z"
    with pytest.raises(ApprovalUsed):
        store.consume(
            grant.approval.id,
            grant.nonce,
            scope="session:prompt",
            project_id="personal/alpha",
            session_id="s1",
        )
    outcomes = [(entry.action, entry.outcome) for entry in store.audit_entries()]
    assert ("approval.consume", "allowed") in outcomes
    assert ("approval.consume", "used") in outcomes


def test_consume_wrong_nonce_does_not_burn_approval() -> None:
    store, _clock = make_store()
    grant = store.request("repo:write", "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")
    other = store.request("repo:write", "alice", project_id="personal/alpha")

    for bad_nonce in ("wrong", "", "nonce-from-another-approval", other.nonce):
        with pytest.raises(ApprovalInvalid):
            store.consume(grant.approval.id, bad_nonce, scope="repo:write", project_id="personal/alpha")
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]

    consumed = store.consume(
        grant.approval.id,
        grant.nonce,
        scope="repo:write",
        project_id="personal/alpha",
    )
    assert consumed.status == "used"


def test_consume_scope_project_and_session_must_match_exactly() -> None:
    store, _clock = make_store()
    grant = store.request("repo:write", "alice", project_id="personal/alpha", session_id="s1")
    store.approve(grant.approval.id, "bob")

    with pytest.raises(ApprovalScopeMismatch):
        store.consume(grant.approval.id, grant.nonce, scope="deploy", project_id="personal/alpha", session_id="s1")
    with pytest.raises(ApprovalScopeMismatch):
        store.consume(grant.approval.id, grant.nonce, scope="repo:write", project_id="z2/beta", session_id="s1")
    with pytest.raises(ApprovalScopeMismatch):
        store.consume(grant.approval.id, grant.nonce, scope="repo:write", project_id="personal/alpha", session_id="s2")
    with pytest.raises(ApprovalScopeMismatch):
        store.consume(grant.approval.id, grant.nonce, scope="repo:write")
    with pytest.raises(ApprovalScopeMismatch):
        store.consume(grant.approval.id, grant.nonce, scope="repo:write", project_id="personal/alpha")
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]

    # Scope matching is exact; policy canonicalises before calling consume.
    with pytest.raises(ApprovalScopeMismatch):
        store.consume(
            grant.approval.id,
            grant.nonce,
            scope="REPO:WRITE",
            project_id="personal/alpha",
            session_id="s1",
        )
    consumed = store.consume(
        grant.approval.id,
        grant.nonce,
        scope="repo:write",
        project_id="personal/alpha",
        session_id="s1",
    )
    assert consumed.status == "used"


def test_consume_requires_approved_state() -> None:
    store, _clock = make_store()
    grant = store.request("session:prompt", "alice")
    with pytest.raises(ApprovalInvalid):
        store.consume(grant.approval.id, grant.nonce, scope="session:prompt")
    assert store.get(grant.approval.id).status == "pending"  # type: ignore[union-attr]


def test_expiry_at_exact_instant_and_state_errors() -> None:
    store, clock = make_store()
    grant = store.request("session:prompt", "alice")
    store.approve(grant.approval.id, "bob")

    clock.advance(59)
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]
    clock.advance(1)
    assert store.get(grant.approval.id).status == "expired"  # type: ignore[union-attr]
    with pytest.raises(ApprovalExpired):
        store.consume(grant.approval.id, grant.nonce, scope="session:prompt")
    with pytest.raises(ApprovalExpired):
        store.approve(grant.approval.id, "carol")
    with pytest.raises(ApprovalExpired):
        store.deny(grant.approval.id, "carol")

    pending = store.create("session:create", "alice", ttl=10)
    clock.advance(10)
    with pytest.raises(ApprovalExpired):
        store.approve(pending.approval.id, "bob")
    assert store.get(pending.approval.id).status == "expired"  # type: ignore[union-attr]


def test_deny_state_machine() -> None:
    store, _clock = make_store()
    grant = store.request("repo:write", "alice")
    denied = store.deny(grant.approval.id, "bob")
    assert denied.status == "denied"
    assert denied.approved_by is None
    with pytest.raises(ApprovalInvalid):
        store.deny(grant.approval.id, "bob")
    with pytest.raises(ApprovalInvalid):
        store.approve(grant.approval.id, "bob")
    with pytest.raises(ApprovalInvalid):
        store.consume(grant.approval.id, grant.nonce, scope="repo:write")
    assert store.audit_entries()[-1].action == "approval.consume"
    assert store.audit_entries()[-1].outcome == "denied"

    approved = store.create("repo:write", "alice")
    store.approve(approved.approval.id, "bob")
    with pytest.raises(ApprovalInvalid):
        store.deny(approved.approval.id, "carol")
    with pytest.raises(ApprovalInvalid):
        store.approve(approved.approval.id, "carol")


def test_unknown_approval_and_invalid_requests() -> None:
    store, _clock = make_store()
    assert store.get("apr_missing") is None
    with pytest.raises(ApprovalInvalid):
        store.approve("apr_missing", "bob")
    with pytest.raises(ApprovalInvalid):
        store.deny("apr_missing", "bob")
    with pytest.raises(ApprovalInvalid):
        store.consume("apr_missing", "nonce", scope="repo:read")

    with pytest.raises(ValueError):
        store.request("", "alice")
    with pytest.raises(ValueError):
        store.request("repo:push", "alice")
    with pytest.raises(ValueError):
        store.request("repo:read", "   ")
    with pytest.raises(ValueError):
        store.approve("x", "")
    with pytest.raises(ValueError):
        store.deny("x", "")


def test_default_nonce_is_urlsafe_and_unique() -> None:
    clock = FakeClock()
    store = ApprovalStore(clock=clock, ttl_seconds=60)
    grants = [store.request("repo:read", "alice") for _ in range(100)]
    nonces = [grant.nonce for grant in grants]
    assert len(set(nonces)) == 100
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{43}", nonce) for nonce in nonces)
    assert grants[0].approval.nonce_hash != grants[0].nonce


def test_audit_is_append_only_and_redacted() -> None:
    store, _clock = make_store()
    grant = store.request(
        "repo:read",
        "user@example.com",
        reason="api_key=super-secret",
    )
    assert grant.approval.requested_by == "<EMAIL>"
    assert grant.approval.reason == "[REDACTED]"
    before = store.audit_entries()
    assert "user@example.com" not in repr(before)
    assert "super-secret" not in repr(before)

    entry = store.audit(
        "custom.action",
        "bob@example.com",
        "ok",
        scope="repo:read",
        detail="password=hunter2",
    )
    after = store.audit_entries()
    assert len(after) == len(before) + 1
    assert after[: len(before)] == before
    assert entry.actor == "<EMAIL>"
    assert "hunter2" not in repr(after)


def test_purge_expired_keeps_audit() -> None:
    store, clock = make_store(ttl_seconds=5)
    grant = store.request("repo:read", "alice")
    clock.advance(6)
    assert store.purge_expired() == 1
    assert store.get(grant.approval.id) is None
    actions = [entry.action for entry in store.audit_entries()]
    assert "approval.expire" in actions
    assert "approval.purge" in actions
    assert store.purge_expired() == 0


def test_sqlite_persistence_permissions_and_no_raw_nonce(tmp_path: Path) -> None:
    db = tmp_path / "state" / "approvals.db"
    clock = FakeClock()
    store = ApprovalStore(
        db_path=db,
        clock=clock,
        ttl_seconds=60,
        token_factory=nonce_factory(),
    )
    grant = store.request("repo:write", "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")
    store.close()

    assert db.exists()
    assert (db.stat().st_mode & 0o077) == 0
    assert (db.parent.stat().st_mode & 0o077) == 0
    raw = db.read_bytes()
    assert grant.nonce.encode() not in raw
    assert hashlib.sha256(grant.nonce.encode()).hexdigest().encode() in raw

    reopened = ApprovalStore(db_path=db, clock=clock, ttl_seconds=60)
    approval = reopened.get(grant.approval.id)
    assert approval is not None
    assert approval.status == "approved"
    assert "nonce-" not in repr(approval)
    assert [entry.action for entry in reopened.audit_entries()] == [
        "approval.request",
        "approval.approve",
    ]

    used = reopened.consume(
        grant.approval.id,
        grant.nonce,
        scope="repo:write",
        project_id="personal/alpha",
        actor="carol",
    )
    assert used.status == "used"
    reopened.close()

    third = ApprovalStore(db_path=db, clock=clock, ttl_seconds=60)
    with pytest.raises(ApprovalUsed):
        third.consume(grant.approval.id, grant.nonce, scope="repo:write", project_id="personal/alpha")
    assert len(third.audit_entries()) >= 3
    third.close()


def test_sqlite_single_use_between_open_instances(tmp_path: Path) -> None:
    db = tmp_path / "shared.db"
    clock = FakeClock()
    first = ApprovalStore(db_path=db, clock=clock, ttl_seconds=60, token_factory=nonce_factory())
    second = ApprovalStore(db_path=db, clock=clock, ttl_seconds=60)
    grant = first.request("session:prompt", "alice", project_id="personal/alpha")
    first.approve(grant.approval.id, "bob")

    first.consume(grant.approval.id, grant.nonce, scope="session:prompt", project_id="personal/alpha")
    with pytest.raises(ApprovalUsed):
        second.consume(grant.approval.id, grant.nonce, scope="session:prompt", project_id="personal/alpha")
    first.close()
    second.close()


def test_sqlite_config_path_and_ttl(tmp_path: Path) -> None:
    db = tmp_path / "configured.db"
    config = GatewayConfig(approval_db_path=db, approval_ttl_seconds=45)
    store = ApprovalStore(config=config, clock=FakeClock(), token_factory=nonce_factory())
    assert store.db_path == db
    assert store.ttl_seconds == 45
    grant = store.request("repo:read", "alice")
    assert grant.approval.expires_at == "2026-01-01T12:00:45Z"
    store.close()


def test_corrupt_sqlite_fails_safely(tmp_path: Path) -> None:
    db = tmp_path / "corrupt.db"
    db.write_bytes(b"not a sqlite database")
    with pytest.raises(ValueError) as excinfo:
        ApprovalStore(db_path=db, clock=FakeClock())
    assert str(db) not in str(excinfo.value)


def test_threaded_consume_has_exactly_one_winner() -> None:
    store, _clock = make_store()
    grant = store.request("session:prompt", "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")
    barrier = threading.Barrier(8)

    def attempt() -> str:
        barrier.wait(timeout=5)
        try:
            store.consume(
                grant.approval.id,
                grant.nonce,
                scope="session:prompt",
                project_id="personal/alpha",
            )
            return "allowed"
        except ApprovalUsed:
            return "used"

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _index: attempt(), range(8)))
    assert results.count("allowed") == 1
    assert results.count("used") == 7


def test_threaded_requests_have_unique_ids_and_nonces() -> None:
    store, _clock = make_store()

    def create(index: int) -> tuple[str, str]:
        grant = store.request("repo:read", f"user-{index}")
        return grant.approval.id, grant.nonce

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(create, range(50)))
    assert len({approval_id for approval_id, _nonce in results}) == 50
    assert len({nonce for _approval_id, nonce in results}) == 50
    assert len(store.list()) == 50
    assert all(item.status == "pending" for item in store.list())
    assert APPROVAL_STATUSES == {"pending", "approved", "denied", "expired", "used"}
