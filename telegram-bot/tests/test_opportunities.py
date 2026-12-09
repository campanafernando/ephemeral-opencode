"""Tests for the durable LinkedIn opportunity inbox."""

from __future__ import annotations

from opportunities import OpportunityStore, normalize_url


def test_normalize_url_strips_tracking_and_trailing_slash():
    assert (
        normalize_url(
            "https://www.linkedin.com/jobs/view/1/?trk=abc#frag"
        )
        == "https://www.linkedin.com/jobs/view/1"
    )
    assert normalize_url("https://www.linkedin.com/jobs/view/1") == (
        "https://www.linkedin.com/jobs/view/1"
    )
    assert normalize_url("javascript:alert(1)") == ""
    assert normalize_url("not-a-url") == ""
    assert normalize_url("https://www.linkedin.com:bad/jobs/1") == ""


def test_upsert_dedupes_and_preserves_applied(tmp_path):
    store = OpportunityStore(tmp_path / "bot.db")
    assert store.upsert(
        "https://www.linkedin.com/jobs/view/1/?trk=x",
        title="Python",
        channel="linkedin_easy_apply",
    )
    assert not store.upsert(
        "https://www.linkedin.com/jobs/view/1",
        title="Python 2",
    )
    assert store.status("https://www.linkedin.com/jobs/view/1/") == "new"
    assert store.mark_applied("https://www.linkedin.com/jobs/view/1")
    assert store.is_applied("https://www.linkedin.com/jobs/view/1/?trk=y")
    # A later digest marking it seen must not downgrade applied.
    store.mark_seen(["https://www.linkedin.com/jobs/view/1"])
    assert store.status("https://www.linkedin.com/jobs/view/1") == "applied"
    store.close()


def test_mark_applied_inserts_unknown_url_and_filters(tmp_path):
    store = OpportunityStore(tmp_path / "bot.db")
    url = "https://www.linkedin.com/jobs/view/42/"

    assert store.mark_applied(url)
    assert store.status(url) == "applied"
    assert store.applied_urls() == {url.rstrip("/")}
    store.close()


def test_list_new_persists_across_reopen(tmp_path):
    path = tmp_path / "bot.db"
    store = OpportunityStore(path)
    store.upsert_many(
        [
            {
                "url": "https://www.linkedin.com/jobs/view/1/",
                "title": "One",
                "company": "Acme",
                "channel": "external_ats",
            },
            {
                "url": "https://www.linkedin.com/jobs/view/2/",
                "title": "Two",
                "channel": "gupy",
            },
        ],
        status="new",
        source="operator",
    )
    store.mark_seen(["https://www.linkedin.com/jobs/view/2/"])
    assert [item["url"] for item in store.new(limit=10)] == [
        "https://www.linkedin.com/jobs/view/1"
    ]
    store.close()

    reopened = OpportunityStore(path)
    assert reopened.status("https://www.linkedin.com/jobs/view/1") == "new"
    assert reopened.status("https://www.linkedin.com/jobs/view/2") == "seen"
    assert "jobs/view/1" not in repr(reopened)
    reopened.close()
