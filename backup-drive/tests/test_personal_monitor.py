"""Tests for the standalone personal monitor building blocks.

These tests are deliberately offline: no Celery, no network, no env/secrets.
They cover dedupe stability, registry allowlisting, budget shaping and the
absence of side effects on registration/description.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import personal_monitor as pm


# --------------------------------------------------------------------------- #
# fakes
# --------------------------------------------------------------------------- #
class FakeSource:
    name = "linkedin"

    def __init__(self, *, healthy: bool = True, explode: bool = False) -> None:
        self.healthy = healthy
        self.explode = explode
        self.search_calls = 0

    def capabilities(self) -> pm.ProviderCapabilities:
        return pm.ProviderCapabilities(supports_pagination=True, max_page_size=25)

    def search(self, query: pm.SearchQuery):
        self.search_calls += 1
        return [self.fetch_detail("1")]

    def fetch_detail(self, source_job_id: str):
        return pm.JobPosting(
            source=self.name,
            source_job_id=source_job_id,
            title="Backend Engineer",
            company="Acme",
            url=f"https://example.com/jobs/{source_job_id}",
        )

    def healthcheck(self) -> bool:
        if self.explode:
            raise RuntimeError("boom token=supersecret")
        return self.healthy


def make_posting(**overrides) -> pm.JobPosting:
    base = dict(
        source="LinkedIn",
        source_job_id="job-123",
        title="Backend Engineer",
        company="Acme",
        location="Remote",
        url="https://example.com/jobs/123?utm_source=feed&utm_campaign=x",
        description="first description",
        fetched_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    base.update(overrides)
    return pm.JobPosting(**base)


# --------------------------------------------------------------------------- #
# dedupe stability
# --------------------------------------------------------------------------- #
def test_dedupe_key_is_stable_ignoring_volatile_fields():
    first = make_posting()
    second = make_posting(
        description="completely different body",
        fetched_at=datetime(2026, 2, 2, tzinfo=timezone.utc),
        salary="$100k",
    )
    assert pm.dedupe_key(first) == pm.dedupe_key(second)
    assert pm.dedupe_key(first).startswith("monitor:job:")
    # deterministic across repeated calls
    assert pm.dedupe_key(first) == pm.dedupe_key(first)


def test_dedupe_key_uses_id_over_url_and_title():
    by_id = make_posting(source_job_id="abc")
    different_url_same_id = make_posting(
        source_job_id="abc", url="https://other.example/xyz", title="Different"
    )
    assert pm.dedupe_key(by_id) == pm.dedupe_key(different_url_same_id)

    other_id = make_posting(source_job_id="def")
    assert pm.dedupe_key(by_id) != pm.dedupe_key(other_id)


def test_dedupe_key_url_fallback_strips_tracking_and_trailing_slash():
    a = make_posting(source_job_id="", url="https://Example.com/jobs/9/?utm_source=x")
    b = make_posting(source_job_id="", url="https://example.com/jobs/9")
    assert pm.dedupe_key(a) == pm.dedupe_key(b)


def test_dedupe_key_profile_is_namespaced_and_safe():
    key = pm.dedupe_key(make_posting(), profile="Alice Smith")
    assert key.startswith("monitor:job:alice_smith:")
    assert pm.dedupe_key(make_posting(), profile="alice smith") == key
    # no profile and profile keys never collide
    assert key != pm.dedupe_key(make_posting())


# --------------------------------------------------------------------------- #
# run idempotency helpers
# --------------------------------------------------------------------------- #
def test_monitor_run_key_format_and_normalization():
    assert pm.monitor_run_key("Alice Smith", 42) == "monitor:run:alice_smith:42"
    assert pm.monitor_run_key("  Ops  ", "2026-01-01") == "monitor:run:ops:2026-01-01"


def test_time_bucket_is_stable_within_window():
    base = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
    same_hour = base + timedelta(minutes=30)
    next_hour = base + timedelta(hours=1)
    assert pm.time_bucket(base, 3600) == pm.time_bucket(same_hour, 3600)
    assert pm.time_bucket(base, 3600) != pm.time_bucket(next_hour, 3600)
    with pytest.raises(ValueError):
        pm.time_bucket(base, 0)


def test_is_duplicate_run_detects_same_bucket_only():
    base = datetime(2026, 3, 1, 12, 5, tzinfo=timezone.utc)
    key = pm.monitor_run_key_for("ops", now=base, window_seconds=3600)
    assert key == pm.monitor_run_key("ops", pm.time_bucket(base, 3600))
    assert pm.is_duplicate_run(key, "ops", now=base + timedelta(minutes=10), window_seconds=3600)
    assert not pm.is_duplicate_run(key, "ops", now=base + timedelta(hours=1), window_seconds=3600)
    assert not pm.is_duplicate_run(None, "ops", now=base, window_seconds=3600)


# --------------------------------------------------------------------------- #
# registry: allowlist, enable/disable, capabilities, health
# --------------------------------------------------------------------------- #
def test_registry_rejects_names_outside_allowlist():
    reg = pm.ProviderRegistry(["linkedin"])
    with pytest.raises(pm.ProviderNotAllowed):
        reg.register("indeed", FakeSource)

    # allowlist is dynamic
    reg.allow("Indeed")
    reg.register("indeed", FakeSource)
    assert "indeed" in reg
    reg.revoke("indeed")
    assert "indeed" not in reg
    assert not reg.is_allowed("indeed")


def test_registry_registration_is_case_insensitive_and_deduped():
    reg = pm.ProviderRegistry("LinkedIn")
    reg.register("LinkedIn", FakeSource)
    with pytest.raises(ValueError):
        reg.register("linkedin", FakeSource)
    reg.register("linkedin", FakeSource, replace=True)
    assert reg.names() == ("linkedin",)


def test_registry_accepts_allowlist_generator():
    reg = pm.ProviderRegistry(name for name in ["linkedin", "indeed"])
    assert reg.is_allowed("linkedin")
    assert reg.is_allowed("indeed")
    reg.register("indeed", FakeSource)
    assert "indeed" in reg


def test_registry_get_and_toggle():
    reg = pm.ProviderRegistry(["linkedin"])
    reg.register("linkedin", FakeSource)
    src = reg.get("linkedin")
    assert isinstance(src, FakeSource)
    assert reg.is_enabled("linkedin")

    reg.disable("linkedin")
    assert not reg.is_enabled("linkedin")
    with pytest.raises(pm.ProviderDisabled):
        reg.get("linkedin")

    reg.enable("linkedin")
    assert isinstance(reg.get("linkedin"), FakeSource)

    with pytest.raises(pm.ProviderNotFound):
        reg.get("missing")


def test_registry_capabilities_and_description_are_secret_free():
    reg = pm.ProviderRegistry(["linkedin"])
    reg.register(
        "linkedin",
        FakeSource,
        capabilities=pm.ProviderCapabilities(requires_auth=True, notes=("oauth",)),
    )
    caps = reg.capabilities("linkedin").to_dict()
    assert caps["requires_auth"] is True
    assert caps["notes"] == ["oauth"]

    desc = reg.describe()
    assert desc[0]["name"] == "linkedin"
    assert desc[0]["enabled"] is True
    blob = str(desc).lower()
    for forbidden in ("token", "password", "secret", "api_key"):
        assert forbidden not in blob


def test_registry_health_metadata_is_redacted():
    reg = pm.ProviderRegistry(["linkedin"])
    reg.register("linkedin", FakeSource)

    health = reg.set_health("linkedin", status="degraded", detail="token=supersecret")
    assert health.detail == "[REDACTED]"
    assert "supersecret" not in str(health.to_dict())

    checked = reg.check_health("linkedin")
    assert checked.status == "healthy"
    assert checked.latency_ms is not None
    assert checked.consecutive_failures == 0


def test_registry_check_health_handles_errors_without_raising():
    reg = pm.ProviderRegistry(["linkedin"])
    reg.register("linkedin", lambda: FakeSource(explode=True))
    checked = reg.check_health("linkedin")
    assert checked.status == "down"
    assert checked.consecutive_failures == 1
    assert "supersecret" not in checked.detail
    assert "[REDACTED]" in checked.detail


# --------------------------------------------------------------------------- #
# budget / rate modes
# --------------------------------------------------------------------------- #
def test_budget_mode_defaults():
    one = pm.resolve_budget("one")
    few = pm.resolve_budget("few")
    many = pm.resolve_budget("many")
    assert (one.per_day, one.per_run) == (1, 1)
    assert (few.per_day, few.per_run) == (3, 2)
    assert (many.per_day, many.per_run) == (10, 5)
    assert pm.daily_limit("many") == 10
    assert pm.daily_limit("bogus") == 1


def test_unknown_budget_mode_falls_back_to_safest():
    b = pm.resolve_budget("unlimited")
    assert b.mode == "one"
    assert b.per_day == 1
    assert b.per_run == 1


def test_operator_budget_defaults_and_day_alias():
    operator = pm.resolve_budget("operator")
    assert "operator" in pm.BUDGET_MODES
    assert operator.mode == "operator"
    assert (operator.per_day, operator.per_run) == (200, 20)
    assert operator.per_day == pm.OPERATOR_DAILY_CEILING
    assert operator.min_interval_seconds <= 60
    assert operator.soft is True

    # "day" is an alias and canonicalizes to operator
    day = pm.resolve_budget("day")
    assert day == operator
    assert pm.resolve_budget("all-day") == operator
    assert pm.daily_limit("day") == 200
    assert pm.daily_limit("operator") == 200

    # strict modes are unaffected and remain hard
    assert pm.resolve_budget("many").soft is False
    assert pm.resolve_budget("one").soft is False


def test_operator_budget_clamps_to_ceiling_but_allows_fewer():
    # asking for more than the operator ceiling is clamped down
    capped = pm.resolve_budget("operator", per_day=9999, per_run=9999)
    assert (capped.per_day, capped.per_run) == (200, 20)

    # but the high ceiling is configurable downward
    chosen = pm.resolve_budget("operator", per_day=120, per_run=12)
    assert (chosen.per_day, chosen.per_run) == (120, 12)

    # per_run never exceeds per_day, and junk/negative collapses to zero
    bounded = pm.resolve_budget("day", per_day=5, per_run=20)
    assert bounded.per_run == 5
    zero = pm.resolve_budget("day", per_day=-1, per_run="nope")
    assert (zero.per_day, zero.per_run) == (0, 0)


def test_operator_soft_budget_warns_instead_of_refusing():
    operator = pm.resolve_budget("operator")
    # over both ceilings: still allowed, but over_budget flags the pressure
    assert operator.allows(used_today=10_000, used_this_run=10_000, seconds_since_last=10_000)
    assert operator.over_budget(used_today=10_000, used_this_run=10_000)
    # the short spacing guard remains hard
    assert not operator.allows(used_today=0, used_this_run=0, seconds_since_last=1)
    # strict modes still hard-refuse past their ceilings
    many = pm.resolve_budget("many")
    assert not many.allows(used_today=10, used_this_run=0, seconds_since_last=10_000)


def test_explicit_one_still_wins():
    # mode "one" never escalates, even with high explicit counts
    one = pm.resolve_budget("one", per_day=200, per_run=20)
    assert (one.mode, one.per_day, one.per_run, one.soft) == ("one", 1, 1, False)
    # and an explicit "one" request inside operator is honored exactly
    explicit = pm.resolve_budget("operator", per_day=1, per_run=1)
    assert (explicit.per_day, explicit.per_run) == (1, 1)


def test_budget_shaping_clamps_down_and_never_escalates():
    # asking for more than the mode allows is clamped to the mode ceiling
    capped = pm.resolve_budget("one", per_day=99, per_run=99)
    assert (capped.per_day, capped.per_run) == (1, 1)

    # asking for fewer is allowed, per_run is bounded by per_day
    smaller = pm.resolve_budget("many", per_day=4, per_run=99)
    assert smaller.per_day == 4
    assert smaller.per_run == 4

    # negative / junk values collapse to zero, not a crash
    zero = pm.resolve_budget("few", per_day=-3, per_run="nope")
    assert (zero.per_day, zero.per_run) == (0, 0)


def test_budget_allows_respects_limits_and_interval():
    b = pm.resolve_budget("few")
    assert b.allows(used_today=0, used_this_run=0, seconds_since_last=10_000)
    assert not b.allows(used_today=3, used_this_run=0, seconds_since_last=10_000)
    assert not b.allows(used_today=0, used_this_run=2, seconds_since_last=10_000)
    assert not b.allows(
        used_today=0, used_this_run=0, seconds_since_last=b.min_interval_seconds - 1
    )


def test_budget_serialization_has_no_secrets():
    blob = str(pm.resolve_budget("many").to_dict()).lower()
    for forbidden in ("token", "password", "secret"):
        assert forbidden not in blob


# --------------------------------------------------------------------------- #
# no side effects
# --------------------------------------------------------------------------- #
def test_register_and_describe_do_not_instantiate_provider():
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        raise AssertionError("factory must not run during registration/description")

    reg = pm.ProviderRegistry(["linkedin"])
    reg.register("linkedin", factory, capabilities=pm.ProviderCapabilities())
    reg.describe()
    reg.capabilities("linkedin")
    reg.health("linkedin")
    reg.disable("linkedin")
    reg.enable("linkedin")
    reg.set_health("linkedin", status="healthy")
    assert calls["n"] == 0

    # only an explicit fetch instantiates
    with pytest.raises(AssertionError):
        reg.get("linkedin")
    assert calls["n"] == 1


def test_pure_helpers_do_not_mutate_inputs():
    posting = make_posting()
    before = posting.to_dict()
    pm.dedupe_key(posting)
    pm.dedupe_key(posting, profile="ops")
    assert posting.to_dict() == before

    base = datetime(2026, 4, 1, 8, 0, tzinfo=timezone.utc)
    pm.monitor_run_key_for("ops", now=base)
    pm.time_bucket(base, 3600)
    assert base == datetime(2026, 4, 1, 8, 0, tzinfo=timezone.utc)


def test_module_is_standalone_and_exposes_queue_constants():
    assert pm.QUEUE_PERSONAL_MONITOR == "personal_monitor"
    assert pm.QUEUE_PERSONAL_APPLY == "personal_apply"
    # No framework clients are imported into this module's namespace.
    for forbidden in ("celery", "fastapi", "httpx", "redis"):
        assert forbidden not in pm.__dict__
