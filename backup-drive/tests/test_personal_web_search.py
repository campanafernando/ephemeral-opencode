"""Offline tests for the recent LinkedIn publication/web evidence provider."""

from __future__ import annotations

import json
import urllib.parse

import pytest

from personal_web_search import (
    DUCKDUCKGO_HTML_URL,
    FetchError,
    search_recent_publications,
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def result(
    href: str,
    title: str,
    snippet: str = "",
) -> str:
    return f"""
    <div class="result results_links results_links_deep web-result">
      <div class="links_main links_deep result__body">
        <h2 class="result__title">
          <a rel="nofollow" class="result__a" href="{href}">{title}</a>
        </h2>
        <a class="result__snippet" href="{href}">{snippet}</a>
      </div>
    </div>
    """


def page(*items: str) -> str:
    return "<html><body>" + "".join(items) + "</body></html>"


def ddg_redirect(target: str) -> str:
    return "//duckduckgo.com/l/?uddg=" + urllib.parse.quote(target, safe="") + "&rut=tracking"


def make_fetcher(mapping):
    calls = []

    def fetcher(url, *, timeout):
        calls.append((url, timeout))
        parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        window = (parsed.get("df") or [""])[0]
        value = mapping.get(window, "")
        if isinstance(value, BaseException):
            raise value
        return value

    return fetcher, calls


def window_of(url: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("df", [""])[0]


# --------------------------------------------------------------------------- #
# preferred window / basic normalization
# --------------------------------------------------------------------------- #
def test_preferred_week_returns_clean_results_without_fallback():
    body = page(
        result(
            ddg_redirect(
                "https://www.linkedin.com/posts/acme_python-backend"
                "?utm_source=feed&trk=public#comments"
            ),
            "Acme Corp on LinkedIn: Python &amp; FastAPI backend role",
            "We build APIs. 2d &#183;",
        ),
        result(
            "https://www.linkedin.com/pulse/backend-notes-2026-11-28?trk=x#top",
            "Backend notes",
            "Published 2026-11-28 by the platform team.",
        ),
    )
    fetcher, calls = make_fetcher({"w": body})

    outcome = search_recent_publications("python backend", fetcher=fetcher, limit=5)

    assert outcome["reason"] is None
    assert outcome["window_days"] == 7
    assert outcome["source"] == "duckduckgo_html"
    assert len(calls) == 1
    assert window_of(calls[0][0]) == "w"
    assert calls[0][1] > 0

    first, second = outcome["results"]
    assert first == {
        "title": "Acme Corp on LinkedIn: Python & FastAPI backend role",
        "url": "https://www.linkedin.com/posts/acme_python-backend",
        "company": "Acme Corp",
        "channel": "web_post",
        "snippet": "We build APIs. 2d \u00b7",
        "posted_at": None,
        "window_days": 7,
    }
    assert second["url"] == "https://www.linkedin.com/pulse/backend-notes-2026-11-28"
    assert second["posted_at"] == "2026-11-28"


def test_empty_preferred_window_falls_back_to_month_and_marks_window():
    month_body = page(
        result(
            "https://www.linkedin.com/posts/example_python",
            "Example on LinkedIn: Python backend opening",
            "See the post",
        )
    )
    fetcher, calls = make_fetcher(
        {"w": page("<p>No results found for that query.</p>"), "m": month_body}
    )

    outcome = search_recent_publications("python backend", fetcher=fetcher, limit=5)

    assert [window_of(url) for url, _ in calls] == ["w", "m"]
    assert outcome["reason"] is None
    assert outcome["window_days"] == 30
    assert len(outcome["results"]) == 1
    assert outcome["results"][0]["window_days"] == 30


def test_both_windows_empty_returns_reason_and_last_window():
    fetcher, calls = make_fetcher({"w": page(), "m": page("<p>nothing</p>")})

    outcome = search_recent_publications("python", fetcher=fetcher)

    assert len(calls) == 2
    assert outcome["results"] == []
    assert outcome["reason"] == "no_results"
    assert outcome["window_days"] == 30


# --------------------------------------------------------------------------- #
# sanitization
# --------------------------------------------------------------------------- #
def test_html_entities_are_unescaped_in_title_and_snippet():
    body = page(
        result(
            "https://www.linkedin.com/posts/acme_rd",
            "R&amp;D &quot;Python&quot; &#38; FastAPI &lt;backend&gt;",
            "Caf&eacute; team &amp; APIs",
        )
    )
    fetcher, _ = make_fetcher({"w": body})

    item = search_recent_publications("python", fetcher=fetcher)["results"][0]

    # Entities are decoded; literal tag-like text is removed for safety.
    assert item["title"] == 'R&D "Python" & FastAPI'
    assert item["snippet"] == "Café team & APIs"


def test_urls_drop_query_fragment_and_redirect_tokens():
    body = page(
        result(
            ddg_redirect(
                "https://www.linkedin.com/posts/acme_post"
                "?utm_campaign=x&trk=abc&session=SECRET#frag"
            ),
            "Acme on LinkedIn: post",
            "snippet",
        )
    )
    fetcher, _ = make_fetcher({"w": body})

    outcome = search_recent_publications("python", fetcher=fetcher)

    url = outcome["results"][0]["url"]
    assert url == "https://www.linkedin.com/posts/acme_post"
    serialized = json.dumps(outcome)
    for leaked in ("uddg", "utm_", "trk", "session", "SECRET", "#"):
        assert leaked not in serialized


def test_rejects_jobs_non_http_mailto_and_unrelated_hosts():
    body = page(
        result("javascript:alert(1)", "bad javascript"),
        result("mailto:someone@example.test", "bad mailto"),
        result("https://www.linkedin.com/jobs/view/123", "LinkedIn job"),
        result("https://evil.example/posts/acme", "unrelated host"),
        result("https://www.linkedin.com/feed/update/urn:li:activity:1", "feed update"),
        result("https://www.linkedin.com/posts/acme_good", "Acme on LinkedIn: good post"),
    )
    fetcher, _ = make_fetcher({"w": body})

    results = search_recent_publications("python", fetcher=fetcher)["results"]

    assert [item["url"] for item in results] == [
        "https://www.linkedin.com/posts/acme_good"
    ]


def test_duplicate_urls_are_deduplicated_and_limit_is_applied():
    body = page(
        result("https://www.linkedin.com/posts/acme_one", "One on LinkedIn: a", "s1"),
        result("https://www.linkedin.com/posts/acme_one?trk=dup", "One again", "s2"),
        result("https://www.linkedin.com/posts/acme_two", "Two on LinkedIn: b", "s3"),
    )
    fetcher, _ = make_fetcher({"w": body})

    results = search_recent_publications("python", fetcher=fetcher, limit=1)["results"]

    assert len(results) == 1
    assert results[0]["url"] == "https://www.linkedin.com/posts/acme_one"


def test_company_is_only_taken_from_explicit_linkedin_prefix():
    body = page(
        result(
            "https://www.linkedin.com/posts/acme_one",
            "How to use LinkedIn for jobs",
            "advice",
        )
    )
    fetcher, _ = make_fetcher({"w": body})

    item = search_recent_publications("python", fetcher=fetcher)["results"][0]

    assert item["company"] == ""


# --------------------------------------------------------------------------- #
# graceful failures
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (TimeoutError("slow"), "timeout"),
        (OSError("dns"), "fetch_failed"),
        (FetchError("blocked"), "blocked"),
        (FetchError("http_error"), "http_error"),
    ],
)
def test_fetch_failure_returns_empty_with_reason(error, reason):
    fetcher, calls = make_fetcher({"w": error})

    outcome = search_recent_publications("python", fetcher=fetcher)

    assert outcome["results"] == []
    assert outcome["reason"] == reason
    assert len(calls) == 1
    assert "http" not in json.dumps(outcome["results"])


