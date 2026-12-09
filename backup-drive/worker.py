"""Celery worker entrypoint.  Separate process from the API.

    python worker.py            # or: celery -A celery_app worker -l INFO

Worker reads provider env at task-call time (QUEUE_PROVIDER not needed here;
it consumes the broker directly).  No secrets are printed.
"""

from __future__ import annotations

import logging
import os


def worker_queues(env=None) -> list[str]:
    """Queues for the worker; the gateway queue is opt-in via the flag."""
    source = os.environ if env is None else env
    queues = [
        item.strip()
        for item in (source.get("CELERY_QUEUES") or "backup,observability").split(",")
        if item.strip()
    ]
    try:
        from gateway_contract import gateway_enabled

        if gateway_enabled(source) and "gateway" not in queues:
            queues.append("gateway")
    except Exception:  # noqa: BLE001 - backup worker must still start
        pass
    try:
        from personal_tasks import monitor_enabled

        if monitor_enabled(source) and "personal_monitor" not in queues:
            queues.append("personal_monitor")
    except Exception:  # noqa: BLE001 - backup worker must still start
        pass
    try:
        from personal_quick_check import quickcheck_enabled

        if quickcheck_enabled(source) and "personal_monitor" not in queues:
            queues.append("personal_monitor")
    except Exception:  # noqa: BLE001 - backup worker must still start
        pass
    return queues


def main() -> None:
    from celery_app import app

    loglevel = os.environ.get("CELERY_LOG_LEVEL", "INFO")
    logging.basicConfig(
        level=getattr(logging, loglevel.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    from notifications import log_provider_startup

    log = logging.getLogger("backup_drive.worker")
    log_provider_startup(log)

    concurrency = os.environ.get("CELERY_CONCURRENCY", "2")
    queues = worker_queues()
    log.info("worker queues=%s", ",".join(queues))
    app.worker_main(
        argv=[
            "worker",
            f"--loglevel={loglevel}",
            f"--concurrency={concurrency}",
            f"--queues={','.join(queues)}",
            "--hostname", os.environ.get("CELERY_HOSTNAME", "backup-worker@%h"),
        ]
    )


if __name__ == "__main__":
    main()
