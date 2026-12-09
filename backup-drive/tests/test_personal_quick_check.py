"""Tests for the pure persona quick check and its Celery wiring."""

from __future__ import annotations

import pytest

import personal_alert
import personal_quick_check as qc
import personal_monitor as pm


# --------------------------------------------------------------------------- #
# fakes
# --------------------------------------------------------------------------- #
def posting(job_id: str = "job-1", **overrides):
    data = {
        "source": "linkedin",
        "source_job_id": job_id,
        "title": "Backend Python (Django/FastAPI)",
        "company": "Acme",
        "location": "Remote LATAM",
        "url": f"https://example.test/jobs/{job_id}",
        "description": "AI/LLM automation, remote-first.",
        "salary": "USD 5k-6k/month",
        "remote": True,
    }
    data.update(overrides)
    return data


class FakeNotifier:
    name = "fake"

    def __init__(self):
        self.sent = []

    def send_alert(self, text):
        self.sent.append(text)
        return {"ok": True, "skipped": False, "reason": "sent"}


class ExplodingNotifier:
    def send_alert(self, text):
        raise AssertionError("notifier must not be touched")


class ExplodingLLM:
    def __call__(self, prompt):
        raise AssertionError("LLM must not be touched")


def fit_llm(prompt):
    assert "UNTRUSTED" in prompt
    assert "django" in prompt.lower()
    return {"fit": True, "score": 0.9, "reason": "strong backend match"}


def miss_llm(prompt):
    return {"fit": False, "score": 0.2, "reason": "not backend"}


# --------------------------------------------------------------------------- #
# flag
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "y", "t", " TRUE "])
def test_quickcheck_enabled_truthy(value):
    assert qc.quickcheck_enabled({qc.FLAG_ENV: value}) is True


@pytest.mark.parametrize("value", [None, "", "0", "false", "off", "nope"])
def test_quickcheck_enabled_falsey(value):
    env = {} if value is None else {qc.FLAG_ENV: value}
    assert qc.quickcheck_enabled(env) is False


def test_flag_off_is_inert_before_llm_or_notifier():
    result = qc.run_quick_check_from_payload(
        {"postings": [posting()]},
        env={qc.FLAG_ENV: "0"},
        llm=ExplodingLLM(),
        notifier=ExplodingNotifier(),
    )
    assert result["ok"] is False
    assert result["skipped"] is True
    assert result["reason"] == "quickcheck_disabled"
    assert result["notified"] == 0


# --------------------------------------------------------------------------- #
# fit / no-fit
# --------------------------------------------------------------------------- #
def test_fit_posting_notifies_once_with_job_message():
    notifier = FakeNotifier()
    result = qc.check_postings([posting()], fit_llm, notifier, personal_alert.DEFAULT_CRITERIA)

    assert result["ok"] is True
    assert result["checked"] == 1
    assert result["matched"] == 1
    assert result["notified"] == 1
    assert len(notifier.sent) == 1
    assert notifier.sent[0].startswith("[JOB]")
    assert "#linkedin" in notifier.sent[0]
    assert result["results"][0]["notified"] is True
    assert result["results"][0]["idempotency_key"].startswith("personal:quickcheck:")


def test_no_fit_does_not_notify():
    notifier = FakeNotifier()
    result = qc.check_postings([posting()], miss_llm, notifier, personal_alert.DEFAULT_CRITERIA)

    assert result["checked"] == 1
    assert result["matched"] == 0
    assert result["notified"] == 0
    assert notifier.sent == []
    assert result["results"][0]["reason"] == "not backend"


def test_score_threshold_controls_notification():
    notifier = FakeNotifier()
    low = qc.check_postings(
        [posting()], lambda prompt: {"score": 0.4}, notifier, {"min_score": 0.6}
    )
    assert low["notified"] == 0
    assert notifier.sent == []

    high = qc.check_postings(
        [posting("job-2")], lambda prompt: {"score": 0.8}, notifier, {"min_score": 0.6}
    )
    assert high["notified"] == 1
    assert len(notifier.sent) == 1


def test_llm_error_fails_closed_without_notifying():
    def explode(prompt):
        raise RuntimeError("boom token=supersecret")

    notifier = FakeNotifier()
    result = qc.check_postings([posting()], explode, notifier, personal_alert.DEFAULT_CRITERIA)

    assert result["notified"] == 0
    assert notifier.sent == []
    assert result["results"][0]["fit"] is False
    assert "supersecret" not in str(result)


def test_no_llm_uses_conservative_deterministic_fallback():
    notifier = FakeNotifier()
    fit = qc.check_postings([posting()], None, notifier, personal_alert.DEFAULT_CRITERIA)
    assert fit["notified"] == 1

    sales = qc.check_postings(
        [posting("job-2", title="Sales Manager", description="Quota and CRM.")],
        None,
        FakeNotifier(),
        personal_alert.DEFAULT_CRITERIA,
    )
    assert sales["notified"] == 0


# --------------------------------------------------------------------------- #
# dedupe / idempotency
# --------------------------------------------------------------------------- #
def test_duplicate_posting_in_same_batch_notifies_once():
    notifier = FakeNotifier()
    result = qc.check_postings(
        [posting("same"), posting("same")],
        fit_llm,
        notifier,
        personal_alert.DEFAULT_CRITERIA,
    )

    assert result["checked"] == 2
    assert result["notified"] == 1
    assert result["duplicates"] == 1
    assert len(notifier.sent) == 1


