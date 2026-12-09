"""Additive observability schedule in clocks.py (backup schedules unchanged)."""

from __future__ import annotations

import pytest

import clocks
import observability
from tasks import TASK_ARCHIVE_OLD, TASK_SYNC_LATEST


def test_flag_off_keeps_exact_backup_schedules():
    schedules = clocks.load_schedules(env={})
    assert {s.name for s in schedules} == {"sync-latest-state-daily", "archive-old-workspace-daily"}
    assert {s.task for s in schedules} == {TASK_SYNC_LATEST, TASK_ARCHIVE_OLD}
    assert all(s.queue is None for s in schedules)


def test_flag_on_appends_observability_without_touching_backup():
    schedules = {s.name: s for s in clocks.load_schedules(env={"WAHA_ENABLED": "1"})}
    assert set(schedules) == {
        "sync-latest-state-daily",
        "archive-old-workspace-daily",
        "observability-check-5min",
    }
    backup = schedules["sync-latest-state-daily"]
    assert backup.task == TASK_SYNC_LATEST
    assert backup.queue is None
    extra = schedules["observability-check-5min"]
    assert extra.task == observability.TASK_OBSERVABILITY_CHECK
    assert extra.interval_seconds == 300
    assert extra.queue == "observability"
    assert extra.enabled is True


def test_interval_override_and_disable():
    schedules = {
        s.name: s
        for s in clocks.load_schedules(
            env={"WAHA_ENABLED": "1", "OBSERVABILITY_INTERVAL_SECONDS": "60", "DISABLE_OBSERVABILITY": "1"}
        )
    }
    extra = schedules["observability-check-5min"]
    assert extra.interval_seconds == 60
    assert extra.enabled is False


def test_beat_schedule_routes_each_queue():
    beat = clocks.to_beat_schedule(clocks.load_schedules(env={"WAHA_ENABLED": "1"}))
    assert beat["sync-latest-state-daily"]["options"]["queue"] == "backup"
    assert beat["archive-old-workspace-daily"]["options"]["queue"] == "backup"
    assert beat["observability-check-5min"]["options"]["queue"] == "observability"
    assert beat["observability-check-5min"]["task"] == observability.TASK_OBSERVABILITY_CHECK


def test_schedules_json_accepts_optional_queue():
    raw = (
        '[{"name":"obs","task":"observability_check","interval_seconds":30,'
        '"queue":"observability","payload":{}}]'
    )
    schedules = clocks.load_schedules(env={"SCHEDULES_JSON": raw})
    assert len(schedules) == 1
    assert schedules[0].queue == "observability"
    assert schedules[0].to_dict()["queue"] == "observability"
    beat = clocks.to_beat_schedule(schedules)
    assert beat["obs"]["options"]["queue"] == "observability"


def test_schedules_json_without_queue_still_backup():
    raw = '[{"name":"x","task":"sync_latest_state_to_drive","cron":"*/10 * * * *"}]'
    schedules = clocks.load_schedules(env={"SCHEDULES_JSON": raw})
    assert schedules[0].queue is None
    assert clocks.to_beat_schedule(schedules)["x"]["options"]["queue"] == "backup"


def test_celery_registers_observability_tasks_on_their_queue():
    pytest.importorskip("celery")
    import celery_app

    assert observability.TASK_OBSERVABILITY_CHECK in celery_app.app.tasks
    assert observability.TASK_SEND_WAHA_ALERT in celery_app.app.tasks
    routes = celery_app.app.conf.task_routes
    assert routes[observability.TASK_OBSERVABILITY_CHECK]["queue"] == "observability"
    assert routes[observability.TASK_SEND_WAHA_ALERT]["queue"] == "observability"
