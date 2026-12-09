from __future__ import annotations

import itertools
import json
from datetime import datetime, timedelta, timezone

import pytest

from gateway.approvals import ApprovalStore
from gateway.bridges.base import (
    EXECUTE_SCOPES,
    READ_SCOPES,
    BaseBridge,
    NullBridge,
)
from gateway.bridges.telegram import TelegramBridge
from gateway.config import GatewayConfig
from gateway.errors import ApprovalRequired, PolicyDenied
from gateway.policy import (
    DEFAULT_DENIED_PROJECTS,
    Policy,
    PolicyEngine,
    REASON_APPROVAL_CONSUMED,
    REASON_APPROVAL_EXPIRED,
    REASON_APPROVAL_ID_REQUIRED,
    REASON_APPROVAL_INVALID,
    REASON_APPROVAL_NONCE_REQUIRED,
    REASON_APPROVAL_REQUIRED,
    REASON_APPROVAL_SCOPE_MISMATCH,
    REASON_APPROVAL_USED,
    REASON_APPROVALS_UNAVAILABLE,
    REASON_ALLOWED,
    REASON_BRIDGE_CAPABILITY,
    REASON_BRIDGE_DISABLED,
    REASON_BRIDGE_SCOPE,
    REASON_BRIDGE_UNKNOWN,
    REASON_DEPLOY_FORBIDDEN,
    REASON_PROJECT_DENIED,
    REASON_READ_ALLOWLISTED,
    REASON_READ_DENIED,
    REASON_READ_ONLY,
    REASON_SHELL_FORBIDDEN,
    REASON_UNKNOWN_SCOPE,
    decision_to_dict,
)


class FakeClock:
    def __init__(self) -> None:
        self.moment = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment += timedelta(seconds=seconds)


def nonce_factory():
    counter = itertools.count(1)
    return lambda: f"nonce-{next(counter)}-test"


def make_store(ttl_seconds: int = 60) -> tuple[ApprovalStore, FakeClock]:
    clock = FakeClock()
    return (
        ApprovalStore(clock=clock, ttl_seconds=ttl_seconds, token_factory=nonce_factory()),
        clock,
    )


def reader(name: str = "reader", **kwargs) -> BaseBridge:
    return BaseBridge(name, kind="test", enabled=True, capabilities=READ_SCOPES, **kwargs)


def test_all_read_scopes_are_allowed_by_default() -> None:
    policy = PolicyEngine()
    for scope in sorted(READ_SCOPES):
        decision = policy.authorize(scope)
        assert decision.allowed is True, scope
        assert decision.reason == REASON_ALLOWED
        assert decision.requires_approval is False


def test_unknown_scopes_are_denied_and_scope_is_normalised() -> None:
    policy = PolicyEngine()
    for scope in ("", "  ", "git:status", "repo:push", "read:*", "repo:read:../../"):
        decision = policy.authorize(scope)
        assert decision.allowed is False
        assert decision.reason == REASON_UNKNOWN_SCOPE

    allowed = policy.authorize(" REPO:READ ")
    assert allowed.allowed is True
    assert allowed.scope == "repo:read"


def test_bridge_capabilities_are_enforced() -> None:
    policy = PolicyEngine(enabled_bridges={"reader": reader()})
    assert policy.authorize("repo:read", bridge="reader").allowed is True
    assert policy.authorize("repo:read", bridge=reader()).allowed is True

    partial = BaseBridge("partial", enabled=True, capabilities={"repo:read"})
    assert policy.authorize("repo:read", bridge=partial).allowed is True
    denied = policy.authorize("docs:read", bridge=partial)
    assert denied.allowed is False
    assert denied.reason == REASON_BRIDGE_SCOPE

    missing = policy.authorize("repo:read", bridge="missing")
    assert missing.allowed is False
    assert missing.reason == REASON_BRIDGE_UNKNOWN

    assert policy.authorize("repo:read", bridge=NullBridge()).reason == REASON_BRIDGE_DISABLED
    assert policy.authorize("repo:read", bridge=object()).reason == REASON_BRIDGE_UNKNOWN


def test_disabled_bridge_denies_even_if_lookalike_is_enabled() -> None:
    policy = PolicyEngine()
    disabled = BaseBridge("tg", enabled=False, capabilities=READ_SCOPES)
    decision = policy.authorize("repo:read", bridge=disabled)
    assert decision.allowed is False
    assert decision.reason == REASON_BRIDGE_DISABLED

    registry_policy = PolicyEngine(enabled_bridges={"tg": disabled})
    lookalike = BaseBridge("tg", enabled=True, capabilities=READ_SCOPES)
    assert registry_policy.authorize("repo:read", bridge=lookalike).reason == REASON_BRIDGE_DISABLED
    assert registry_policy.authorize("repo:read", bridge="tg").reason == REASON_BRIDGE_DISABLED


