"""QueueProvider backed by Celery (+ Redis broker by default).

Only ``enqueue`` is exposed.  The API never executes tasks inline; a separate
``worker.py`` process consumes.  Swapping executors means writing another
:class:`core.interfaces.QueueProvider` (e.g. RQ) - tasks don't change.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

from core.exceptions import QueueError
from core.interfaces import QueueProvider
from core.models import ProviderInfo
from core.redact import redact

log = logging.getLogger("backup_drive.queue.celery")


class CeleryQueueProvider(QueueProvider):
    name = "celery"

    def __init__(self, app: Any = None, *, default_queue: Optional[str] = None) -> None:
        if app is None:
            from celery_app import app as app  # lazily imported; no cycle at module load
        self.app = app
        self.default_queue = default_queue

    def enqueue(
        self,
        task: str,
        payload: Optional[Mapping[str, Any]] = None,
        *,
        queue: Optional[str] = None,
        countdown_seconds: Optional[float] = None,
    ) -> str:
        kwargs = dict(payload or {})
        try:
            async_result = self.app.send_task(
                task,
                kwargs={"payload": kwargs} if kwargs else {},
                queue=queue or self.default_queue,
                countdown=countdown_seconds,
            )
        except Exception as exc:  # noqa: BLE001
            raise QueueError(redact(f"failed to enqueue task={task}: {exc}")) from exc
        job_id = getattr(async_result, "id", None) or ""
        log.info("enqueued task=%s job_id=%s queue=%s", task, job_id, queue or self.default_queue or "default")
        return str(job_id)

    def healthcheck(self) -> bool:
        try:
            conn = self.app.connection_for_write()
            conn.ensure_connection(max_retries=1, timeout=2)
            conn.close()
            return True
        except Exception:  # noqa: BLE001
            return False

    def describe(self) -> ProviderInfo:
        broker = getattr(self.app.conf, "broker_url", None)
        # never expose credentials in the broker URL
        safe_broker = None
        if broker:
            safe_broker = redact(broker.split("@")[-1])
        return ProviderInfo(kind="queue", name=self.name, details={"broker": safe_broker})
