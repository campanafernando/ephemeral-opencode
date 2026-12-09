from __future__ import annotations

import json

import pytest

import personal_monitor as pm
from personal_providers import (
    ALLOWLIST_ENV,
    FIXTURE_PATH_ENV,
    PROVIDER_ENV,
    FixtureError,
    FixtureSourceProvider,
    build_registry_from_env,
    load_fixture,
)


def write_fixture(tmp_path, entries):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def entry(**overrides):
    data = {
        "source": "linkedin",
        "source_job_id": "job-1",
        "title": "Backend Python Engineer",
        "company": "Acme",
        "location": "Remote LATAM",
        "url": "https://example.test/jobs/1",
        "remote": True,
        "description": "Python FastAPI backend",
    }
    data.update(overrides)
    return data


def test_load_fixture_validates_and_normalizes(tmp_path):
    path = write_fixture(tmp_path, [entry(), entry(source_job_id="job-2", title="Fullstack")])
    postings = load_fixture(path)
    assert [p.source_job_id for p in postings] == ["job-1", "job-2"]
    assert postings[0].remote is True
    assert postings[0].source == "linkedin"


@pytest.mark.parametrize(
    "payload",
    [
        {"not": "a list"},
        [{"title": "x", "remote": "yes"}],
        [{"title": "x", "source_job_id": 1}],
        [{"company": "Acme"}],
    ],
)
def test_load_fixture_rejects_malformed(tmp_path, payload):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(FixtureError):
        load_fixture(path)


def test_fixture_provider_search_and_detail(tmp_path):
    path = write_fixture(
        tmp_path,
        [
            entry(),
            entry(source_job_id="job-2", title="Frontend", remote=False, location="São Paulo"),
        ],
    )
    provider = FixtureSourceProvider(path)
    assert provider.capabilities().max_page_size >= 1
    assert provider.healthcheck() is True

    remote = provider.search(pm.SearchQuery(keywords="python", remote_only=True, limit=10))
    assert [p.source_job_id for p in remote] == ["job-1"]
    assert provider.fetch_detail("job-2").title == "Frontend"
    assert provider.fetch_detail("missing") is None


def test_build_registry_from_env(tmp_path):
    path = write_fixture(tmp_path, [entry()])
    env = {PROVIDER_ENV: "fixture", FIXTURE_PATH_ENV: str(path)}
    registry = build_registry_from_env(env)
    assert registry.names() == ("fixture",)
    assert registry.is_enabled("fixture") is True

    for bad in (
        {},
        {PROVIDER_ENV: "unknown", FIXTURE_PATH_ENV: str(path)},
        {PROVIDER_ENV: "fixture"},
        {PROVIDER_ENV: "fixture", FIXTURE_PATH_ENV: str(path), ALLOWLIST_ENV: "other"},
        {PROVIDER_ENV: "0", FIXTURE_PATH_ENV: str(path)},
    ):
        assert build_registry_from_env(bad).names() == ()
