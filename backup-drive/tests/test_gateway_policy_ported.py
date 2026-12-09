"""Ported policy/approval assertions for the backup-drive HTTP gateway.

Each test maps one semantic from the retired ``gateway/`` library
(``gateway/policy.py``, ``gateway/approvals.py``) to its real equivalent in
backup-drive code today: ``gateway_contract`` scopes, ``gateway_store``
decide/consume, and ``gateway_api`` guards. Semantics without a backup-drive
equivalent are listed in ``docs/adr-gateway-winner.md`` section 5 and are
deliberately not tested here.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

import gateway_contract as contract
from gateway_store import MemoryGatewayStore, check_consume

TOKEN = "gateway-test-token"
PROJECT = "personal/alpha"
OTHER_PROJECT = "personal/beta"
SESSION = "ses_abc123"
OTHER_SESSION = "ses_def456"
PARAMS: dict[str, Any] = {"max_output_tokens": 256}
INPUT: dict[str, Any] = {"prompt": "summarize the workspace"}
NONCE = "test-nonce-value"


def _params_hash(params: dict[str, Any]) -> str:
    return contract.sha256_text(contract.canonical_json(params))


def _input_sha() -> str:
    return _params_hash(INPUT)


def _approval_record(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "approval_id": "apr_ported0001",
        "kind": "session_prompt",
        "scope": "session:prompt",
        "project_id": PROJECT,
        "session_id": SESSION,
        "params_hash": _params_hash(PARAMS),
        "input_sha256": _input_sha(),
        "status": "pending",
        "requested_by": "telegram:user:abc",
        "nonce_hash": contract.sha256_text(NONCE),
        "requested_at": contract.to_iso(),
        "expires_at": contract.iso_after(300),
        "approved_by": None,
        "approved_at": None,
        "used_at": None,
        "used_by_job_id": None,
        "version": 1,
    }
    record.update(overrides)
    return record


def _seeded_store(**overrides: Any) -> tuple[MemoryGatewayStore, dict[str, Any]]:
    store = MemoryGatewayStore()
    record = _approval_record(**overrides)
    store.create_approval(record)
    return store, record


def _consume_kwargs(**overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "nonce_hash": contract.sha256_text(NONCE),
        "job_id": "job_ported0001",
        "kind": "session_prompt",
        "project_id": PROJECT,
        "session_id": SESSION,
        "scope": "session:prompt",
        "params_hash": _params_hash(PARAMS),
        "input_sha256": _input_sha(),
    }
    kwargs.update(overrides)
    return kwargs


def _decide(store: MemoryGatewayStore, approval_id: str, decision: str = "approved") -> str:
    outcome, _record = store.decide_approval(
        approval_id,
        decision=decision,
        nonce_hash=contract.sha256_text(NONCE),
        actor="operator",
    )
    return outcome


# ---------------------------------------------------------------------------
# Contract scopes: reads need no approval; unknown scopes are rejected.
# Library equivalents: PolicyEngine read default, REASON_UNKNOWN_SCOPE.
# ---------------------------------------------------------------------------


def test_read_scopes_are_known_and_disjoint_from_execute():
    for scope in sorted(contract.READ_SCOPES):
        assert contract.validate_scope(scope) == scope
    assert contract.READ_SCOPES & contract.EXECUTE_SCOPES == frozenset()


def test_unknown_scopes_are_rejected_and_known_scopes_normalised():
    for scope in ("", "  ", "git:status", "repo:push", "read:*", None):
        assert contract.validate_scope(scope) is None, scope
    assert contract.validate_scope(" REPO:READ ") == "repo:read"


def test_execute_scope_set_matches_library_canonical_set():
    assert contract.EXECUTE_SCOPES == frozenset(
        {
            "session:prompt",
            "session:create",
            "job:enqueue",
            "browser:job",
            "repo:write",
            "deploy",
            "shell",
        }
    )
    for scope in sorted(contract.EXECUTE_SCOPES):
        assert contract.validate_scope(scope) == scope


# ---------------------------------------------------------------------------
# Project allowlist and traversal.
# Library equivalents: allowed_projects / is_project_denied / path checks.
# ---------------------------------------------------------------------------


def test_allowed_projects_parses_env_allowlist():
    env = {"GATEWAY_PROJECTS": "personal/alpha, z2/beta;personal/gamma"}
    allowed = contract.allowed_projects(env)
    assert allowed == frozenset({"personal/alpha", "z2/beta", "personal/gamma"})
    assert PROJECT in allowed
    assert "personal/other" not in allowed


def test_allowed_projects_empty_env_denies_all():
    assert contract.allowed_projects({}) == frozenset()
    assert contract.allowed_projects({"GATEWAY_PROJECTS": ""}) == frozenset()


def test_project_id_traversal_and_absolute_paths_rejected():
    for bad in ("", "../etc", "personal/../etc", "/personal/alpha", "personal\\alpha", "personal/alpha/"):
        assert contract.validate_project_id(bad) is None, bad
    assert contract.validate_project_id(PROJECT) == PROJECT


# ---------------------------------------------------------------------------
# Approval lifecycle in MemoryGatewayStore.
# Library equivalents: ApprovalStore.approve/deny/consume semantics.
# ---------------------------------------------------------------------------


def test_decide_then_consume_happy_path():
    store, record = _seeded_store()
    assert _decide(store, record["approval_id"]) == "ok"
    approved = store.get_approval(record["approval_id"])
    assert approved is not None and approved["status"] == "approved"

    outcome, used = store.consume_approval(record["approval_id"], **_consume_kwargs())
    assert outcome == "ok"
    assert used is not None and used["status"] == "used"
    assert used["used_by_job_id"] == "job_ported0001"


def test_consume_wrong_nonce_is_invalid_and_does_not_burn():
    store, record = _seeded_store()
    assert _decide(store, record["approval_id"]) == "ok"

    outcome, _ = store.consume_approval(
        record["approval_id"],
        **_consume_kwargs(nonce_hash=contract.sha256_text("wrong-nonce")),
    )
    assert outcome == "invalid_nonce"
    stored = store.get_approval(record["approval_id"])
    assert stored is not None and stored["status"] == "approved"

    outcome, _ = store.consume_approval(record["approval_id"], **_consume_kwargs())
    assert outcome == "ok"


def test_consume_is_single_use_replay_returns_used():
    store, record = _seeded_store()
    assert _decide(store, record["approval_id"]) == "ok"
    first, _ = store.consume_approval(record["approval_id"], **_consume_kwargs())
    second, _ = store.consume_approval(
        record["approval_id"], **_consume_kwargs(job_id="job_ported0002")
    )
    assert first == "ok"
    assert second == "used"


def test_consume_binding_mismatch_scope_project_session_params_input():
    variants = (
        {"scope": "session:create"},
        {"project_id": OTHER_PROJECT},
        {"session_id": OTHER_SESSION},
        {"kind": "browser_job"},
        {"params_hash": _params_hash({"max_output_tokens": 512})},
        {"input_sha256": _params_hash({"prompt": "different"})},
    )
    for variant in variants:
        store, record = _seeded_store()
        assert _decide(store, record["approval_id"]) == "ok"
        outcome, _ = store.consume_approval(
            record["approval_id"], **_consume_kwargs(**variant)
        )
        assert outcome == "scope_mismatch", variant
        stored = store.get_approval(record["approval_id"])
        assert stored is not None and stored["status"] == "approved", variant


def test_consume_requires_approved_state():
    store, record = _seeded_store()
    outcome, _ = store.consume_approval(record["approval_id"], **_consume_kwargs())
    assert outcome == "not_approved"
    stored = store.get_approval(record["approval_id"])
    assert stored is not None and stored["status"] == "pending"


def test_decide_wrong_nonce_then_single_use_decision():
    store, record = _seeded_store()
    outcome, _ = store.decide_approval(
        record["approval_id"],
        decision="approved",
        nonce_hash=contract.sha256_text("wrong-nonce"),
        actor="operator",
    )
    assert outcome == "invalid_nonce"
    stored = store.get_approval(record["approval_id"])
    assert stored is not None and stored["status"] == "pending"

    assert _decide(store, record["approval_id"]) == "ok"
    assert _decide(store, record["approval_id"], decision="denied") == "not_pending"


def test_expired_approval_cannot_be_decided_or_consumed():
    past = contract.to_iso(contract.utcnow() - timedelta(seconds=10))
    store, record = _seeded_store(expires_at=past)
    assert _decide(store, record["approval_id"]) == "expired"

    store2, record2 = _seeded_store(status="approved", expires_at=past)
    outcome, _ = store2.consume_approval(record2["approval_id"], **_consume_kwargs())
    assert outcome == "expired"


def test_check_consume_preview_rejects_without_consuming():
    store, record = _seeded_store()
    assert _decide(store, record["approval_id"]) == "ok"
    approval = store.get_approval(record["approval_id"])
    assert approval is not None

    outcome, preview = check_consume(approval, **_consume_kwargs(job_id=""))
    assert outcome == "ok"
    assert preview is not None and preview["status"] == "used"

    stored = store.get_approval(record["approval_id"])
    assert stored is not None and stored["status"] == "approved"

    missing, missing_record = check_consume(None, **_consume_kwargs())
    assert missing == "not_found"
    assert missing_record is None


# ---------------------------------------------------------------------------
# HTTP guards. Library equivalents: read_only default-deny for execute,
# approval required for execute, flag-off gateway.
# ---------------------------------------------------------------------------

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import gateway_store  # noqa: E402
import registry  # noqa: E402
from tests.fakes import FakeQueueProvider  # noqa: E402

EXECUTE_BODY: dict[str, Any] = {
    "kind": "session_prompt",
    "project_id": PROJECT,
    "session_id": SESSION,
    "scope": "session:prompt",
    "params": dict(PARAMS),
    "input": dict(INPUT),
    "idempotency_key": "idem:ported:000000000001",
    "requested_by": "telegram:user:abc",
}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("GATEWAY_PROJECTS", PROJECT)
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    gateway_store.reset_store()
    queue = FakeQueueProvider()
    monkeypatch.setattr(registry, "get_queue_provider", lambda *a, **k: queue)
    test_client = TestClient(api.app)
    test_client.queue = queue  # type: ignore[attr-defined]
    yield test_client
    gateway_store.reset_store()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_execute_disabled_without_allow_execute(client, monkeypatch):
    monkeypatch.setenv("GATEWAY_ALLOW_EXECUTE", "0")
    monkeypatch.setenv("GATEWAY_READ_ONLY", "0")
    response = client.post("/api/gateway/jobs", headers=_headers(), json=dict(EXECUTE_BODY))
    assert response.status_code == 403, response.text
    assert response.json().get("error") == "execute_disabled"
    assert client.queue.enqueued == []


def test_execute_disabled_in_read_only_mode_even_when_allowed(client, monkeypatch):
    monkeypatch.setenv("GATEWAY_ALLOW_EXECUTE", "1")
    monkeypatch.setenv("GATEWAY_READ_ONLY", "1")
    response = client.post("/api/gateway/jobs", headers=_headers(), json=dict(EXECUTE_BODY))
    assert response.status_code == 403, response.text
    assert response.json().get("error") == "execute_disabled"
    assert client.queue.enqueued == []


def test_execute_requires_approval_id_and_nonce(client, monkeypatch):
    monkeypatch.setenv("GATEWAY_ALLOW_EXECUTE", "1")
    monkeypatch.setenv("GATEWAY_READ_ONLY", "0")
    response = client.post("/api/gateway/jobs", headers=_headers(), json=dict(EXECUTE_BODY))
    assert response.status_code == 403, response.text
    assert response.json().get("error") == "approval_required"
    assert client.queue.enqueued == []


def test_read_routes_return_503_when_gateway_flag_off(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "0")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    gateway_store.reset_store()
    c = TestClient(api.app)
    for path in ("/api/gateway/projects", "/api/gateway/sessions", "/api/gateway/status"):
        response = c.get(path, headers=_headers())
        assert response.status_code == 503, (path, response.text)
        assert response.json().get("error") == "gateway_disabled"
    gateway_store.reset_store()
