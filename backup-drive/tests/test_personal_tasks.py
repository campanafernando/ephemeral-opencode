"""Tests for the personal monitor Celery wiring.

Offline and deterministic: no broker, no network, no provider bootstrap.  The
suite proves the wiring is additive, flag-gated and read-only, and that a
malformed payload can never reach a provider factory.
"""

from __future__ import annotations

import pytest

import personal_monitor as pm
import personal_tasks as pt
import worker

# --------------------------------------------------------------------------- #
# fakes
# --------------------------------------------------------------------------- #
class FakeProvider:
    name = "linkedin"

    def __init__(self, postings=None, *, explode: bool = False, page_size: int = 25):
        self.postings = list(postings or [])
        self.explode = explode
        self.page_size = page_size
        self.search_calls = []
        self.detail_calls = 0
        self.health_calls = 0

    def capabilities(self) -> pm.ProviderCapabilities:
        return pm.ProviderCapabilities(supports_pagination=True, max_page_size=self.page_size)

    def search(self, query: pm.SearchQuery):
        self.search_calls.append(query)
        if self.explode:
            raise RuntimeError("upstream exploded token=supersecret")
        return list(self.postings)

    def fetch_detail(self, source_job_id: str):
        self.detail_calls += 1
        raise AssertionError("monitor must not fetch details")

    def healthcheck(self) -> bool:
        self.health_calls += 1
        raise AssertionError("monitor must not run healthchecks")


def posting(source_job_id: str, *, source: str = "linkedin", title: str = "Backend Engineer"):
    return pm.JobPosting(
        source=source,
        source_job_id=source_job_id,
        title=title,
        company="Acme",
        location="Remote",
        url=f"https://example.com/jobs/{source_job_id}?token=supersecret",
        description="token=supersecret password=hunter2",
    )


def registry_with(provider: FakeProvider, name: str = "linkedin") -> pm.ProviderRegistry:
    reg = pm.ProviderRegistry([name])
    reg.register(name, lambda: provider, capabilities=provider.capabilities())
    return reg


# --------------------------------------------------------------------------- #
# flag
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "y", "t", " TRUE "])
def test_monitor_enabled_truthy(value):
    assert pt.monitor_enabled({pt.FLAG_ENV: value}) is True


@pytest.mark.parametrize("value", [None, "", "0", "false", "off", "nope"])
def test_monitor_enabled_falsey(value):
    env = {} if value is None else {pt.FLAG_ENV: value}
    assert pt.monitor_enabled(env) is False


# --------------------------------------------------------------------------- #
# no-op paths
# --------------------------------------------------------------------------- #
def test_run_monitor_without_registry_is_empty_noop():
    out = pt.run_monitor(None)
    assert out["ok"] is True
    assert out["skipped"] is True
    assert out["reason"] == "no_providers"
    assert out["items"] == []
    assert out["postings"] == 0


def test_run_monitor_with_empty_registry_is_empty_noop():
    out = pt.run_monitor(pm.ProviderRegistry(()))
    assert out["skipped"] is True
    assert out["reason"] == "no_providers"
    assert out["providers_total"] == 0


def test_flag_off_is_inert_before_any_provider_is_touched():
    provider = FakeProvider([posting("1")])
    reg = registry_with(provider)
    out = pt.run_monitor_from_payload({}, env={pt.FLAG_ENV: "0"}, registry=reg)
    assert out["skipped"] is True
    assert out["reason"] == "monitor_disabled"
    assert provider.search_calls == []


def test_flag_on_with_no_providers_is_noop():
    out = pt.run_monitor_from_payload({}, env={pt.FLAG_ENV: "1"})
    assert out["ok"] is True
    assert out["skipped"] is True
    assert out["reason"] == "no_providers"


def test_budget_zero_is_noop_without_touching_provider():
    provider = FakeProvider([posting("1")])
    reg = registry_with(provider)
    out = pt.run_monitor(
        reg,
        budget=pm.resolve_budget("operator", per_day=0, per_run=0),
    )
    assert out["skipped"] is True
    assert out["reason"] == "budget_exhausted"
    assert provider.search_calls == []