def test_read_default_deny_allowlist_and_bridge_capability() -> None:
    policy = PolicyEngine(default_read_allow=False)
    denied = policy.authorize("repo:read")
    assert denied.allowed is False
    assert denied.reason == REASON_READ_DENIED

    allowlisted = PolicyEngine(default_read_allow=False, read_allowlist={"docs:read"})
    assert allowlisted.authorize("docs:read").allowed is True
    assert allowlisted.authorize("docs:read").reason == REASON_READ_ALLOWLISTED
    assert allowlisted.authorize("repo:read").allowed is False

    bridged = PolicyEngine(default_read_allow=False, enabled_bridges={"reader": reader()})
    decision = bridged.authorize("repo:read", bridge="reader")
    assert decision.allowed is True
    assert decision.reason == REASON_BRIDGE_CAPABILITY


def test_project_allowlist_and_callable() -> None:
    policy = PolicyEngine(allowed_projects={"personal/alpha"})
    assert policy.authorize("repo:read", project_id="personal/alpha").allowed is True
    assert policy.authorize("repo:read", project_id="z2/beta").reason == REASON_PROJECT_DENIED
    assert policy.authorize("repo:read").allowed is True

    callable_policy = PolicyEngine(allowed_projects=lambda project: project.startswith("personal/"))
    assert callable_policy.authorize("repo:read", project_id="personal/beta").allowed is True
    assert callable_policy.authorize("repo:read", project_id="z2/beta").allowed is False

    failing = PolicyEngine(allowed_projects=lambda _project: 1 / 0)
    assert failing.authorize("repo:read", project_id="personal/alpha").reason == REASON_PROJECT_DENIED


def test_distributed_config_is_denied_for_every_scope_and_approval_is_not_burned() -> None:
    store, _clock = make_store()
    policy = PolicyEngine(store, read_only=False)
    assert "z2/distributed-config" in DEFAULT_DENIED_PROJECTS

    for scope in ("repo:read", "session:list", "event:read"):
        decision = policy.authorize(scope, project_id="z2/distributed-config")
        assert decision.allowed is False
        assert decision.reason == REASON_PROJECT_DENIED

    for variant in (
        " Z2/Distributed-Config/ ",
        "z2\\distributed-config",
        "/z2/distributed-config",
    ):
        assert policy.authorize("repo:read", project_id=variant).reason == REASON_PROJECT_DENIED

    grant = store.create("repo:write", "alice", project_id="z2/distributed-config")
    store.approve(grant.approval.id, "bob")
    decision = policy.authorize(
        "repo:write",
        project_id="z2/distributed-config",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert decision.allowed is False
    assert decision.reason == REASON_PROJECT_DENIED
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]


def test_custom_denied_projects_and_config_exclusions() -> None:
    policy = PolicyEngine(denied_projects={"personal/secret"})
    assert policy.authorize("repo:read", project_id="personal/secret").reason == REASON_PROJECT_DENIED
    assert policy.authorize("repo:read", project_id="personal/alpha").allowed is True

    config = GatewayConfig(excluded_projects=("infra/private",))
    configured = PolicyEngine(config=config)
    assert configured.authorize("repo:read", project_id="infra/private").reason == REASON_PROJECT_DENIED
    assert configured.authorize("repo:read", project_id="infra/gamma").allowed is True
    assert configured.is_project_denied("z2/distributed-config") is True


