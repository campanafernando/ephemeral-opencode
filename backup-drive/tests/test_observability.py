"""Observability orchestration: transitions, dedupe, enqueue-only, idempotency."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

import observability as obs
import waha
from tests.observability_fakes import (
    FAKE_GROUP,
    SYNTHETIC_PHONE,
    TEST_API_KEY,
    BrokenRedis,
    FakeHttpClient,
    FakeQueue,
    FakeRedis,
    FakeWahaClient,
)

NOW = datetime(2026, 12, 2, 19, 40, tzinfo=timezone.utc)


def make_config(**overrides):
    values = dict(
        enabled=True,
        base_url="http://waha.mock.local",
        api_key=TEST_API_KEY,
        session="default",
        group_id=FAKE_GROUP,
        timeout=0.5,
        max_attempts=3,
        retry_backoff=0.0,
        dedupe_ttl=3600,
        state_ttl=86400,
    )
    values.update(overrides)
    return waha.WahaConfig(**values)


def good_checks():
    return {"opencode": lambda: True, "opencode-backup": lambda: True}


def failing_checks():
    return {"opencode": lambda: False, "opencode-backup": lambda: True}


# --------------------------------------------------------------------------- #
# transitions
# --------------------------------------------------------------------------- #
def test_compute_transition_first_healthy_is_silent():
    assert obs.compute_transition(None, []) is None


def test_compute_transition_first_failure_and_recovery():
    first = obs.compute_transition(None, ["opencode", "browser"])
    assert first is not None and first.kind == "failure"
    assert first.failing == ["browser", "opencode"]
    failed = obs.AlertState("fail", ["opencode"], NOW.isoformat())
    still = obs.compute_transition(failed, ["browser"])
    assert still is None  # aggregate state already failed
    recovery = obs.compute_transition(failed, [])
    assert recovery is not None and recovery.kind == "recovery"


def test_compute_transition_ok_to_ok_silent():
    assert obs.compute_transition(obs.AlertState("ok", [], NOW.isoformat()), []) is None


# --------------------------------------------------------------------------- #
# run_observability_check
# --------------------------------------------------------------------------- #
def test_all_ok_does_not_enqueue_and_persists_state():
    redis = FakeRedis()
    queue = FakeQueue()
    result = obs.run_observability_check(
        checks=good_checks(), redis=redis, queue=queue, config=make_config(), now=NOW
    )
    assert result["ok"] is True
    assert result["reason"] == "no_change"
    assert result["transition"] is None
    assert queue.enqueued == []
    assert redis.data[obs.STATE_KEY]


def test_failure_enqueues_exactly_one_without_sending():
    redis = FakeRedis()
    queue = FakeQueue()
    result = obs.run_observability_check(
        checks=failing_checks(), redis=redis, queue=queue, config=make_config(), now=NOW
    )
    assert result["ok"] is True
    assert result["reason"] == "failure"
    assert len(queue.enqueued) == 1
    job = queue.enqueued[0]
    assert job["task"] == obs.TASK_SEND_WAHA_ALERT
    assert job["queue"] == obs.OBSERVABILITY_QUEUE
    assert job["payload"]["kind"] == "failure"
    assert "opencode" in job["payload"]["failing"]
    assert job["payload"]["text"].startswith("[OBS] FALHA")
    # No WAHA I/O and no secret in the serialized job.
    assert TEST_API_KEY not in str(job["payload"])
    assert FAKE_GROUP not in job["payload"]["text"]
    assert SYNTHETIC_PHONE not in job["payload"]["text"]


def test_repeated_failure_is_silent_then_recovery_is_sent():
    redis = FakeRedis()
    queue = FakeQueue()
    cfg = make_config()
    obs.run_observability_check(checks=failing_checks(), redis=redis, queue=queue, config=cfg, now=NOW)
    second = obs.run_observability_check(checks=failing_checks(), redis=redis, queue=queue, config=cfg, now=NOW)
    assert second["reason"] == "no_change"
    assert len(queue.enqueued) == 1
    third = obs.run_observability_check(checks=good_checks(), redis=redis, queue=queue, config=cfg, now=NOW)
    assert third["reason"] == "recovery"
    assert len(queue.enqueued) == 2
    assert queue.enqueued[1]["payload"]["kind"] == "recovery"


def test_recovery_is_not_suppressed_by_stale_dedupe_key():
    redis = FakeRedis()
    queue = FakeQueue()
    cfg = make_config()
    # Simulate a recovery key left over from a previous incident (6h TTL).
    redis.set("obs:dedupe:recovery:recovered", "1", nx=True, ex=cfg.dedupe_ttl)
    obs.run_observability_check(checks=failing_checks(), redis=redis, queue=queue, config=cfg, now=NOW)
    result = obs.run_observability_check(checks=good_checks(), redis=redis, queue=queue, config=cfg, now=NOW)
    assert result["reason"] == "recovery"
    kinds = [job["payload"]["kind"] for job in queue.enqueued]
    assert kinds == ["failure", "recovery"]


def test_flag_off_is_fully_inert():
    calls = []
    queue = FakeQueue()
    result = obs.run_observability_check(
        checks={"opencode": lambda: calls.append(1) or True},
        redis=BrokenRedis(),
        queue=queue,
        config=make_config(enabled=False),
    )
    assert result["ok"] is True
    assert result["skipped"] is True
    assert result["reason"] == "flag_off"
    assert result["degraded"] == []
    assert calls == []
    assert queue.enqueued == []


def test_redis_down_is_fail_open_and_degraded():
    queue = FakeQueue()
    result = obs.run_observability_check(
        checks=failing_checks(), redis=BrokenRedis(), queue=queue, config=make_config(), now=NOW
    )
    assert result["ok"] is True
    assert len(queue.enqueued) == 1
    assert "state" in result["degraded"]
    assert "dedupe" in result["degraded"]


def test_enqueue_failure_releases_dedupe_and_retries_next_cycle():
    redis = FakeRedis()
    broken_queue = FakeQueue(fail=True)
    cfg = make_config()
    first = obs.run_observability_check(
        checks=failing_checks(), redis=redis, queue=broken_queue, config=cfg, now=NOW
    )
    assert first["ok"] is False
    assert first["reason"] == "internal_error"
    dedupe_keys = [key for key in redis.data if key.startswith("obs:dedupe:")]
    assert dedupe_keys == []
    assert obs.STATE_KEY not in redis.data

    good_queue = FakeQueue()
    second = obs.run_observability_check(
        checks=failing_checks(), redis=redis, queue=good_queue, config=cfg, now=NOW
    )
    assert second["ok"] is True
    assert second["reason"] == "failure"
    assert len(good_queue.enqueued) == 1


def test_check_exception_becomes_failure_and_never_raises():
    def boom():
        raise RuntimeError(f"timeout for {SYNTHETIC_PHONE}")

    queue = FakeQueue()
    result = obs.run_observability_check(
        checks={"opencode": boom}, redis=FakeRedis(), queue=queue, config=make_config(), now=NOW
    )
    assert result["ok"] is True
    assert result["reason"] == "failure"
    assert result["checks"][0]["ok"] is False
    assert result["checks"][0]["detail"] == "RuntimeError"
    assert SYNTHETIC_PHONE not in str(result)
    assert len(queue.enqueued) == 1


def test_invalid_checks_mapping_returns_structured_error():
    result = obs.run_observability_check(
        checks="not-a-mapping",  # type: ignore[arg-type]
        redis=FakeRedis(),
        queue=FakeQueue(),
        config=make_config(),
        now=NOW,
    )
    assert result["ok"] is False
    assert result["reason"] == "internal_error"
    assert "TypeError" in result["error"]


def test_missing_config_does_not_run_checks_or_enqueue():
    calls = []
    result = obs.run_observability_check(
        checks={"opencode": lambda: calls.append(1) or True},
        redis=FakeRedis(),
        queue=FakeQueue(),
        config=make_config(api_key="", group_id=""),
        now=NOW,
    )
    assert result["ok"] is False
    assert result["reason"] == "config_error"
    assert calls == []


# --------------------------------------------------------------------------- #
# process_waha_alert
# --------------------------------------------------------------------------- #
def alert_payload(**overrides):
    data = {
        "alert_id": "alert-1",
        "kind": "failure",
        "signature": "opencode",
        "failing": ["opencode"],
        "checks": [{"name": "opencode", "ok": False, "detail": "http_503", "latency_ms": 1.0}],
        "text": f"[OBS] FALHA contato {SYNTHETIC_PHONE}",
    }
    data.update(overrides)
    return data


def test_process_is_idempotent():
    redis = FakeRedis()
    sent: list[str] = []

    def send(text):
        sent.append(text)
        return waha.WahaResult(ok=True, reason="sent", attempts=1, status_code=201)

    cfg = make_config()
    first = obs.process_waha_alert(alert_payload(), redis=redis, config=cfg, send_fn=send)
    second = obs.process_waha_alert(alert_payload(), redis=redis, config=cfg, send_fn=send)
    assert first["ok"] is True and first["reason"] == "sent"
    assert second["ok"] is True and second["reason"] == "duplicate"
    assert len(sent) == 1
    assert SYNTHETIC_PHONE not in sent[0]


def test_process_send_failure_releases_key_for_retry():
    redis = FakeRedis()
    calls: list[str] = []

    def fail(text):
        calls.append(text)
        return waha.WahaResult(ok=False, reason="send_failed", attempts=3, error="timeout")

    cfg = make_config()
    first = obs.process_waha_alert(alert_payload(), redis=redis, config=cfg, send_fn=fail)
    assert first["ok"] is False
    assert first["reason"] == "send_failed"
    second = obs.process_waha_alert(alert_payload(), redis=redis, config=cfg, send_fn=fail)
    assert second["ok"] is False
    assert len(calls) == 2


def test_process_send_exception_releases_key():
    redis = FakeRedis()
    calls: list[str] = []

    def boom(text):
        calls.append(text)
        raise RuntimeError("sender crashed")

    cfg = make_config()
    first = obs.process_waha_alert(alert_payload(), redis=redis, config=cfg, send_fn=boom)
    assert first["ok"] is False
    second = obs.process_waha_alert(alert_payload(), redis=redis, config=cfg, send_fn=boom)
    assert second["ok"] is False
    assert len(calls) == 2


def test_process_flag_off_is_noop():
    calls: list[str] = []
    result = obs.process_waha_alert(
        alert_payload(), redis=None, config=make_config(enabled=False), send_fn=calls.append
    )
    assert result["skipped"] is True and result["reason"] == "flag_off"
    assert calls == []


def test_process_uses_default_sender_with_fake_http():
    redis = FakeRedis()
    client = FakeWahaClient([201])
    cfg = make_config()
    result = obs.process_waha_alert(
        alert_payload(text="alerta"),
        redis=redis,
        config=cfg,
        send_fn=lambda text: waha.send_text(text, config=cfg, client=client),
    )
    assert result["ok"] is True
    assert client.calls[0]["json"]["chatId"] == FAKE_GROUP


# --------------------------------------------------------------------------- #
# default HTTP checks
# --------------------------------------------------------------------------- #
def test_default_checks_use_cdp_header_and_paths():
    env = {
        "OPENCODE_HELPER_URL": "http://helper.local",
        "BACKUP_URL": "http://backup.local",
        "PANEL_URL": "http://panel.local",
        "BROWSER_CDP_URL": "http://browser.local",
        "BACKUP_DRIVE_URL": "http://drive.local",
        "CDP_TOKEN": "cdp-token-test",
    }
    urls = [
        "http://helper.local/health",
        "http://backup.local/health",
        "http://panel.local/health",
        "http://browser.local/json/version",
        "http://drive.local/ready",
    ]
    fake = FakeHttpClient({url: 200 for url in urls})
    checks = obs.build_checks(env, client_factory=lambda: fake)
    for check in checks.values():
        assert check()["ok"] is True
    browser_call = next(call for call in fake.calls if call["url"].endswith("/json/version"))
    assert browser_call["headers"]["X-CDP-Token"] == "cdp-token-test"
    assert set(checks) == {"opencode", "opencode-backup", "opencode-panel", "browser", "backup-drive"}
    assert not any("4096" in call["url"] or "/api/info" in call["url"] for call in fake.calls)


def test_default_check_reports_http_status_without_url():
    env = {"OPENCODE_HELPER_URL": "http://helper.local"}
    fake = FakeHttpClient({"http://helper.local/health": 503})
    check = obs.build_checks(env, client_factory=lambda: fake)["opencode"]
    result = check()
    assert result == {"ok": False, "detail": "http_503"}
    assert "helper.local" not in result["detail"]


def test_default_check_timeout_detail():
    env = {"OPENCODE_HELPER_URL": "http://helper.local"}
    fake = FakeHttpClient({"http://helper.local/health": httpx.ReadTimeout("slow")})
    result = obs.build_checks(env, client_factory=lambda: fake)["opencode"]()
    assert result["ok"] is False
    assert result["detail"] == "timeout"


def test_opencode_check_uses_helper_not_loopback_server_port():
    env = {"OPENCODE_URL": "http://opencode.internal:49374", "HELPER_URL": "http://helper.local"}
    fake = FakeHttpClient({"http://helper.local/health": 200})
    result = obs.build_checks(env, client_factory=lambda: fake)["opencode"]()
    assert result["ok"] is True
    assert fake.calls[0]["url"] == "http://helper.local/health"


# --------------------------------------------------------------------------- #
# schedule / classification helpers
# --------------------------------------------------------------------------- #
def test_schedule_only_enabled_with_flag():
    off = obs.observability_schedule({"WAHA_ENABLED": "0"})
    assert off.enabled is False
    on = obs.observability_schedule({"WAHA_ENABLED": "1", "OBSERVABILITY_INTERVAL_SECONDS": "120"})
    assert on.enabled is True
    assert on.interval_seconds == 120
    assert on.task == obs.TASK_OBSERVABILITY_CHECK
    assert on.queue == obs.OBSERVABILITY_QUEUE


def test_classify_webhook_only_group_messages():
    assert obs.classify_webhook_event({"event": "message", "payload": {"from": "operator@example.com", "body": "x"}})[0] == "ignored_not_group"
    assert obs.classify_webhook_event({"event": "message", "payload": {"from": "operator@example.com", "body": "/status"}})[0] == "command"
    assert obs.classify_webhook_event({"event": "message", "payload": {"from": "operator@example.com", "body": "oi"}})[0] == "group_message"
