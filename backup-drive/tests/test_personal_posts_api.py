"""HTTP tests for the recent-publications evidence route."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import personal_api  # noqa: E402

TOKEN = "personal-ops-posts-token-123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PATH = "/api/personal/posts/search"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PERSONAL_OPS_ENABLED", "1")
    monkeypatch.setenv("PERSONAL_OPS_TOKEN", TOKEN)
    monkeypatch.setenv("PERSONAL_OPS_LINKEDIN_ENABLED", "1")
    return TestClient(api.app)


def test_posts_search_returns_recent_publications(client, monkeypatch):
    calls = []

    def fake_search(query, *, limit=5):
        calls.append((query, limit))
        return {
            "results": [
                {
                    "title": "Python backend remote LATAM",
                    "url": "https://www.linkedin.com/posts/acme_python",
                    "company": "Acme",
                    "channel": "web_post",
                    "snippet": "Hiring remote LATAM engineers",
                    "posted_at": None,
                    "window_days": 7,
                }
            ],
            "reason": None,
            "window_days": 7,
        }

    monkeypatch.setattr(personal_api, "search_recent_publications", fake_search)

    response = client.post(
        PATH,
        headers=AUTH,
        json={"keywords": "python backend ai remote latam", "limit": 3},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 1
    assert body["results"][0]["channel"] == "web_post"
    assert calls == [("python backend ai remote latam", 3)]


def test_posts_search_requires_query_and_auth(client):
    assert client.post(PATH, headers=AUTH, json={}).status_code == 400
    assert client.post(PATH, json={"keywords": "python"}).status_code == 401
