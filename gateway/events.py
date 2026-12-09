"""P0 in-memory event bus.

Events are append-only, redacted before storage, deduplicated by a stable key
and read by monotonic sequence.  P1 replaces this with the existing
``backup-redis`` stream; no broker is created here.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Deque, Mapping

from .ids import new_id
from .models import Event
from .serialization import scrub_payload
from .timeutil import to_iso, utcnow

DEFAULT_MAX_EVENTS = 1_000
DEFAULT_DEDUPE_LIMIT = 4_000


class InMemoryEventBus:
    """Thread-safe, bounded, append-only event log for P0/tests."""

    def __init__(self, *, max_events: int = DEFAULT_MAX_EVENTS, clock=None) -> None:
        self._events: Deque[Event] = deque(maxlen=max(10, int(max_events)))
        self._dedupe: dict[str, str] = {}
        self._dedupe_limit = max(10, int(max_events) * 4)
        self._sequence = 0
        self._lock = threading.RLock()
        self._clock = clock or utcnow

    def publish(
        self,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        project_id: str | None = None,
        session_id: str | None = None,
        job_id: str | None = None,
        dedupe_key: str | None = None,
    ) -> Event:
        """Append an event; return the existing one when ``dedupe_key`` repeats."""
        if not event_type or not isinstance(event_type, str):
            raise ValueError("event_type is required")
        with self._lock:
            if dedupe_key and dedupe_key in self._dedupe:
                existing = self._find(self._dedupe[dedupe_key])
                if existing is not None:
                    return existing
                self._dedupe.pop(dedupe_key, None)

            self._sequence += 1
            event = Event(
                id=new_id("evt"),
                type=event_type[:120],
                created_at=to_iso(self._clock()),
                sequence=self._sequence,
                project_id=project_id,
                session_id=session_id,
                job_id=job_id,
                payload=scrub_payload(dict(payload or {})),
            )
            self._events.append(event)
            if dedupe_key:
                self._dedupe[dedupe_key] = event.id
                self._trim_dedupe()
            return event

    def list_events(self, *, since: int = 0, limit: int = 100) -> list[Event]:
        with self._lock:
            start = max(0, int(since))
            capped = max(1, min(500, int(limit)))
            return [event for event in self._events if event.sequence > start][:capped]

    @property
    def oldest_sequence(self) -> int:
        with self._lock:
            return self._events[0].sequence if self._events else 0

    @property
    def latest_sequence(self) -> int:
        with self._lock:
            return self._sequence

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._dedupe.clear()
            self._sequence = 0

    def _find(self, event_id: str) -> Event | None:
        for event in self._events:
            if event.id == event_id:
                return event
        return None

    def _trim_dedupe(self) -> None:
        while len(self._dedupe) > self._dedupe_limit:
            self._dedupe.pop(next(iter(self._dedupe)))


__all__ = ["DEFAULT_MAX_EVENTS", "InMemoryEventBus"]
