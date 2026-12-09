"""Pure gateway tasks and store, without Celery/Redis/network."""

from __future__ import annotations

import ast
import inspect

import gateway_tasks
from gateway_contract import to_iso, utcnow
from gateway_executors import ExecutorResult
from gateway_store import MemoryGatewayStore


class FakeExecutor:
    def __init__(self, result: ExecutorResult | None = None) -> None:
        self.result = result or ExecutorResult(ok=True, result={"branch": "main"})
        self.calls: list[dict] = []

    def repo_read(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


def _job(store: MemoryGatewayStore, job_id: str = "job_test") -> dict:
    job = {
        "schema": "gateway/job/v1",
        "job_id": job_id,
        "kind": "repo_read",
        "project_id": "personal/alpha",
        "session_id": None,
        "scope": "repo:read",
        "params": {"include_status": True},
        "status": "queued",
        "requested_by": "telegram:user:abc",
        "created_at": to_iso(utcnow()),
        "updated_at": to_iso(utcnow()),
        "expires_at": to_iso(utcnow()),
        "attempts": 0,
        "max_attempts": 4,
        "result": None,
        "error": None,
        "version": 1,
    }
    store.create_job(job, idempotency_key="idem-test", request_hash="hash")
    return job


def test_repo_read_success_finalizes_once():
    store = MemoryGatewayStore()
    _job(store)
    executor = FakeExecutor()
    outcome = gateway_tasks.execute_repo_read("job_test", store=store, executor=executor)
    assert outcome.status == "succeeded"
    assert executor.calls[0]["project_id"] == "personal/alpha"
    job = store.get_job("job_test")
    assert job["status"] == "succeeded"
    assert job["result"] == {"branch": "main"}
    events = store.list_events()
    assert [event["type"] for event in events] == ["job.succeeded"]

    again = gateway_tasks.execute_repo_read("job_test", store=store, executor=executor)
    assert again.status == "noop"
    assert len(store.list_events()) == 1


def test_repo_read_without_executor_fails_closed():
    store = MemoryGatewayStore()
    _job(store)
    outcome = gateway_tasks.execute_repo_read("job_test", store=store, executor=None)
    assert outcome.status == "failed"
    assert outcome.error_code == "executor_not_configured"
    assert store.get_job("job_test")["status"] == "failed"
    assert store.list_events()[0]["payload"]["error_code"] == "executor_not_configured"


def test_repo_read_retries_transient_then_succeeds():
    store = MemoryGatewayStore()
    _job(store)
    failing = FakeExecutor(ExecutorResult(ok=False, retryable=True, error_code="executor_timeout"))
    first = gateway_tasks.execute_repo_read("job_test", store=store, executor=failing)
    assert first.status == "retry"
    job = store.get_job("job_test")
    assert job["status"] == "running"
    assert job["attempts"] == 1

    second = gateway_tasks.execute_repo_read(
        "job_test", store=store, executor=FakeExecutor()
    )
    assert second.status == "succeeded"
    assert store.get_job("job_test")["attempts"] == 2
    assert store.get_job("job_test")["status"] == "succeeded"


def test_repo_read_terminal_error_does_not_retry():
    store = MemoryGatewayStore()
    _job(store)
    outcome = gateway_tasks.execute_repo_read(
        "job_test",
        store=store,
        executor=FakeExecutor(ExecutorResult(ok=False, error_code="file_not_allowed")),
    )
    assert outcome.status == "failed"
    assert store.get_job("job_test")["status"] == "failed"
    assert store.get_job("job_test")["error_code"] == "file_not_allowed"


def test_finalize_is_idempotent_and_uses_redaction():
    store = MemoryGatewayStore()
    _job(store)
    gateway_tasks.finalize_job(
        "job_test",
        store=store,
        status="succeeded",
        result={"token": "abcdefghijklmnop"},
    )
    gateway_tasks.finalize_job("job_test", store=store, status="failed", error_code="late")
    assert len(store.list_events()) == 1
    assert "abcdefghijklmnop" not in str(store.get_job("job_test")["result"])


def test_gateway_tasks_module_has_no_framework_or_shell_imports():
    tree = ast.parse(inspect.getsource(gateway_tasks))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [name.name for name in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    blob = " ".join(imported).lower()
    for bad in ("celery", "fastapi", "httpx", "redis", "subprocess", "socket", "pickle"):
        assert bad not in blob, imported
    source = inspect.getsource(gateway_tasks)
    assert "shell=True" not in source
    assert "os.system" not in source
    assert "eval(" not in source
    assert "exec(" not in source


def test_store_idempotency_and_event_cursor():
    store = MemoryGatewayStore()
    _job(store)
    created, existing = store.create_job(
        {"job_id": "job_other"}, idempotency_key="idem-test", request_hash="hash"
    )
    assert created == "duplicate"
    assert existing["job_id"] == "job_test"

    conflict, _ = store.create_job(
        {"job_id": "job_other"}, idempotency_key="idem-test", request_hash="different"
    )
    assert conflict == "conflict"

    store.append_event(event_type="job.queued", payload={"job_id": "job_test"}, job_id="job_test")
    store.append_event(event_type="job.succeeded", payload={"job_id": "job_test"}, job_id="job_test")
    assert [event["sequence"] for event in store.list_events(since=1)] == [2]
