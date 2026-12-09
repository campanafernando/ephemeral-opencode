"""Schedules ("clocks").  Configurable, no framework dependency.

Defaults (UTC):

  * ``sync-latest-state-daily``  ``sync_latest_state_to_drive``  daily 03:15
  * ``archive-old-workspace-daily`` ``archive_old_workspace_state`` daily 03:45

Override per schedule via env (all optional):

  TZ / BACKUP_TZ                       timezone name (default UTC)
  CRON_SYNC_LATEST_STATE               5-field cron for the sync task
  CRON_ARCHIVE_OLD_WORKSPACE           5-field cron for the archive task
  SYNC_LATEST_INTERVAL_SECONDS         use interval instead of cron
  ARCHIVE_OLD_INTERVAL_SECONDS         use interval instead of cron
  DISABLE_SYNC_LATEST=1                disable schedule
  DISABLE_ARCHIVE_OLD=1                disable schedule
  SCHEDULES_JSON                       full override: JSON list of Schedule dicts

Schedule JSON shape:
  {"name","task","cron"|"interval_seconds","payload","timezone","enabled","description"}
"""

from __future__ import annotations

import json
import os
from typing import Any, Mapping, Optional, Sequence

from core.exceptions import ConfigError
from core.models import Schedule
from tasks import TASK_ARCHIVE_OLD, TASK_SYNC_LATEST

DEFAULT_TZ = "UTC"


def default_schedules(env: Optional[Mapping[str, str]] = None) -> list[Schedule]:
    env = env if env is not None else os.environ
    tz = env.get("TZ") or env.get("BACKUP_TZ") or DEFAULT_TZ

    sync_cron = env.get("CRON_SYNC_LATEST_STATE") or "15 3 * * *"
    archive_cron = env.get("CRON_ARCHIVE_OLD_WORKSPACE") or "45 3 * * *"

    sync_interval = _opt_float(env.get("SYNC_LATEST_INTERVAL_SECONDS"))
    archive_interval = _opt_float(env.get("ARCHIVE_OLD_INTERVAL_SECONDS"))

    archive_payload: dict[str, Any] = {}
    if env.get("WORKSPACE_MAX_AGE_DAYS"):
        archive_payload["max_age_days"] = float(env["WORKSPACE_MAX_AGE_DAYS"])
    if env.get("WORKSPACE_RETENTION"):
        archive_payload["retention"] = int(env["WORKSPACE_RETENTION"])

    schedules = [
        Schedule(
            name="sync-latest-state-daily",
            task=TASK_SYNC_LATEST,
            cron=None if sync_interval else sync_cron,
            interval_seconds=sync_interval,
            timezone=tz,
            enabled=not _truthy(env.get("DISABLE_SYNC_LATEST")),
            description="Daily: copy /workspace/latest state backup to the destination.",
        ),
        Schedule(
            name="archive-old-workspace-daily",
            task=TASK_ARCHIVE_OLD,
            cron=None if archive_interval else archive_cron,
            interval_seconds=archive_interval,
            payload=archive_payload,
            timezone=tz,
            enabled=not _truthy(env.get("DISABLE_ARCHIVE_OLD")),
            description="Daily: archive workspace snapshots older than WORKSPACE_MAX_AGE_DAYS, then remove from source.",
        ),
    ]
    extra = _observability_schedule(env)
    if extra is not None:
        schedules.append(extra)
    health = _browser_health_schedule(env)
    if health is not None:
        schedules.append(health)
    return schedules


def _observability_schedule(env: Mapping[str, str]) -> Optional[Schedule]:
    """Return the additive observability schedule when a provider is enabled."""
    from notifications import notifications_enabled

    if not notifications_enabled(env):
        return None
    import observability

    return observability.observability_schedule(env)


def _browser_health_schedule(env: Mapping[str, str]) -> Optional[Schedule]:
    """Add the 5-minute browser watchdog only while its flag is on."""
    import browser_health

    return browser_health.browser_health_schedule(env)


def load_schedules(env: Optional[Mapping[str, str]] = None) -> list[Schedule]:
    """Return schedules, honoring ``SCHEDULES_JSON`` full override."""
    env = env if env is not None else os.environ
    raw = env.get("SCHEDULES_JSON")
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"SCHEDULES_JSON is not valid JSON: {exc}") from exc
        if not isinstance(data, list):
            raise ConfigError("SCHEDULES_JSON must be a JSON list")
        return [_schedule_from_dict(d) for d in data]
    return default_schedules(env)


def _schedule_from_dict(d: Mapping[str, Any]) -> Schedule:
    if not d.get("name") or not d.get("task"):
        raise ConfigError(f"schedule missing name/task: {d!r}")
    cron = d.get("cron")
    interval = d.get("interval_seconds")
    if bool(cron) == bool(interval):
        raise ConfigError(f"schedule {d.get('name')!r}: exactly one of cron/interval_seconds required")
    return Schedule(
        name=str(d["name"]),
        task=str(d["task"]),
        cron=cron,
        interval_seconds=interval,
        payload=dict(d.get("payload") or {}),
        timezone=str(d.get("timezone") or DEFAULT_TZ),
        enabled=bool(d.get("enabled", True)),
        description=str(d.get("description") or ""),
        queue=(str(d["queue"]) if d.get("queue") else None),
    )


# --------------------------------------------------------------------------- #
# Celery beat conversion
# --------------------------------------------------------------------------- #
def to_beat_schedule(schedules: Sequence[Schedule]) -> dict[str, dict[str, Any]]:
    """Convert to a Celery ``beat_schedule`` dict.  Requires celery at call time."""
    from celery.schedules import crontab

    beat: dict[str, dict[str, Any]] = {}
    for s in schedules:
        if not s.enabled:
            continue
        if s.interval_seconds is not None:
            schedule_obj: Any = float(s.interval_seconds)
        else:
            schedule_obj = crontab(**_parse_cron5(s.cron or ""))
        beat[s.name] = {
            "task": s.task,
            "schedule": schedule_obj,
            "kwargs": {"payload": dict(s.payload)},
            "options": {"queue": s.queue or "backup"},
        }
    return beat


def _parse_cron5(expr: str) -> dict[str, str]:
    """Parse a 5-field cron string into celery.crontab kwargs."""
    fields = expr.split()
    if len(fields) != 5:
        raise ConfigError(f"cron must have 5 fields, got {expr!r}")
    minute, hour, day_of_month, month_of_year, day_of_week = fields
    return {
        "minute": minute,
        "hour": hour,
        "day_of_month": day_of_month,
        "month_of_year": month_of_year,
        "day_of_week": day_of_week,
    }


def _opt_float(value: Optional[str]) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        raise ConfigError(f"invalid number: {value!r}") from None


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}
