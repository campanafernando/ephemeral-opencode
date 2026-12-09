"""Executable specs for the P0 approval/idempotency behavior.

Every test below describes behavior that ``docs/gateway-api-celery.md``
requires and the ``backup-drive`` gateway now implements:

1. execute jobs are gated by an approval bound to
   ``kind/project/session/scope/params_hash/input_hash``;
2. changing the job body after approval invalidates that approval;
3. approve/deny is an atomic, single-use decision (race and replay);
4. an executor result that already dispatched a side effect is never retried
   blindly; an unknown outcome becomes ``uncertain``;
5. ``create_job`` never returns ``duplicate`` with an empty/missing ``job_id``.

No real Redis, Celery, network or executor is used.
"""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Mapping

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from starlette.requests import Request  # noqa: E402

import api  # noqa: E402
import gateway_api  # noqa: E402
import gateway_contract as contract  # noqa: E402
import gateway_store  # noqa: E402
import gateway_tasks  # noqa: E402
import registry  # noqa: E402
from gateway_executors import ExecutorResult  # noqa: E402
from gateway_store import MemoryGatewayStore, RedisGatewayStore  # noqa: E402
from tests.fakes import FakeQueueProvider  # noqa: E402

TOKEN = "gateway-test-token"
PROJECT = "personal/alpha"
OTHER_PROJECT = "personal/beta"
SESSION = "ses_abc123"
OTHER_SESSION = "ses_def456"
PARAMS = {"max_output_tokens": 256}
INPUT = {"prompt": "summarize the workspace"}
INPUT_SHA = contract.sha256_text(contract.canonical_json(INPUT))


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("GATEWAY_PROJECTS", f"{PROJECT},{OTHER_PROJECT}")
    monkeypatch.setenv("GATEWAY_STORE", "memory")
    # Execute kinds are opt-in and only allowed when the gateway is writable.
    monkeypatch.setenv("GATEWAY_ALLOW_EXECUTE", "1")
    monkeypatch.setenv("GATEWAY_READ_ONLY", "0")
    gateway_store.reset_store()
    queue = FakeQueueProvider()
    monkeypatch.setattr(registry, "get_queue_provider", lambda *a, **k: queue)
    test_client = TestClient(api.app)
    test_client.queue = queue  # type: ignore[attr-defined]
    test_client.store = gateway_store.get_store()  # type: ignore[attr-defined]
    yield test_client
    gateway_store.reset_store()


def _approval_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "session_prompt",
        "scope": "session:prompt",
        "project_id": PROJECT,
        "session_id": SESSION,
        "params": dict(PARAMS),
        "input_sha256": INPUT_SHA,
        "requested_by": "telegram:user:abc",
        "ttl_seconds": 300,
    }
    body.update(overrides)
    return body


def _execute_job(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "session_prompt",
        "project_id": PROJECT,
        "session_id": SESSION,
        "scope": "session:prompt",
        "params": dict(PARAMS),
        "input": dict(INPUT),
        "idempotency_key": "idem:exec:0000000000000001",
        "requested_by": "telegram:user:abc",
    }
    body.update(overrides)
    return body