def test_read_only_config_denies_execute_even_with_valid_approval() -> None:
    store, _clock = make_store()
    grant = store.create("session:prompt", "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")

    policy = PolicyEngine(store)
    assert policy.read_only is True
    decision = policy.authorize(
        "session:prompt",
        project_id="personal/alpha",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert decision.allowed is False
    assert decision.reason == REASON_READ_ONLY
    assert decision.requires_approval is False
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]

    assert Policy(GatewayConfig()).read_only is True
    assert Policy(GatewayConfig()).authorize("session:prompt", approval_id="x", nonce="y").reason == REASON_READ_ONLY

    writable = PolicyEngine(store, read_only=False)
    allowed = writable.authorize(
        "session:prompt",
        project_id="personal/alpha",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert allowed.allowed is True
    assert allowed.reason == REASON_APPROVAL_CONSUMED


@pytest.mark.parametrize("scope", sorted(EXECUTE_SCOPES - {"shell"}))
def test_read_only_config_denies_every_execute_scope(scope: str) -> None:
    store, _clock = make_store()
    grant = store.create(scope, "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")
    policy = PolicyEngine(store)
    decision = policy.authorize(
        scope,
        project_id="personal/alpha",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert decision.allowed is False
    assert decision.reason == REASON_READ_ONLY
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]


def test_config_read_only_false_enables_approval_path() -> None:
    store, _clock = make_store()
    grant = store.create("session:create", "alice", project_id="z2/beta")
    store.approve(grant.approval.id, "bob")
    config = GatewayConfig(read_only=False)
    policy = PolicyEngine(store, config=config)
    assert policy.read_only is False
    decision = policy.authorize(
        "session:create",
        project_id="z2/beta",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert decision.allowed is True


def test_deploy_requires_explicit_future_policy() -> None:
    store, _clock = make_store()
    grant = store.create("deploy", "alice", project_id="infra/gamma")
    store.approve(grant.approval.id, "bob")
    policy = PolicyEngine(store, read_only=False)
    decision = policy.authorize(
        "deploy",
        project_id="infra/gamma",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert decision.allowed is False
    assert decision.reason == REASON_DEPLOY_FORBIDDEN
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]

    explicit = PolicyEngine(store, read_only=False, allow_deploy=True)
    allowed = explicit.authorize(
        "deploy",
        project_id="infra/gamma",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert allowed.allowed is True
    assert allowed.reason == REASON_APPROVAL_CONSUMED


def test_shell_is_always_denied_and_never_consumes_approval() -> None:
    store, _clock = make_store()
    grant = store.create("shell", "alice")
    store.approve(grant.approval.id, "bob")
    policy = PolicyEngine(store, read_only=False, allow_deploy=True)

    for decision in (
        policy.authorize("shell"),
        policy.authorize("shell", approval_id=grant.approval.id, nonce=grant.nonce),
    ):
        assert decision.allowed is False
        assert decision.reason == REASON_SHELL_FORBIDDEN
        assert decision.requires_approval is False
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]


def test_execute_without_approval_and_missing_parts() -> None:
    policy = PolicyEngine(read_only=False)
    for scope in sorted(EXECUTE_SCOPES - {"shell", "deploy"}):
        decision = policy.authorize(scope)
        assert decision.allowed is False
        assert decision.reason == REASON_APPROVALS_UNAVAILABLE
        assert decision.requires_approval is True

    store, _clock = make_store()
    policy = PolicyEngine(store, read_only=False)
    no_approval = policy.authorize("session:prompt")
    assert no_approval.reason == REASON_APPROVAL_REQUIRED
    assert no_approval.requires_approval is True

    only_id = policy.authorize("session:prompt", approval_id="apr_x")
    assert only_id.reason == REASON_APPROVAL_NONCE_REQUIRED
    assert only_id.requires_approval is True

    only_nonce = policy.authorize("session:prompt", nonce="nonce")
    assert only_nonce.reason == REASON_APPROVAL_ID_REQUIRED
    assert only_nonce.requires_approval is True


def test_execute_valid_approval_is_consumed_once() -> None:
    store, _clock = make_store()
    grant = store.create("session:prompt", "alice", project_id="personal/alpha", session_id="s1")
    store.approve(grant.approval.id, "bob")
    policy = PolicyEngine(store, read_only=False)

    decision = policy.authorize(
        "session:prompt",
        project_id="personal/alpha",
        session_id="s1",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
        actor="carol",
    )
    assert decision.allowed is True
    assert decision.reason == REASON_APPROVAL_CONSUMED
    assert decision.requires_approval is False
    assert decision.approval_id == grant.approval.id

    replay = policy.authorize(
        "session:prompt",
        project_id="personal/alpha",
        session_id="s1",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert replay.allowed is False
    assert replay.reason == REASON_APPROVAL_USED
    assert replay.requires_approval is True


def test_pending_wrong_nonce_and_expired_approvals() -> None:
    store, clock = make_store(ttl_seconds=10)
    policy = PolicyEngine(store, read_only=False)

    pending = store.create("repo:write", "alice", project_id="personal/alpha")
    assert (
        policy.authorize(
            "repo:write",
            project_id="personal/alpha",
            approval_id=pending.approval.id,
            nonce=pending.nonce,
        ).reason
        == REASON_APPROVAL_INVALID
    )

    grant = store.create("repo:write", "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")
    wrong = policy.authorize(
        "repo:write",
        project_id="personal/alpha",
        approval_id=grant.approval.id,
        nonce="wrong-nonce",
    )
    assert wrong.allowed is False
    assert wrong.reason == REASON_APPROVAL_INVALID
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]

    clock.advance(10)
    expired = policy.authorize(
        "repo:write",
        project_id="personal/alpha",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert expired.allowed is False
    assert expired.reason == REASON_APPROVAL_EXPIRED
    assert store.get(grant.approval.id).status == "expired"  # type: ignore[union-attr]


def test_approval_scope_and_target_mismatch() -> None:
    store, _clock = make_store()
    grant = store.create("repo:write", "alice", project_id="personal/alpha", session_id="s1")
    store.approve(grant.approval.id, "bob")
    policy = PolicyEngine(store, read_only=False)

    mismatch_scope = policy.authorize(
        "session:prompt",
        project_id="personal/alpha",
        session_id="s1",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert mismatch_scope.reason == REASON_APPROVAL_SCOPE_MISMATCH
    mismatch_project = policy.authorize(
        "repo:write",
        project_id="z2/beta",
        session_id="s1",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert mismatch_project.reason == REASON_APPROVAL_SCOPE_MISMATCH
    mismatch_session = policy.authorize(
        "repo:write",
        project_id="personal/alpha",
        session_id="s2",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert mismatch_session.reason == REASON_APPROVAL_SCOPE_MISMATCH
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]

    exact = policy.authorize(
        "repo:write",
        project_id="personal/alpha",
        session_id="s1",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert exact.allowed is True


def test_bridge_capability_limits_execute_even_with_approval() -> None:
    store, clock = make_store()
    grant = store.create("session:prompt", "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")
    telegram = TelegramBridge(enabled=True)
    policy = PolicyEngine(store, read_only=False, enabled_bridges={"telegram": telegram})
    decision = policy.authorize(
        "session:prompt",
        bridge="telegram",
        project_id="personal/alpha",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert decision.allowed is False
    assert decision.reason == REASON_BRIDGE_SCOPE
    assert store.get(grant.approval.id).status == "approved"  # type: ignore[union-attr]

    execute_bridge = BaseBridge("worker", enabled=True, capabilities={"session:prompt"})
    allowed = PolicyEngine(
        store,
        read_only=False,
        enabled_bridges={"worker": execute_bridge},
    ).authorize(
        "session:prompt",
        bridge="worker",
        project_id="personal/alpha",
        approval_id=grant.approval.id,
        nonce=grant.nonce,
    )
    assert allowed.allowed is True


def test_check_and_require_aliases() -> None:
    store, _clock = make_store()
    policy = PolicyEngine(store, read_only=False)
    assert Policy is PolicyEngine
    assert policy.check("repo:read").allowed is True

    grant = store.create("session:prompt", "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")
    decision = policy.check(
        "session:prompt",
        project_id="personal/alpha",
        approval=grant,
    )
    assert decision.allowed is True

    tuple_grant = store.create("session:create", "alice", project_id="personal/alpha")
    store.approve(tuple_grant.approval.id, "bob")
    assert policy.check(
        "session:create",
        project_id="personal/alpha",
        approval=(tuple_grant.approval.id, tuple_grant.nonce),
    ).allowed is True

    denied = policy.require("repo:read")
    assert denied.allowed is True
    with pytest.raises(ApprovalRequired):
        policy.require("job:enqueue", project_id="personal/alpha")
    with pytest.raises(PolicyDenied):
        policy.require("shell")
    with pytest.raises(PolicyDenied):
        policy.require("git:status")


def test_require_read_only_raises_policy_denied() -> None:
    store, _clock = make_store()
    policy = PolicyEngine(store)
    with pytest.raises(PolicyDenied):
        policy.require("session:prompt", approval_id="x", nonce="y")


def test_policy_decisions_are_json_serialisable_without_secrets() -> None:
    store, _clock = make_store()
    grant = store.create("session:prompt", "alice", project_id="personal/alpha")
    store.approve(grant.approval.id, "bob")
    policy = PolicyEngine(store, read_only=False)

    for decision in (
        policy.authorize("repo:read"),
        policy.authorize("unknown"),
        policy.authorize(
            "session:prompt",
            project_id="personal/alpha",
            approval_id=grant.approval.id,
            nonce=grant.nonce,
        ),
    ):
        payload = decision_to_dict(decision)
        encoded = json.dumps(payload)
        assert grant.nonce not in encoded
        assert set(payload) == {"allowed", "requires_approval", "scope", "reason", "approval_id"}


def test_enabled_bridges_snapshot_and_requires_approval_helper() -> None:
    bridge = reader()
    policy = PolicyEngine(enabled_bridges={"reader": bridge})
    snapshot = policy.enabled_bridges
    snapshot["injected"] = bridge  # type: ignore[assignment]
    assert "injected" not in policy.enabled_bridges

    assert policy.requires_approval("session:prompt") is True
    assert policy.requires_approval("shell") is False
    assert policy.requires_approval("repo:read") is False
    assert policy.requires_approval("bogus") is False
