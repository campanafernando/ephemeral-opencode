"""Celery beat entrypoint.  Separate process; schedules come from ScheduleProvider.

    python beat.py               # or: celery -A celery_app beat -l INFO

Schedules: see clocks.py (TZ, CRON_*, *_INTERVAL_SECONDS, SCHEDULES_JSON,
SCHEDULE_PROVIDER).  Beat only enqueues; workers execute.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger("backup_drive.beat")


def main() -> None:
    import clocks
    import registry
    from celery_app import app
    from notifications import log_provider_startup

    log_provider_startup(log)

    schedule_provider = registry.get_schedule_provider(os.environ)
    schedules = [s for s in schedule_provider.schedules() if s.enabled]
    beat_schedule = clocks.to_beat_schedule(schedules)

    app.conf.timezone = os.environ.get("TZ", "UTC")
    app.conf.enable_utc = True
    app.conf.beat_schedule = beat_schedule

    log.info("beat starting with %d schedules: %s", len(beat_schedule), sorted(beat_schedule))
    app.Beat(app=app, loglevel=os.environ.get("CELERY_LOG_LEVEL", "INFO")).run()


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    main()