def _create_approval(client: TestClient, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
    response = client.post(
        "/api/gateway/approvals",
        headers=_headers(),
        json=dict(body or _approval_body()),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _approve(client: TestClient, created: Mapping[str, Any]) -> dict[str, Any]:
    response = client.post(
        f"/api/gateway/approvals/{created['approval_id']}/approve",
        headers=_headers(),
        json={"nonce": created["nonce"], "approver": "operator"},
    )
    assert response.status_code == 200, response.text
    return response.json()["approval"]


# ---------------------------------------------------------------------------
# 1. execute jobs require an approval bound to the exact job target
# ---------------------------------------------------------------------------


def test_execute_job_without_approval_is_rejected(client):
    response = client.post("/api/gateway/jobs", headers=_headers(), json=_execute_job())

    assert response.status_code == 403, response.text
    assert response.json().get("error") == "approval_required", response.text
    assert client.queue.enqueued == []


def test_execute_kinds_require_allow_execute_and_writable_mode(client, monkeypatch):
    created = _create_approval(client)
    _approve(client, created)

    for allow_execute, read_only in (("0", "0"), ("1", "1")):
        monkeypatch.setenv("GATEWAY_ALLOW_EXECUTE", allow_execute)
        monkeypatch.setenv("GATEWAY_READ_ONLY", read_only)
        body = _execute_job()
        body["approval_id"] = created["approval_id"]
        body["approval_nonce"] = created["nonce"]
        response = client.post("/api/gateway/jobs", headers=_headers(), json=body)

        assert response.status_code == 403, response.text
        assert response.json().get("error") == "execute_disabled", response.text

    # Fail-closed: nothing was enqueued, created, or consumed.
    assert client.queue.enqueued == []
    assert client.store.list_jobs() == []
    stored = client.store.get_approval(created["approval_id"])
    assert stored is not None
    assert stored["status"] == "approved"
    assert stored["used_by_job_id"] is None


def test_approval_records_kind_project_session_scope_and_hashes(client):
    created = _create_approval(client)

    assert created.get("kind") == "session_prompt"
    stored = client.store.get_approval(created["approval_id"])
    assert stored is not None
    assert stored.get("kind") == "session_prompt"
    assert stored.get("project_id") == PROJECT
    assert stored.get("session_id") == SESSION
    assert stored.get("scope") == "session:prompt"
    assert stored.get("params_hash") == contract.sha256_text(contract.canonical_json(PARAMS))
    assert stored.get("input_sha256") == INPUT_SHA


@pytest.mark.parametrize(
    "override",
    [
        {"kind": "browser_job", "scope": "browser:job"},
        {"project_id": OTHER_PROJECT},
        {"session_id": OTHER_SESSION},
        {"scope": "session:create"},
        {"params": {"max_output_tokens": 512}},
        {"input": {"prompt": "a different prompt"}},
    ],
    ids=["kind", "project", "session", "scope", "params", "input"],
)
def test_job_with_approval_for_different_binding_is_rejected(client, override):
    created = _create_approval(client)
    _approve(client, created)

    body = _execute_job(**override)
    body["approval_id"] = created["approval_id"]
    body["approval_nonce"] = created["nonce"]

    response = client.post("/api/gateway/jobs", headers=_headers(), json=body)

    assert response.status_code == 403, response.text
    assert response.json().get("error") in {
        "approval_scope_mismatch",
        "approval_invalid",
    }, response.text
    assert response.json().get("error") != "not_supported"
    assert client.queue.enqueued == []


# ---------------------------------------------------------------------------
# 2. changing the body after approval invalidates it
# ---------------------------------------------------------------------------


def test_changing_job_body_after_approval_invalidates_approval(client):
    created = _create_approval(client)
    _approve(client, created)

    approved_body = _execute_job()
    approved_body["approval_id"] = created["approval_id"]
    approved_body["approval_nonce"] = created["nonce"]
    first = client.post("/api/gateway/jobs", headers=_headers(), json=approved_body)

    assert first.status_code == 202, first.text
    assert len(client.queue.enqueued) == 1
    consumed = client.store.get_approval(created["approval_id"])
    assert consumed is not None
    assert consumed["status"] == "used"

    changed = _execute_job(
        params={"max_output_tokens": 512},
        idempotency_key="idem:exec:0000000000000002",
    )
    changed["approval_id"] = created["approval_id"]
    changed["approval_nonce"] = created["nonce"]
    second = client.post("/api/gateway/jobs", headers=_headers(), json=changed)

    assert second.status_code in {403, 409}, second.text
    assert second.json().get("error") in {
        "approval_used",
        "approval_scope_mismatch",
    }, second.text
    assert len(client.queue.enqueued) == 1


# ---------------------------------------------------------------------------
# 3. approve/deny is an atomic, single-use decision (race + replay)
# ---------------------------------------------------------------------------


class _BarrierDecisionStore(MemoryGatewayStore):
    """Force two decision reads to observe ``pending`` before either writes."""

    def __init__(self) -> None:
        super().__init__()
        self._barrier = threading.Barrier(2, timeout=5)
        self.block = True

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        record = super().get_approval(approval_id)
        if self.block:
            try:
                self._barrier.wait()
            except threading.BrokenBarrierError:
                pass
        return record


def _approval_record(
    approval_id: str,
    nonce: str,
    *,
    status: str = "pending",
) -> dict[str, Any]:
    now = contract.utcnow()
    return {
        "schema": contract.APPROVAL_SCHEMA,
        "approval_id": approval_id,
        "kind": "session_prompt",
        "scope": "session:prompt",
        "project_id": PROJECT,
        "session_id": SESSION,
        "params_hash": contract.sha256_text(contract.canonical_json(PARAMS)),
        "input_sha256": INPUT_SHA,
        "status": status,
        "requested_by": "telegram:user:abc",
        "nonce_hash": contract.sha256_text(nonce),
        "requested_at": contract.to_iso(now),
        "expires_at": contract.iso_after(300, now=now),
        "approved_by": None,
        "approved_at": None,
        "used_at": None,
        "used_by_job_id": None,
        "version": 1,
    }


def _seed_approval(
    store: MemoryGatewayStore,
    *,
    approval_id: str,
    nonce: str,
    status: str = "pending",
) -> dict[str, Any]:
    approval = _approval_record(approval_id, nonce, status=status)
    store.create_approval(approval)
    return approval


def _decision_request(nonce: str) -> Request:
    payload = json.dumps({"nonce": nonce, "approver": "operator"}).encode()
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if delivered:
            return {"type": "http.disconnect"}
        delivered = True
        return {"type": "http.request", "body": payload, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/gateway/approvals/approval/approve",
        "raw_path": b"/api/gateway/approvals/approval/approve",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"authorization", f"Bearer {TOKEN}".encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
        ],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }
    return Request(scope, receive)


def _call_decide(approval_id: str, decision: str, nonce: str) -> int:
    async def run() -> int:
        response = await gateway_api._decide(
            approval_id,
            _decision_request(nonce),
            decision=decision,
        )
        return response.status_code

    return asyncio.run(run())


def test_approve_and_deny_race_has_exactly_one_winner(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    store = _BarrierDecisionStore()
    nonce = "race-nonce"
    _seed_approval(store, approval_id="apr_race", nonce=nonce)
    monkeypatch.setattr(gateway_store, "get_store", lambda *a, **k: store)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_call_decide, "apr_race", "approved", nonce),
            pool.submit(_call_decide, "apr_race", "denied", nonce),
        ]
        statuses = sorted(future.result(timeout=10) for future in futures)

    store.block = False
    assert statuses == [200, 409], statuses
    approval = store.get_approval("apr_race")
    assert approval is not None
    assert approval["status"] in {"approved", "denied"}

    decisions = [
        event
        for event in store.list_events()
        if str(event.get("type", "")).startswith("approval.")
    ]
    assert len(decisions) == 1, decisions

    # A replay of the winning decision is still rejected.
    winner = "approved" if approval["status"] == "approved" else "denied"
    assert _call_decide("apr_race", winner, nonce) == 409


