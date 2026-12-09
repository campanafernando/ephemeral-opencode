"""Celery/API wiring remains additive and flag-gated."""

from __future__ import annotations

import pytest

celery = pytest.importorskip("celery")

import celery_app  # noqa: E402
import worker  # noqa: E402


def test_worker_queues_are_opt_in():
    assert worker.worker_queues({"GATEWAY_ENABLED": "0"}) == ["backup", "observability"]
    assert worker.worker_queues({"GATEWAY_ENABLED": "1"}) == [
        "backup",
        "observability",
        "gateway",
    ]
    assert worker.worker_queues(
        {"GATEWAY_ENABLED": "0", "CELERY_QUEUES": "backup,gateway"}
    ) == ["backup", "gateway"]


def test_gateway_tasks_registered_and_routed_to_gateway_queue():
    for name in (
        "gateway.repo_read",
        "gateway.session_prompt",
        "gateway.browser_job",
        "gateway.job_finalize",
    ):
        assert name in celery_app.app.tasks
        assert celery_app.app.conf.task_routes[name]["queue"] == "gateway"
    assert celery_app.app.conf.task_default_queue == "backup"
    assert celery_app.app.conf.task_routes["send_alert"]["queue"] == "observability"


def test_gateway_tasks_are_inert_with_flag_off(monkeypatch):
    monkeypatch.setenv("GATEWAY_ENABLED", "0")
    payload = {
        "schema": "gateway/task/v1",
        "job_id": "job_1234567890abcdef",
        "kind": "repo_read",
    }
    result = celery_app.gateway_repo_read.apply(kwargs={"payload": payload}).get()
    assert result["ok"] is False
    assert result["reason"] == "gateway_disabled"
    final = celery_app.gateway_job_finalize.apply(kwargs={"payload": payload}).get()
    assert final["ok"] is False
    assert final["reason"] == "gateway_disabled"


def test_existing_api_task_shape_is_unchanged():
    import api

    # The gateway router must not leak into the backup task introspection set.
    assert set(api._TASK_PAYLOAD_KEYS) == {
        "sync_latest_state_to_drive",
        "archive_old_workspace_state",
    }
