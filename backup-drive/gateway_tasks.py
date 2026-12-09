"""Pure gateway task bodies (no Celery/FastAPI/Redis imports).

The Celery wrappers in ``celery_app.py`` are thin; these functions receive a
store and an executor so tests can run without a broker.  Read jobs are
idempotent; prompt/browser side effects are intentionally not implemented in
P1a.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from gateway_contract import (
    TERMINAL_JOB_STATUSES,
    redact_payload,
    safe_error,
    to_iso,
    utcnow,
)
from gateway_executors import GatewayExecutor


@dataclass(frozen=True)
class TaskOutcome:
    status: str  # succeeded | failed | retry | noop | uncertain
    error_code: str | None = None
    retry_after: int = 0
    result: Mapping[str, Any] | None = None


def _finalize(
    store: Any,
    job: Mapping[str, Any],
    *,
    status: str,
    result: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    message: str = "",
) -> dict[str, Any] | None:
    job_id = str(job["job_id"])
    current = store.get_job(job_id)
    if current is None or current.get("status") in TERMINAL_JOB_STATUSES:
        return current
    fields: dict[str, Any] = {
        "status": status,
        "finished_at": to_iso(utcnow()),
        "result": redact_payload(dict(result)) if result is not None else None,
        "error": None,
        "error_code": None,
    }
    if status != "succeeded":
        fields["error"] = safe_error(message or error_code or status, 300)
        fields["error_code"] = safe_error(error_code or status, 80)
    updated = store.update_job(job_id, **fields)
    store.append_event(
        event_type=f"job.{status}",
        payload={
            "job_id": job_id,
            "kind": current.get("kind"),
            "status": status,
            "error_code": fields.get("error_code"),
        },
        job_id=job_id,
        project_id=current.get("project_id"),
        session_id=current.get("session_id"),
    )
    return updated


def finalize_job(
    job_id: str,
    *,
    store: Any,
    status: str,
    result: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    message: str = "",
) -> dict[str, Any] | None:
    """Finalize a job once; terminal jobs are a no-op."""
    job = store.get_job(job_id)
    if job is None:
        return None
    return _finalize(
        store,
        job,
        status=status,
        result=result,
        error_code=error_code,
        message=message,
    )


def execute_repo_read(
    job_id: str,
    *,
    store: Any,
    executor: GatewayExecutor | None,
) -> TaskOutcome:
    """Execute one read-only repo job.  Never raises for expected failures."""
    job = store.get_job(job_id)
    if job is None:
        return TaskOutcome("failed", error_code="job_not_found")
    if job.get("kind") != "repo_read":
        finalize_job(job_id, store=store, status="failed", error_code="invalid_payload")
        return TaskOutcome("failed", error_code="invalid_payload")
    status = str(job.get("status"))
    if status in TERMINAL_JOB_STATUSES:
        return TaskOutcome("noop", result=job.get("result"))
    if status not in {"queued", "running"}:
        return TaskOutcome("failed", error_code="invalid_state")
    if job.get("dispatched"):
        # at-most-once: a side effect may already have happened; never re-dispatch.
        finalize_job(
            job_id,
            store=store,
            status="uncertain",
            error_code="executor_uncertain",
            message="job was dispatched without a recorded outcome",
        )
        return TaskOutcome("uncertain", error_code="executor_uncertain")

    if executor is None:
        finalize_job(
            job_id,
            store=store,
            status="failed",
            error_code="executor_not_configured",
            message="no gateway executor configured",
        )
        return TaskOutcome("failed", error_code="executor_not_configured")

    attempts = int(job.get("attempts", 0)) + 1
    max_attempts = min(10, max(1, int(job.get("max_attempts", 4))))
    store.update_job(
        job_id,
        status="running",
        attempts=attempts,
        started_at=job.get("started_at") or to_iso(utcnow()),
    )
    try:
        result = executor.repo_read(
            job_id=job_id,
            project_id=str(job.get("project_id") or ""),
            scope=str(job.get("scope") or ""),
            params=dict(job.get("params") or {}),
        )
    except Exception as exc:  # noqa: BLE001 - classify safely
        retryable = isinstance(exc, (TimeoutError, ConnectionError))
        if retryable and attempts < max_attempts:
            store.update_job(
                job_id,
                error=safe_error(exc),
                error_code="executor_timeout" if isinstance(exc, TimeoutError) else "executor_unavailable",
            )
            return TaskOutcome(
                "retry",
                error_code="executor_timeout" if isinstance(exc, TimeoutError) else "executor_unavailable",
                retry_after=min(30, 2 ** attempts),
            )
        finalize_job(
            job_id,
            store=store,
            status="failed",
            error_code="executor_error",
            message=safe_error(exc),
        )
        return TaskOutcome("failed", error_code="executor_error")

    if result.ok:
        final = _finalize(
            store,
            job,
            status="succeeded",
            result=result.result if isinstance(result.result, Mapping) else {},
        )
        return TaskOutcome("succeeded", result=(final or {}).get("result"))

    dispatched = bool(getattr(result, "dispatched", False))
    if dispatched:
        # The side effect may have happened; surface uncertain instead of retrying.
        store.update_job(job_id, dispatched=True)
        finalize_job(
            job_id,
            store=store,
            status="uncertain",
            error_code=result.error_code or "executor_uncertain",
            message=result.message or "executor dispatched without a confirmed outcome",
        )
        return TaskOutcome("uncertain", error_code=result.error_code or "executor_uncertain")

    if result.retryable and attempts < max_attempts:
        store.update_job(
            job_id,
            error=safe_error(result.message or result.error_code or "executor error"),
            error_code=safe_error(result.error_code or "executor_error", 80),
        )
        return TaskOutcome(
            "retry",
            error_code=result.error_code or "executor_error",
            retry_after=min(30, 2 ** attempts),
        )

    finalize_job(
        job_id,
        store=store,
        status="failed",
        error_code=result.error_code or "executor_error",
        message=result.message or "executor failed",
    )
    return TaskOutcome("failed", error_code=result.error_code or "executor_error")


def execute_job_finalize(job_id: str, *, store: Any) -> TaskOutcome:
    """Recover a running job with no terminal result; never repeats side effects."""
    job = store.get_job(job_id)
    if job is None:
        return TaskOutcome("failed", error_code="job_not_found")
    if job.get("status") in TERMINAL_JOB_STATUSES:
        return TaskOutcome("noop", result=job.get("result"))
    if job.get("dispatched"):
        finalize_job(
            job_id,
            store=store,
            status="uncertain",
            error_code="result_missing",
            message="job was dispatched without a recorded outcome",
        )
        return TaskOutcome("uncertain", error_code="result_missing")
    finalize_job(
        job_id,
        store=store,
        status="failed",
        error_code="result_missing",
        message="job has no terminal outcome",
    )
    return TaskOutcome("failed", error_code="result_missing")


__all__ = [
    "TaskOutcome",
    "execute_job_finalize",
    "execute_repo_read",
    "finalize_job",
]