# ---------------------------------------------------------------------------
# 4. dispatched side effects are never retried blindly
# ---------------------------------------------------------------------------


class _RecordingExecutor:
    def __init__(self, result: ExecutorResult) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def repo_read(self, **kwargs: Any) -> ExecutorResult:
        self.calls.append(kwargs)
        return self.result


def _seed_job(store: MemoryGatewayStore, job_id: str, **overrides: Any) -> dict[str, Any]:
    job = {
        "schema": contract.JOB_SCHEMA,
        "job_id": job_id,
        "kind": "repo_read",
        "project_id": PROJECT,
        "session_id": None,
        "scope": "repo:read",
        "params": {"include_status": True},
        "status": "queued",
        "requested_by": "telegram:user:abc",
        "created_at": contract.to_iso(contract.utcnow()),
        "updated_at": contract.to_iso(contract.utcnow()),
        "expires_at": contract.iso_after(3600),
        "attempts": 0,
        "max_attempts": 4,
        "result": None,
        "error": None,
        "error_code": None,
        "version": 1,
    }
    job.update(overrides)
    store.create_job(job, idempotency_key=f"idem-{job_id}", request_hash="hash")
    return job


def test_dispatched_side_effect_is_not_retried_blindly():
    store = MemoryGatewayStore()
    _seed_job(store, "job_dispatch")
    executor = _RecordingExecutor(
        ExecutorResult(
            ok=False,
            retryable=True,
            error_code="executor_timeout",
            message="timed out after dispatch",
            dispatched=True,
        )
    )

    first = gateway_tasks.execute_repo_read("job_dispatch", store=store, executor=executor)

    assert first.status == "uncertain", first
    assert store.get_job("job_dispatch")["status"] == "uncertain"
    assert len(executor.calls) == 1

    # A redelivery must observe the uncertain outcome instead of re-dispatching.
    second = gateway_tasks.execute_repo_read("job_dispatch", store=store, executor=executor)
    assert second.status in {"noop", "uncertain"}, second
    assert len(executor.calls) == 1


