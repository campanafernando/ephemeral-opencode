from __future__ import annotations

from datetime import datetime, timezone

from gateway.events import InMemoryEventBus
from gateway.ids import is_id, new_id


def test_new_id_is_opaque_and_prefixed() -> None:
    value = new_id("job")
    assert value.startswith("job_")
    assert is_id(value, "job")
    assert not is_id(value, "apr")
    assert new_id("evt") != new_id("evt")


def test_event_bus_sequence_since_limit_and_redaction() -> None:
    bus = InMemoryEventBus()
    first = bus.publish(
        "gateway.job.queued",
        {"job_id": "job_1", "token": "abcdefghijklmnop", "nested": {"password": "x"}},
    )
    second = bus.publish("gateway.job.succeeded", {"job_id": "job_1", "duration_ms": 12})
    assert first.sequence == 1
    assert second.sequence == 2
    assert bus.list_events(since=0) == [first, second]
    assert bus.list_events(since=1) == [second]
    assert bus.list_events(since=1, limit=1) == [second]
    assert "abcdefghijklmnop" not in str(first.payload)
    assert first.payload["token"] == "[REDACTED]"
    assert first.payload["nested"]["password"] == "[REDACTED]"
    assert bus.latest_sequence == 2
    assert bus.oldest_sequence == 1


def test_event_bus_dedupe_returns_existing_event() -> None:
    bus = InMemoryEventBus()
    first = bus.publish("gateway.job.succeeded", {"job_id": "job_1"}, dedupe_key="job:job_1:succeeded")
    again = bus.publish("gateway.job.succeeded", {"job_id": "job_1"}, dedupe_key="job:job_1:succeeded")
    assert again.id == first.id
    assert again.sequence == first.sequence
    assert bus.latest_sequence == 1


def test_event_bus_bounded_and_clear() -> None:
    bus = InMemoryEventBus(max_events=10)
    for index in range(15):
        bus.publish("gateway.test", {"index": index})
    assert len(bus.list_events(limit=500)) == 10
    assert bus.oldest_sequence == 6
    bus.clear()
    assert bus.list_events() == []
    assert bus.latest_sequence == 0


def test_event_bus_uses_injected_clock() -> None:
    fixed = datetime(2026, 1, 1, tzinfo=timezone.utc)
    bus = InMemoryEventBus(clock=lambda: fixed)
    event = bus.publish("gateway.test")
    assert event.created_at == "2026-01-01T00:00:00Z"