def test_blocked_page_is_reported_without_parsing_results():
    body = page(
        '<div id="anomaly-modal">Unusual traffic from your network</div>',
        result("https://www.linkedin.com/posts/acme_x", "Acme on LinkedIn: x"),
    )
    fetcher, _ = make_fetcher({"w": body})

    outcome = search_recent_publications("python", fetcher=fetcher)

    assert outcome["results"] == []
    assert outcome["reason"] == "blocked"


def test_invalid_fetcher_payload_returns_reason_not_exception():
    def fetcher(url, *, timeout):
        return object()

    outcome = search_recent_publications("python", fetcher=fetcher)

    assert outcome["results"] == []
    assert outcome["reason"] == "invalid_response"


def test_empty_query_does_not_call_fetcher():
    fetcher, calls = make_fetcher({"w": page()})

    outcome = search_recent_publications("   ", fetcher=fetcher)

    assert calls == []
    assert outcome["results"] == []
    assert outcome["reason"] == "empty_query"
    assert outcome["window_days"] is None


# --------------------------------------------------------------------------- #
# PII / request hygiene
# --------------------------------------------------------------------------- #
def test_request_has_only_query_and_date_filter_no_tracking_params():
    fetcher, calls = make_fetcher({"w": page()})

    search_recent_publications("python backend remote", fetcher=fetcher)

    parsed = urllib.parse.urlsplit(calls[0][0])
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == DUCKDUCKGO_HTML_URL
    params = urllib.parse.parse_qs(parsed.query)
    assert set(params) == {"q", "df"}
    assert params["df"] == ["w"]
    assert "site:linkedin.com/posts" in params["q"][0]
    assert "site:linkedin.com/pulse" in params["q"][0]


def test_result_shape_is_stable_and_json_safe():
    fetcher, _ = make_fetcher(
        {
            "w": page(
                result(
                    "https://www.linkedin.com/posts/acme_x",
                    "Acme on LinkedIn: x",
                    "2d ago",
                )
            )
        }
    )

    outcome = search_recent_publications("python", fetcher=fetcher)
    item = outcome["results"][0]

    assert set(item) == {
        "title",
        "url",
        "company",
        "channel",
        "snippet",
        "posted_at",
        "window_days",
    }
    assert item["channel"] == "web_post"
    assert item["posted_at"] is None
    json.dumps(outcome)