def test_finalize_of_dispatched_job_without_outcome_is_uncertain():
    store = MemoryGatewayStore()
    _seed_job(store, "job_finalize", status="running", attempts=1, dispatched=True)

    outcome = gateway_tasks.execute_job_finalize("job_finalize", store=store)

    assert outcome.status == "uncertain", outcome
    assert store.get_job("job_finalize")["status"] == "uncertain"


# ---------------------------------------------------------------------------
# 5. create_job never returns duplicate with an empty/missing job_id
# ---------------------------------------------------------------------------


class _FakeRedis:
    """Minimal in-memory stand-in for the Redis commands the store uses."""

    def __init__(self, values: Mapping[str, str] | None = None) -> None:
        self.values: dict[str, str] = dict(values or {})
        self.zsets: dict[str, dict[str, float]] = {}
        self.eval_calls = 0

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> list[str]:
        """Emulate the store's single atomic marker+JSON Lua script."""
        if "-- gateway:atomic-mark-update:v1" not in script:
            raise AssertionError("unexpected Lua script")
        keys = list(keys_and_args[:numkeys])
        args = list(keys_and_args[numkeys:])
        record_key, marker_key = keys
        expected, updated, marker_value, _record_ttl, _marker_ttl = args
        self.eval_calls += 1
        current = self.values.get(record_key)
        if current is None:
            return ["not_found"]
        if current != expected:
            return ["conflict"]
        if marker_key in self.values:
            return ["marker_taken"]
        self.values[record_key] = updated
        self.values[marker_key] = marker_value
        return ["ok"]

    def zadd(self, key: str, mapping: Mapping[str, float]) -> int:
        self.zsets.setdefault(key, {}).update(mapping)
        return len(mapping)

    def zremrangebyrank(self, key: str, start: int, end: int) -> int:
        return 0


def _redis_store(fake: _FakeRedis) -> RedisGatewayStore:
    store = object.__new__(RedisGatewayStore)
    store._redis = fake  # type: ignore[attr-defined]
    store._job_ttl = 3600  # type: ignore[attr-defined]
    store._idem_ttl = 86_400  # type: ignore[attr-defined]
    store._event_maxlen = 1_000  # type: ignore[attr-defined]
    return store


