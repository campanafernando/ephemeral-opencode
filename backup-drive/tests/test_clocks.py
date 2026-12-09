"""clocks.py schedules."""

from __future__ import annotations

import pytest

import clocks
from core.exceptions import ConfigError
from tasks import TASK_ARCHIVE_OLD, TASK_SYNC_LATEST


def test_default_schedules_two_daily():
    s = clocks.load_schedules(env={})
    names = {x.name for x in s}
    assert names == {"sync-latest-state-daily", "archive-old-workspace-daily"}
    tasks = {x.task for x in s}
    assert tasks == {TASK_SYNC_LATEST, TASK_ARCHIVE_OLD}
    assert all(x.enabled for x in s)
    assert all(x.cron for x in s)


def test_env_overrides():
    env = {
        "TZ": "America/Sao_Paulo",
        "CRON_SYNC_LATEST_STATE": "0 4 * * *",
        "CRON_ARCHIVE_OLD_WORKSPACE": "30 4 * * *",
        "WORKSPACE_MAX_AGE_DAYS": "7",
        "WORKSPACE_RETENTION": "14",
        "DISABLE_ARCHIVE_OLD": "1",
    }
    s = {x.name: x for x in clocks.load_schedules(env=env)}
    assert s["sync-latest-state-daily"].cron == "0 4 * * *"
    assert s["sync-latest-state-daily"].timezone == "America/Sao_Paulo"
    assert s["archive-old-workspace-daily"].cron == "30 4 * * *"
    assert s["archive-old-workspace-daily"].enabled is False
    assert s["archive-old-workspace-daily"].payload["max_age_days"] == 7.0
    assert s["archive-old-workspace-daily"].payload["retention"] == 14


def test_interval_instead_of_cron():
    s = {x.name: x for x in clocks.load_schedules(env={"SYNC_LATEST_INTERVAL_SECONDS": "3600"})}
    assert s["sync-latest-state-daily"].interval_seconds == 3600.0
    assert s["sync-latest-state-daily"].cron is None


def test_schedules_json_full_override():
    raw = '[{"name":"x","task":"sync_latest_state_to_drive","cron":"*/10 * * * *","payload":{"dry_run":true}}]'
    s = clocks.load_schedules(env={"SCHEDULES_JSON": raw})
    assert len(s) == 1 and s[0].name == "x" and s[0].cron == "*/10 * * * *"
    assert s[0].payload == {"dry_run": True}


def test_schedules_json_requires_cron_xor_interval():
    with pytest.raises(ConfigError):
        clocks.load_schedules(env={"SCHEDULES_JSON": '[{"name":"x","task":"t"}]'})
    with pytest.raises(ConfigError):
        clocks.load_schedules(env={"SCHEDULES_JSON": '[{"name":"x","task":"t","cron":"* * * * *","interval_seconds":5}]'})


def test_to_beat_schedule_celery():
    pytest.importorskip("celery")
    s = clocks.default_schedules(env={})
    beat = clocks.to_beat_schedule(s)
    assert set(beat) == {"sync-latest-state-daily", "archive-old-workspace-daily"}
    assert beat["sync-latest-state-daily"]["task"] == TASK_SYNC_LATEST
    assert beat["archive-old-workspace-daily"]["task"] == TASK_ARCHIVE_OLD
    assert "payload" in beat["archive-old-workspace-daily"]["kwargs"]


def test_parse_cron5():
    assert clocks._parse_cron5("*/5 1,2 * * MON-FRI") == {
        "minute": "*/5", "hour": "1,2", "day_of_month": "*", "month_of_year": "*", "day_of_week": "MON-FRI",
    }
    with pytest.raises(ConfigError):
        clocks._parse_cron5("* * *")
