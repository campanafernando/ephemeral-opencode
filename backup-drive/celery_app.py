"""Celery application + thin task wrappers.

``tasks.py`` holds the real, framework-agnostic logic.  Here we register two
Celery tasks with the same names, resolving providers from :mod:`registry` at
**call time** (so worker env/config is read in the worker process, not at
import).  The API only ``send_task``s these names.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Mapping, Optional

from celery import Celery

import tasks as core_tasks
from core.redact import redact

log = logging.getLogger("backup_drive.celery")

DEFAULT_REDIS_URL = "redis://localhost:6379/0"

# payload keys accepted per task (anything else is ignored)
_SYNC_KEYS = {"remote_folder", "remote_name", "dry_run"}
_ARCHIVE_KEYS = {"max_age_days", "retention", "remote_folder", "dry_run"}

#: Gateway tasks are additive and routed to their own queue.  They remain
#: registered with the flag OFF; the wrappers fail closed instead of executing.
GATEWAY_ROUTES = {
    "gateway.repo_read": {"queue": "gateway"},
    "gateway.session_prompt": {"queue": "gateway"},
    "gateway.browser_job": {"queue": "gateway"},
    "gateway.job_finalize": {"queue": "gateway"},
}

#: Personal-ops routes are additive and flag-gated in the worker.  The task is
#: always registered (flag OFF) and its body fails closed without side effects.
PERSONAL_ROUTES = {
    "personal.monitor_run": {"queue": "personal_monitor"},
    "personal.quick_check": {"queue": "personal_monitor"},
    "personal.browser_health": {"queue": "observability"},
}

DEFAULT_NOTIFY_TASK_MAX_RETRIES = 3
DEFAULT_NOTIFY_TASK_RETRY_BACKOFF = 60.0
#: Delivery failures that will not improve by retrying the same payload.
PERMANENT_ALERT_REASONS = frozenset({"config_error", "invalid_payload"})


def _env_value(env: Mapping[str, str], name: str) -> Optional[str]:
    value = env.get(name)
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def notify_task_max_retries(env: Optional[Mapping[str, str]] = None) -> int:
    """Celery retry budget from ``NOTIFY_TASK_MAX_RETRIES`` (WAHA fallback)."""
    source = os.environ if env is None else env
    raw = _env_value(source, "NOTIFY_TASK_MAX_RETRIES") or _env_value(
        source, "WAHA_TASK_MAX_RETRIES"
    )
    if raw is None:
        return DEFAULT_NOTIFY_TASK_MAX_RETRIES
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_NOTIFY_TASK_MAX_RETRIES


def notify_task_retry_backoff(env: Optional[Mapping[str, str]] = None) -> float:
    """Retry countdown from ``NOTIFY_TASK_RETRY_BACKOFF`` (WAHA fallback)."""
    source = os.environ if env is None else env
    raw = _env_value(source, "NOTIFY_TASK_RETRY_BACKOFF") or _env_value(
        source, "WAHA_TASK_RETRY_BACKOFF"
    )
    if raw is None:
        return DEFAULT_NOTIFY_TASK_RETRY_BACKOFF
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_NOTIFY_TASK_RETRY_BACKOFF


def build_app(*, redis_url: Optional[str] = None, env: Optional[Mapping[str, str]] = None) -> Celery:
    env = env if env is not None else os.environ
    broker = redis_url or env.get("REDIS_URL") or env.get("BROKER_URL") or DEFAULT_REDIS_URL
    backend = env.get("CELERY_RESULT_BACKEND") or broker
    app = Celery("backup-drive", broker=broker, backend=backend)
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone=env.get("TZ", "UTC"),
        enable_utc=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_track_started=True,
        result_expires=int(env.get("CELERY_RESULT_EXPIRES", "86400")),
        task_default_queue="backup",
        task_routes={
            "observability_check": {"queue": "observability"},
            "send_waha_alert": {"queue": "observability"},
            "send_alert": {"queue": "observability"},
            **GATEWAY_ROUTES,
            **PERSONAL_ROUTES,
        },
    )
    return app


app = build_app()


@app.task(name=core_tasks.TASK_SYNC_LATEST, bind=True)
def sync_latest_state_to_drive(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    import registry

    payload = dict(payload or {})
    env = os.environ
    defaults = registry.task_defaults(env)
    kwargs = {k: v for k, v in payload.items() if k in _SYNC_KEYS}
    kwargs.setdefault("remote_folder", defaults["remote_folder_latest"])
    try:
        source = registry.get_source_provider(env)
        destination = registry.get_destination_provider(env)
        result = core_tasks.sync_latest_state_to_drive(source, destination, **kwargs)
        return result.to_dict()
    except Exception as exc:  # noqa: BLE001
        log.error("task %s failed: %s", core_tasks.TASK_SYNC_LATEST, redact(exc))
        raise


@app.task(name=core_tasks.TASK_ARCHIVE_OLD, bind=True)
def archive_old_workspace_state(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    import registry

    payload = dict(payload or {})
    env = os.environ
    defaults = registry.task_defaults(env)
    kwargs = {k: v for k, v in payload.items() if k in _ARCHIVE_KEYS}
    kwargs.setdefault("max_age_days", defaults["max_age_days"])
    kwargs.setdefault("retention", defaults["retention"])
    kwargs.setdefault("remote_folder", defaults["remote_folder_archive"])
    try:
        source = registry.get_source_provider(env)
        destination = registry.get_destination_provider(env)
        result = core_tasks.archive_old_workspace_state(source, destination, **kwargs)
        return result.to_dict()
    except Exception as exc:  # noqa: BLE001
        log.error("task %s failed: %s", core_tasks.TASK_ARCHIVE_OLD, redact(exc))
        raise


# --------------------------------------------------------------------------- #
# observability (additive, feature-flagged; never touches backup tasks)
# --------------------------------------------------------------------------- #
@app.task(name="observability_check", bind=True)
def observability_check(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """Run checks and enqueue (never send) WAHA alerts.  Never raises."""
    try:
        import observability

        return observability.run_observability_check(env=os.environ)
    except Exception as exc:  # noqa: BLE001 - observability must not break the worker
        log.error("task observability_check failed: %s", redact(exc))
        return {"ok": False, "reason": "internal_error", "error": redact(f"{type(exc).__name__}: {exc}")[:300]}


def _deliver_alert(task_self: Any, payload: Optional[Mapping[str, Any]], task_name: str) -> dict[str, Any]:
    """Shared body for the legacy and alias delivery tasks."""
    try:
        import observability

        result = observability.process_alert(payload, env=os.environ)
    except Exception as exc:  # noqa: BLE001
        log.error("task %s failed: %s", task_name, redact(exc))
        return {
            "ok": False,
            "reason": "internal_error",
            "error": redact(f"{type(exc).__name__}: {exc}")[:300],
        }

    reason = str(result.get("reason") or "")
    permanent = reason in PERMANENT_ALERT_REASONS
    if not result.get("ok") and not result.get("skipped") and not permanent:
        retries = int(getattr(task_self.request, "retries", 0) or 0)
        max_retries = notify_task_max_retries()
        task_max = getattr(task_self, "max_retries", None)
        if isinstance(task_max, int):
            max_retries = min(max_retries, task_max)
        backoff = notify_task_retry_backoff()
        if retries < max_retries:
            log.warning(
                "%s retry %s/%s reason=%s",
                task_name,
                retries + 1,
                max_retries,
                redact(reason or "send_failed"),
            )
            raise task_self.retry(countdown=backoff, kwargs={"payload": payload})
    return result


@app.task(name="send_waha_alert", bind=True, max_retries=notify_task_max_retries())
def send_waha_alert(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """Legacy task name; delivery uses the configured notification provider."""
    return _deliver_alert(self, payload, "send_waha_alert")


@app.task(name="send_alert", bind=True, max_retries=notify_task_max_retries())
def send_alert(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """Alias with a provider-neutral name (same queue/retry semantics)."""
    return _deliver_alert(self, payload, "send_alert")


# --------------------------------------------------------------------------- #
# gateway (P1a; additive, flag-gated, wrapper only)
# --------------------------------------------------------------------------- #
def _gateway_payload(payload: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    import gateway_contract

    if not isinstance(payload, Mapping):
        return None
    if set(payload) != {"schema", "job_id", "kind"}:
        return None
    if payload.get("schema") != gateway_contract.TASK_SCHEMA:
        return None
    job_id = gateway_contract.validate_id(payload.get("job_id"))
    if job_id is None:
        return None
    return {"schema": gateway_contract.TASK_SCHEMA, "job_id": job_id, "kind": str(payload.get("kind"))}


@app.task(name="gateway.repo_read", bind=True, max_retries=3, ignore_result=True)
def gateway_repo_read(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """Execute one read-only repo job through the configured executor."""
    import gateway_contract
    import gateway_executors
    import gateway_store
    import gateway_tasks

    if not gateway_contract.gateway_enabled():
        return {"ok": False, "reason": "gateway_disabled"}
    clean = _gateway_payload(payload)
    if clean is None:
        return {"ok": False, "reason": "invalid_payload"}
    store = gateway_store.get_store()
    outcome = gateway_tasks.execute_repo_read(
        clean["job_id"], store=store, executor=gateway_executors.get_executor()
    )
    if outcome.status == "retry" and int(getattr(self.request, "retries", 0)) < int(self.max_retries):
        raise self.retry(countdown=max(1, outcome.retry_after), kwargs={"payload": clean})
    if outcome.status == "retry":
        gateway_tasks.finalize_job(
            clean["job_id"],
            store=store,
            status="failed",
            error_code=outcome.error_code or "retry_exhausted",
            message="gateway retry budget exhausted",
        )
        outcome = gateway_tasks.TaskOutcome("failed", error_code=outcome.error_code or "retry_exhausted")
    return {
        "ok": outcome.status in {"succeeded", "noop"},
        "job_id": clean["job_id"],
        "status": outcome.status,
    }


@app.task(name="gateway.job_finalize", bind=True, max_retries=5, ignore_result=True)
def gateway_job_finalize(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """Recover/finalize a job without repeating side effects."""
    import gateway_contract
    import gateway_store
    import gateway_tasks

    if not gateway_contract.gateway_enabled():
        return {"ok": False, "reason": "gateway_disabled"}
    clean = _gateway_payload(payload)
    if clean is None:
        return {"ok": False, "reason": "invalid_payload"}
    outcome = gateway_tasks.execute_job_finalize(clean["job_id"], store=gateway_store.get_store())
    return {"ok": outcome.status in {"succeeded", "noop"}, "job_id": clean["job_id"], "status": outcome.status}


@app.task(name="gateway.session_prompt", bind=True, max_retries=1, ignore_result=True)
def gateway_session_prompt(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """P1b placeholder: fail closed, no prompt is sent in P1a."""
    import gateway_contract

    if not gateway_contract.gateway_enabled():
        return {"ok": False, "reason": "gateway_disabled"}
    return {"ok": False, "reason": "not_supported"}


@app.task(name="gateway.browser_job", bind=True, max_retries=1, ignore_result=True)
def gateway_browser_job(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """P2 placeholder: fail closed, no browser action is executed."""
    import gateway_contract

    if not gateway_contract.gateway_enabled():
        return {"ok": False, "reason": "gateway_disabled"}
    return {"ok": False, "reason": "not_supported"}


# --------------------------------------------------------------------------- #
# personal ops (additive, flag-gated in the worker, read-only)
# --------------------------------------------------------------------------- #
@app.task(name="personal.monitor_run", bind=True, max_retries=0, ignore_result=True)
def personal_monitor_run(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """Run the personal job monitor; never writes, no-op when disabled/empty."""
    try:
        import personal_tasks

        return personal_tasks.run_monitor_from_payload(payload, env=os.environ)
    except Exception as exc:  # noqa: BLE001 - monitor must not break the worker
        log.error("task personal.monitor_run failed: %s", redact(exc))
        return {
            "ok": False,
            "reason": "internal_error",
            "error": redact(f"{type(exc).__name__}: {exc}")[:300],
        }


@app.task(name="personal.quick_check", bind=True, max_retries=0, ignore_result=True)
def personal_quick_check(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """Score postings and notify on fit; flag-gated and lazy-imported."""
    try:
        import personal_quick_check as quick_check

        return quick_check.run_quick_check_from_payload(payload, env=os.environ)
    except Exception as exc:  # noqa: BLE001 - quick check must not break the worker
        log.error("task personal.quick_check failed: %s", redact(exc))
        return {
            "ok": False,
            "reason": "internal_error",
            "error": redact(f"{type(exc).__name__}: {exc}")[:300],
        }


@app.task(name="personal.browser_health", bind=True, max_retries=0, ignore_result=True)
def personal_browser_health(self, payload: Optional[Mapping[str, Any]] = None):  # noqa: ANN001
    """Read-only browser watchdog; flag-gated and lazy-imported."""
    try:
        import browser_health

        return browser_health.run_browser_health(payload, env=os.environ)
    except Exception as exc:  # noqa: BLE001 - watchdog must not break the worker
        log.error("task personal.browser_health failed: %s", redact(exc))
        return {
            "ok": False,
            "reason": "internal_error",
            "error": redact(f"{type(exc).__name__}: {exc}")[:300],
        }
