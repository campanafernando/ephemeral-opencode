from __future__ import annotations

import personal_posts_browser as ppb


RAW = [
    {
        "t": (
            "Publicação no feed\n\n"
            "Bruno Hauck\n\n"
            "1 h\n\n"
            "#mentornerd\n\n"
            "[Senior Backend Engineer / AI (LATAM)]\n"
            "https://lnkd.in/dnRxFP55\n"
            "[Senior Python Back-End Engineer - AWS Serverless (Latam)]\n"
            "https://lnkd.in/dnR-x8J5\n"
            "Remote LATAM contractor role with Python, AWS Lambda, API Gateway, "
            "RDS/Aurora, DynamoDB, SQS and EventBridge. Senior ownership of "
            "production APIs and English communication required."
        )
    }
]


def test_parse_posts_extracts_author_links_and_snippet():
    results = ppb._parse_posts(RAW, limit=5)

    assert len(results) == 1
    item = results[0]
    assert item["company"] == "Bruno Hauck"
    assert item["url"] == "https://lnkd.in/dnRxFP55"
    assert "Python Back-End" in item["snippet"]
    assert "https://lnkd.in/dnR-x8J5" in item["links"]
    assert item["window_days"] == 30


def test_search_linkedin_posts_uses_browser(monkeypatch):
    class FakeMouse:
        def wheel(self, *_args):
            return None

    class FakePage:
        def __init__(self) -> None:
            self.mouse = FakeMouse()
            self.goto_url = ""

        def goto(self, url, **_kwargs):
            self.goto_url = url

        def wait_for_timeout(self, _ms):
            return None

        def evaluate(self, _script):
            return RAW

    class FakeLease:
        def __init__(self, page) -> None:
            self.page = page
            self.owned = True

    class FakeSession:
        def __init__(self) -> None:
            self.page = FakePage()
            self.disconnected = False

        def acquire_page(self, **_kwargs):
            return FakeLease(self.page)

        def disconnect(self):
            self.disconnected = True

    session = FakeSession()
    monkeypatch.setattr("browser_runner.CdpBrowserSession", lambda: session)

    result = ppb.search_linkedin_posts("python backend ai remote latam", limit=3)

    assert result["source"] == "browser"
    assert result["results"][0]["company"] == "Bruno Hauck"
    assert "datePosted" in session.page.goto_url
    assert session.disconnected is True
