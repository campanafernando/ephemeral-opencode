from __future__ import annotations

import notifications
from personal_notify import (
    MAX_DIGEST_LINES,
    NOTIFY_FLAG_ENV,
    render_monitor_digest,
    send_monitor_digest,
)


def summary(items=(), unique=None):
    return {
        "ok": True,
        "unique": len(items) if unique is None else unique,
        "items": list(items),
    }


def item(n=1, source="linkedin"):
    return {
        "title": f"Backend {n}",
        "company": "Acme",
        "location": "Remote LATAM",
        "source": source,
    }


def test_zero_new_is_mon_not_job():
    text = render_monitor_digest(summary([]))
    assert text.startswith("[MON]")
    assert "[JOB]" not in text
    assert "#generic" in text
    assert len(text.splitlines()) <= MAX_DIGEST_LINES


def test_opportunities_use_job_tag_and_provider():
    text = render_monitor_digest(summary([item(1), item(2)]))
    assert text.startswith("[JOB]")
    assert "#linkedin" in text
    assert len(text.splitlines()) <= MAX_DIGEST_LINES


def test_digest_is_capped_and_redacted():
    items = [item(i) for i in range(20)]
    for entry in items:
        entry["title"] = "Backend token=supersecret"
    text = render_monitor_digest(summary(items))
    assert len(text.splitlines()) <= MAX_DIGEST_LINES
    assert "supersecret" not in text


class FakeProvider:
    name = "telegram"

    def __init__(self):
        self.sent = []

    def send_alert(self, text):
        self.sent.append(text)
        return notifications.DeliveryResult(ok=True, reason="sent", attempts=1, status_code=200)


class ExplodingProvider:
    name = "explode"

    def send_alert(self, text):
        raise AssertionError("provider must not be touched")


def test_flag_off_never_touches_provider():
    result = send_monitor_digest(summary([item()]), env={}, provider=ExplodingProvider())
    assert result["skipped"] is True
    assert result["sent"] is False
    assert result["reason"] == "notify_disabled"
    assert result["tag"] == "[JOB]"


def test_flag_on_sends_digest():
    provider = FakeProvider()
    result = send_monitor_digest(
        summary([item()]), env={NOTIFY_FLAG_ENV: "1"}, provider=provider
    )
    assert result["ok"] is True and result["sent"] is True
    assert result["provider"] == "telegram"
    assert provider.sent and "[JOB]" in provider.sent[0]


def test_provider_failure_is_safe():
    class Failing:
        name = "telegram"

        def send_alert(self, text):
            raise RuntimeError("boom token=supersecret")

    result = send_monitor_digest(
        summary([item()]), env={NOTIFY_FLAG_ENV: "1"}, provider=Failing()
    )
    assert result["ok"] is False
    assert result["reason"] == "send_error"
    assert "supersecret" not in str(result)