def _consume_args(nonce_hash: str, job_id: str) -> dict[str, Any]:
    return {
        "nonce_hash": nonce_hash,
        "job_id": job_id,
        "kind": "session_prompt",
        "project_id": PROJECT,
        "session_id": SESSION,
        "scope": "session:prompt",
        "params_hash": contract.sha256_text(contract.canonical_json(PARAMS)),
        "input_sha256": INPUT_SHA,
    }


def test_redis_decision_and_used_markers_prevent_double_use():
    fake = _FakeRedis()
    store = _redis_store(fake)
    nonce = "redis-nonce"
    nonce_hash = contract.sha256_text(nonce)

    # Double decision: only the first SET NX marker wins.
    store.create_approval(_approval_record("apr_redis", nonce))
    first, _ = store.decide_approval(
        "apr_redis", decision="approved", nonce_hash=nonce_hash, actor="operator"
    )
    second, _ = store.decide_approval(
        "apr_redis", decision="denied", nonce_hash=nonce_hash, actor="operator"
    )
    assert first == "ok"
    assert second == "not_pending"

    # A concurrent winner already wrote the decision marker before our read.
    store.create_approval(_approval_record("apr_redis_marker", nonce))
    fake.set("gateway:approval:apr_redis_marker:decision", "approved", nx=True, ex=60)
    blocked, _ = store.decide_approval(
        "apr_redis_marker", decision="approved", nonce_hash=nonce_hash, actor="operator"
    )
    assert blocked == "not_pending"

    # Double consume: only the first SET NX used marker wins.
    used, _ = store.consume_approval("apr_redis", **_consume_args(nonce_hash, "job_one"))
    again, _ = store.consume_approval("apr_redis", **_consume_args(nonce_hash, "job_two"))
    assert used == "ok"
    assert again == "used"

    # A concurrent winner already wrote the used marker before our read.
    store.create_approval(_approval_record("apr_redis_used", nonce, status="approved"))
    fake.set("gateway:approval:apr_redis_used:used", "job_other", nx=True, ex=60)
    blocked_use, _ = store.consume_approval(
        "apr_redis_used", **_consume_args(nonce_hash, "job_three")
    )
    assert blocked_use == "used"

    final = store.get_approval("apr_redis")
    assert final is not None
    assert final["status"] == "used"
    assert final["used_by_job_id"] == "job_one"


def test_redis_atomic_eval_writes_marker_and_record_together():
    fake = _FakeRedis()
    store = _redis_store(fake)
    nonce = "atomic-nonce"
    nonce_hash = contract.sha256_text(nonce)
    record_key = "gateway:approval:apr_atomic"
    decision_key = f"{record_key}:decision"
    used_key = f"{record_key}:used"

    store.create_approval(_approval_record("apr_atomic", nonce))

    first, approval = store.decide_approval(
        "apr_atomic", decision="approved", nonce_hash=nonce_hash, actor="operator"
    )
    assert first == "ok"
    # Exactly one EVAL: the marker and JSON are never written in two steps.
    assert fake.eval_calls == 1
    assert fake.values[decision_key] == "approved"
    assert json.loads(fake.values[record_key])["status"] == "approved"
    assert approval is not None and approval["status"] == "approved"

    used, _ = store.consume_approval(
        "apr_atomic", **_consume_args(nonce_hash, "job_one")
    )
    assert used == "ok"
    assert fake.eval_calls == 2
    assert fake.values[used_key] == "job_one"
    assert json.loads(fake.values[record_key])["status"] == "used"


def test_redis_double_approve_and_consume_have_one_winner():
    fake = _FakeRedis()
    store = _redis_store(fake)
    nonce = "winner-nonce"
    nonce_hash = contract.sha256_text(nonce)
    record_key = "gateway:approval:apr_winner"

    store.create_approval(_approval_record("apr_winner", nonce))

    decisions = [
        store.decide_approval(
            "apr_winner", decision="approved", nonce_hash=nonce_hash, actor="operator"
        )[0]
        for _ in range(2)
    ]
    assert decisions == ["ok", "not_pending"]
    assert fake.values[f"{record_key}:decision"] == "approved"
    assert json.loads(fake.values[record_key])["status"] == "approved"

    consumes = [
        store.consume_approval(
            "apr_winner", **_consume_args(nonce_hash, f"job_{index}")
        )[0]
        for index in range(2)
    ]
    assert consumes == ["ok", "used"]
    final = json.loads(fake.values[record_key])
    assert final["status"] == "used"
    assert final["used_by_job_id"] == "job_0"
    assert fake.values[f"{record_key}:used"] == "job_0"