# --------------------------------------------------------------------------- #
# pure run
# --------------------------------------------------------------------------- #
def test_run_monitor_reads_enabled_provider_and_dedupes():
    provider = FakeProvider([posting("1"), posting("1"), posting("2")])
    reg = registry_with(provider)

    out = pt.run_monitor(reg, query={"limit": 10}, profile="Alice Smith")

    assert out["ok"] is True
    assert out["providers_total"] == 1
    assert out["providers_run"] == 1
    assert out["postings"] == 3
    assert out["unique"] == 2
    assert out["duplicates"] == 1
    assert len(out["items"]) == 2
    assert out["items"][0]["dedupe_key"].startswith("monitor:job:alice_smith:")
    # read-only: search is the only provider method used
    assert provider.detail_calls == 0
    assert provider.health_calls == 0
    assert len(provider.search_calls) == 1
    # no description/salary leaked into the summary
    assert "description" not in out["items"][0]
    assert "hunter2" not in str(out)


def test_run_monitor_honours_query_limit_and_provider_page_size():
    provider = FakeProvider([posting("1"), posting("2")], page_size=2)
    reg = registry_with(provider)
    pt.run_monitor(reg, query={"limit": 50})
    assert provider.search_calls[0].limit == 2

    small = FakeProvider([posting("1")], page_size=50)
    reg2 = registry_with(small)
    pt.run_monitor(reg2, query={"limit": 7})
    assert small.search_calls[0].limit == 7


def test_run_monitor_skips_disabled_providers():
    active = FakeProvider([posting("1")])
    inactive = FakeProvider([posting("2")])
    reg = pm.ProviderRegistry(["linkedin", "indeed"])
    reg.register("linkedin", lambda: active)
    reg.register("indeed", lambda: inactive)
    reg.disable("indeed")

    out = pt.run_monitor(reg)
    assert out["providers_total"] == 2
    assert out["providers_enabled"] == 1
    assert out["providers_run"] == 1
    assert inactive.search_calls == []


def test_run_monitor_budget_caps_items():
    provider = FakeProvider([posting("1"), posting("2"), posting("3")])
    reg = registry_with(provider)
    out = pt.run_monitor(reg, budget=pm.resolve_budget("one"), query={"limit": 10})
    assert out["postings"] == 1
    assert len(out["items"]) == 1


def test_run_monitor_redacts_provider_errors_and_keeps_going():
    broken = FakeProvider(explode=True)
    healthy = FakeProvider([posting("1")])
    reg = pm.ProviderRegistry(["linkedin", "indeed"])
    reg.register("linkedin", lambda: broken)
    reg.register("indeed", lambda: healthy)

    out = pt.run_monitor(reg)
    assert out["providers_run"] == 1
    assert out["providers_skipped"] == 1
    assert out["unique"] == 1
    assert out["degraded"] is True
    assert out["errors"][0]["provider"] == "linkedin"
    assert "supersecret" not in str(out)
    assert "[REDACTED]" in out["errors"][0]["error"]


def test_run_monitor_all_providers_failing_is_safe_but_not_ok():
    reg = registry_with(FakeProvider(explode=True))
    out = pt.run_monitor(reg)
    assert out["ok"] is False
    assert out["providers_run"] == 0
    assert "supersecret" not in str(out)


def test_run_monitor_rejects_bad_query_without_raising():
    out = pt.run_monitor(pm.ProviderRegistry(()), query="not-a-query")
    assert out["ok"] is False
    assert out["reason"] == "invalid_query"


# --------------------------------------------------------------------------- #
# payload validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "payload",
    [
        "not-a-mapping",
        ["not", "a", "mapping"],
        {"profile": 123},
        {"mode": []},
        {"per_day": True},
        {"per_run": "lots"},
        {"limit": "many"},
        {"keywords": 42},
        {"remote_only": "yes"},
        {"query": "not-a-mapping"},
        {"query": {"limit": "nope"}},
    ],
)
def test_clean_payload_rejects_malformed_input(payload):
    assert pt.clean_payload(payload) is None


def test_clean_payload_normalizes_and_ignores_unknown_keys():
    clean = pt.clean_payload(
        {
            "profile": "  Alice  ",
            "mode": " many ",
            "per_day": "4",
            "query": {"keywords": " backend ", "limit": 9},
            "unknown": "ignored",
        }
    )
    assert clean == {
        "profile": "Alice",
        "mode": "many",
        "per_day": 4,
        "keywords": "backend",
        "limit": 9,
    }


def test_invalid_payload_is_safe_and_never_touches_provider():
    provider = FakeProvider([posting("1")])
    reg = registry_with(provider)
    out = pt.run_monitor_from_payload(
        "garbage", env={pt.FLAG_ENV: "1"}, registry=reg
    )
    assert out["ok"] is False
    assert out["reason"] == "invalid_payload"
    assert provider.search_calls == []