def test_cross_call_seen_store_prevents_second_notification():
    seen: set[str] = set()
    criteria = {"roles": "Python backend", "seen": seen}
    notifier = FakeNotifier()

    first = qc.check_postings([posting()], fit_llm, notifier, criteria)
    second = qc.check_postings([posting()], fit_llm, notifier, criteria)

    assert first["notified"] == 1
    assert second["notified"] == 0
    assert second["duplicates"] == 1
    assert len(notifier.sent) == 1
    assert len(seen) == 1


def test_idempotency_key_is_stable_and_job_scoped():
    key = qc.idempotency_key(posting("a"), personal_alert.DEFAULT_CRITERIA)
    same = qc.idempotency_key(posting("a"), personal_alert.DEFAULT_CRITERIA)
    other = qc.idempotency_key(posting("b"), personal_alert.DEFAULT_CRITERIA)
    tracked = qc.idempotency_key(
        posting("a", url="https://example.test/jobs/a?utm_source=x"),
        personal_alert.DEFAULT_CRITERIA,
    )

    assert key == same
    assert key != other
    assert tracked == key


# --------------------------------------------------------------------------- #
# safety / payload
# --------------------------------------------------------------------------- #
def test_notifier_failure_is_safe_and_redacted():
    class Failing:
        def send_alert(self, text):
            raise RuntimeError("failed token=supersecret")

    result = qc.check_postings([posting()], fit_llm, Failing(), personal_alert.DEFAULT_CRITERIA)

    assert result["notified"] == 0
    assert result["degraded"] is True
    assert "supersecret" not in str(result)
    assert "[REDACTED]" in result["errors"][0]["error"]


def test_result_never_echoes_description_or_url():
    notifier = FakeNotifier()
    job = posting(description="token=supersecret https://evil.test/x")
    result = qc.check_postings([job], fit_llm, notifier, personal_alert.DEFAULT_CRITERIA)

    blob = str(result).lower()
    assert "supersecret" not in blob
    assert "https://" not in blob
    assert "description" not in blob


def test_invalid_inputs_are_safe():
    assert qc.check_postings("garbage", fit_llm, FakeNotifier(), None)["ok"] is False
    assert qc.check_postings([], fit_llm, FakeNotifier(), None)["reason"] == "no_postings"
    bad = qc.check_postings([{"title": ""}], fit_llm, FakeNotifier(), None)
    assert bad["skipped"] == 1


def test_payload_adapter_accepts_postings_and_criteria():
    notifier = FakeNotifier()
    result = qc.run_quick_check_from_payload(
        {"postings": [posting()], "criteria": {"min_score": 0.5}},
        env={qc.FLAG_ENV: "1"},
        llm=fit_llm,
        notifier=notifier,
    )

    assert result["ok"] is True
    assert result["task"] == qc.TASK_NAME
    assert result["schema"] == qc.TASK_SCHEMA
    assert result["notified"] == 1


def test_payload_adapter_rejects_malformed_input():
    result = qc.run_quick_check_from_payload(
        {"postings": "not-a-list"}, env={qc.FLAG_ENV: "1"}, llm=fit_llm, notifier=FakeNotifier()
    )
    assert result["ok"] is False
    assert result["reason"] == "invalid_payload"


def test_module_has_no_browser_or_network_framework_imports():
    for forbidden in ("celery", "fastapi", "httpx", "playwright", "selenium", "browser_use"):
        assert forbidden not in qc.__dict__


# --------------------------------------------------------------------------- #
# Celery wiring
# --------------------------------------------------------------------------- #
def test_quick_check_route_and_task_registered():
    pytest.importorskip("celery")
    import celery_app

    assert "personal.quick_check" in celery_app.app.tasks
    assert celery_app.app.conf.task_routes["personal.quick_check"]["queue"] == "personal_monitor"
    # Existing routes remain untouched.
    assert celery_app.app.conf.task_routes["personal.monitor_run"]["queue"] == "personal_monitor"
    assert celery_app.app.conf.task_routes["send_alert"]["queue"] == "observability"
    assert celery_app.app.conf.task_default_queue == "backup"


def test_quick_check_wrapper_is_inert_with_flag_off(monkeypatch):
    pytest.importorskip("celery")
    import celery_app

    monkeypatch.setenv(qc.FLAG_ENV, "0")
    result = celery_app.personal_quick_check.apply(
        kwargs={"payload": {"postings": [posting()]}}
    ).get()

    assert result["skipped"] is True
    assert result["reason"] == "quickcheck_disabled"


def test_quick_check_wrapper_runs_with_flag_on(monkeypatch):
    pytest.importorskip("celery")
    import celery_app

    monkeypatch.setenv(qc.FLAG_ENV, "1")
    result = celery_app.personal_quick_check.apply(kwargs={"payload": {}}).get()
    assert result["ok"] is True
    assert result["reason"] == "no_postings"


def test_worker_adds_monitor_queue_for_quickcheck_flag():
    import worker

    assert worker.worker_queues({qc.FLAG_ENV: "1"}) == [
        "backup",
        "observability",
        "personal_monitor",
    ]
    assert worker.worker_queues({qc.FLAG_ENV: "0"}) == ["backup", "observability"]