class _NoEvalRedis(_FakeRedis):
    def eval(self, *args: Any, **kwargs: Any) -> list[str]:  # type: ignore[override]
        raise AttributeError("EVAL is not available")


def test_redis_approval_fails_closed_without_eval():
    fake = _NoEvalRedis()
    store = _redis_store(fake)
    nonce = "noeval-nonce"
    nonce_hash = contract.sha256_text(nonce)

    store.create_approval(_approval_record("apr_noeval", nonce))
    with pytest.raises(RuntimeError):
        store.decide_approval(
            "apr_noeval", decision="approved", nonce_hash=nonce_hash, actor="operator"
        )
    # No decision marker exists unless the JSON was updated in the same script.
    assert "gateway:approval:apr_noeval:decision" not in fake.values
    assert json.loads(fake.values["gateway:approval:apr_noeval"])["status"] == "pending"

    store.create_approval(_approval_record("apr_noeval_used", nonce, status="approved"))
    with pytest.raises(RuntimeError):
        store.consume_approval(
            "apr_noeval_used", **_consume_args(nonce_hash, "job_noeval")
        )
    assert "gateway:approval:apr_noeval_used:used" not in fake.values
    assert (
        json.loads(fake.values["gateway:approval:apr_noeval_used"])["status"]
        == "approved"
    )


def test_create_job_never_duplicates_without_job_id():
    fake = _FakeRedis(
        {
            "gateway:idempotency:stale": json.dumps(
                {"job_id": "job_missing", "request_hash": "hash"}
            )
        }
    )
    store = _redis_store(fake)

    result, record = store.create_job(
        {"job_id": "job_new"}, idempotency_key="stale", request_hash="hash"
    )

    assert not (result == "duplicate" and not record.get("job_id")), (result, record)
    if result == "duplicate":
        assert record.get("job_id") == "job_missing"


def test_api_does_not_replay_duplicate_without_job_id(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "1")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("GATEWAY_PROJECTS", PROJECT)
    gateway_store.reset_store()

    requested_by = "telegram:user:abc"
    idempotency_key = "idem:stale:0000000000000001"
    params = {"include_status": True, "include_diff": False}
    idem_hash = contract.sha256_text(f"{requested_by}|{idempotency_key}")
    request_hash = contract.request_hash(
        {
            "kind": "repo_read",
            "project_id": PROJECT,
            "session_id": None,
            "scope": "repo:read",
            "params": params,
            "requested_by": requested_by,
        }
    )
    fake = _FakeRedis(
        {
            f"gateway:idempotency:{idem_hash}": json.dumps(
                {"job_id": "job_missing", "request_hash": request_hash}
            )
        }
    )
    store = _redis_store(fake)
    monkeypatch.setattr(gateway_store, "get_store", lambda *a, **k: store)
    queue = FakeQueueProvider()
    monkeypatch.setattr(registry, "get_queue_provider", lambda *a, **k: queue)
    test_client = TestClient(api.app)

    response = test_client.post(
        "/api/gateway/jobs",
        headers=_headers(),
        json={
            "kind": "repo_read",
            "project_id": PROJECT,
            "scope": "repo:read",
            "params": params,
            "idempotency_key": idempotency_key,
            "requested_by": requested_by,
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get("deduplicated") is True
    assert payload.get("job_id"), payload
    assert queue.enqueued == []
    gateway_store.reset_store()