def test_valid_payload_reaches_registry():
    provider = FakeProvider([posting("1")])
    reg = registry_with(provider)
    out = pt.run_monitor_from_payload(
        {"profile": "ops", "mode": "one"},
        env={pt.FLAG_ENV: "1"},
        registry=reg,
    )
    assert out["ok"] is True
    assert out["unique"] == 1
    assert out["budget"]["mode"] == "one"


# --------------------------------------------------------------------------- #
# no secrets / standalone module
# --------------------------------------------------------------------------- #
def test_summary_is_secret_free():
    provider = FakeProvider([posting("1")])
    out = pt.run_monitor(registry_with(provider), profile="ops")
    blob = str(out).lower()
    for forbidden in ("supersecret", "hunter2", "password", "api_key"):
        assert forbidden not in blob
    assert "[redacted]" in out["items"][0]["url"].lower()
    assert "supersecret" not in out["items"][0]["url"].lower()


def test_personal_tasks_is_framework_free():
    for forbidden in ("celery", "fastapi", "httpx", "redis"):
        assert forbidden not in pt.__dict__


# --------------------------------------------------------------------------- #
# Celery + worker wiring
# --------------------------------------------------------------------------- #
def test_route_and_task_registered():
    pytest.importorskip("celery")
    import celery_app

    assert "personal.monitor_run" in celery_app.app.tasks
    assert celery_app.app.conf.task_routes["personal.monitor_run"]["queue"] == "personal_monitor"
    # existing routes are untouched
    assert celery_app.app.conf.task_routes["send_alert"]["queue"] == "observability"
    assert celery_app.app.conf.task_default_queue == "backup"


def test_task_wrapper_is_inert_with_flag_off(monkeypatch):
    pytest.importorskip("celery")
    import celery_app

    monkeypatch.setenv(pt.FLAG_ENV, "0")
    result = celery_app.personal_monitor_run.apply(kwargs={"payload": {}}).get()
    assert result["skipped"] is True
    assert result["reason"] == "monitor_disabled"


def test_task_wrapper_is_noop_with_no_providers(monkeypatch):
    pytest.importorskip("celery")
    import celery_app

    monkeypatch.setenv(pt.FLAG_ENV, "1")
    result = celery_app.personal_monitor_run.apply(kwargs={"payload": {}}).get()
    assert result["ok"] is True
    assert result["reason"] == "no_providers"
    assert result["items"] == []


def test_task_wrapper_invalid_payload_is_safe(monkeypatch):
    pytest.importorskip("celery")
    import celery_app

    monkeypatch.setenv(pt.FLAG_ENV, "1")
    result = celery_app.personal_monitor_run.apply(kwargs={"payload": "garbage"}).get()
    assert result["ok"] is False
    assert result["reason"] == "invalid_payload"


def test_worker_queues_monitor_flag_off_is_unchanged():
    assert worker.worker_queues({}) == ["backup", "observability"]
    assert worker.worker_queues({pt.FLAG_ENV: "0"}) == ["backup", "observability"]
    assert worker.worker_queues(
        {"CELERY_QUEUES": "backup,observability", pt.FLAG_ENV: "0"}
    ) == ["backup", "observability"]


def test_worker_queues_monitor_flag_on_adds_queue():
    assert worker.worker_queues({pt.FLAG_ENV: "1"}) == [
        "backup",
        "observability",
        "personal_monitor",
    ]
    assert worker.worker_queues(
        {"GATEWAY_ENABLED": "1", pt.FLAG_ENV: "1"}
    ) == ["backup", "observability", "gateway", "personal_monitor"]


def test_worker_queues_do_not_duplicate_explicit_queue():
    queues = worker.worker_queues(
        {"CELERY_QUEUES": "backup,personal_monitor", pt.FLAG_ENV: "1"}
    )
    assert queues == ["backup", "personal_monitor"]


def test_monitor_wiring_uses_fixture_provider_and_skips_notify(tmp_path):
    import json

    path = tmp_path / "jobs.json"
    path.write_text(
        json.dumps(
            [
                {
                    "source": "linkedin",
                    "source_job_id": "job-1",
                    "title": "Backend Python",
                    "company": "Acme",
                    "location": "Remote LATAM",
                    "url": "https://example.test/1",
                    "remote": True,
                }
            ]
        ),
        encoding="utf-8",
    )
    env = {
        pt.FLAG_ENV: "1",
        "PERSONAL_SOURCE_PROVIDER": "fixture",
        "PERSONAL_FIXTURE_PATH": str(path),
    }
    out = pt.run_monitor_from_payload({"limit": 10}, env=env)
    assert out["ok"] is True
    assert out["unique"] == 1
    assert out["notification"]["skipped"] is True
    assert out["notification"]["reason"] == "notify_disabled"
