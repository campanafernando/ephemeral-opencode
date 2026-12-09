from __future__ import annotations

from datetime import timedelta

import pytest

from gateway.config import GatewayConfig, gateway_enabled
from gateway.errors import NotSupported, SessionNotFound
from gateway.models import Approval, ApprovalGrant, SessionInfo
from gateway.redact import redact, sanitize_remote_url
from gateway.sessions import StubSessionAdapter, load_stub_sessions
from gateway.timeutil import is_expired, iso_after, parse_iso, to_iso, utcnow


def test_gateway_disabled_by_default() -> None:
    assert gateway_enabled({}) is False
    assert gateway_enabled({"GATEWAY_ENABLED": "0"}) is False
    assert gateway_enabled({"GATEWAY_ENABLED": "1"}) is True
    assert gateway_enabled({"GATEWAY_ENABLED": "true"}) is True


def test_config_from_env_is_bounded() -> None:
    config = GatewayConfig.from_env(
        {
            "GATEWAY_ENABLED": "1",
            "GATEWAY_WORKSPACE_ROOT": "/workspace",
            "GATEWAY_APPROVAL_TTL_SECONDS": "999999",
            "GATEWAY_MAX_READ_BYTES": "1",
            "GATEWAY_EXCLUDED_PROJECTS": "personal/secret,z2/other",
        }
    )
    assert config.enabled is True
    assert config.read_only is True
    assert config.approval_ttl_seconds == 3600
    assert config.max_read_bytes == 1024
    assert "personal/secret" in config.excluded_projects
    assert "z2/distributed-config" in config.excluded_projects


def test_redact_credentials_and_pii() -> None:
    text = (
        "Authorization: Bearer abcdefghijklmnop\n"
        "api_key=super-secret\n"
        "contact user@example.com phone +55 11 99999-0000\n"
        "-----BEGIN " + "PRIVATE KEY-----\nFAKE\n-----END " + "PRIVATE KEY-----"
    )
    cleaned = redact(text)
    assert "abcdefghijklmnop" not in cleaned
    assert "super-secret" not in cleaned
    assert "user@example.com" not in cleaned
    assert "+55 11 99999-0000" not in cleaned
    assert "BEGIN " + "PRIVATE KEY" not in cleaned


def test_sanitize_remote_url_strips_userinfo_and_query() -> None:
    assert (
        sanitize_remote_url("https://user:operator@example.com/example/repo.git?token=x#frag")
        == "https://github.com/example/repo.git"
    )
    assert sanitize_remote_url("operator@example.com:example/repo.git") == "ssh://github.com/example/repo.git"
    assert sanitize_remote_url("ssh://operator@example.com/example/repo.git") == "ssh://github.com/example/repo.git"
    assert sanitize_remote_url("") is None


def test_time_helpers_roundtrip() -> None:
    now = utcnow()
    value = to_iso(now)
    assert parse_iso(value).tzinfo is not None
    future = iso_after(60, now=now)
    assert not is_expired(future, now=now + timedelta(seconds=30))
    assert is_expired(future, now=now + timedelta(seconds=61))


def test_stub_sessions_list_filter_handoff_and_no_writes() -> None:
    adapter = StubSessionAdapter(
        [
            SessionInfo(id="s1", project_id="personal/alpha", title="Alpha work", status="idle", updated_at="2026-01-01T00:00:00Z"),
            SessionInfo(id="s2", project_id="z2/beta", title="Beta work", status="active", updated_at="2026-01-02T00:00:00Z"),
        ]
    )
    assert [item.id for item in adapter.list_sessions()] == ["s2", "s1"]
    assert [item.id for item in adapter.list_sessions("personal/alpha")] == ["s1"]
    handoff = adapter.handoff("s1")
    assert handoff.session_id == "s1"
    assert "Alpha work" in handoff.summary
    assert adapter.get_session("s1").read_only is True
    with pytest.raises(SessionNotFound):
        adapter.get_session("missing")
    with pytest.raises(NotSupported):
        adapter.create_session("x")
    with pytest.raises(NotSupported):
        adapter.prompt("s1", "hello")


def test_approval_repr_never_exposes_nonce_or_hash() -> None:
    approval = Approval(
        id="apr_1",
        scope="session:prompt",
        status="approved",
        requested_by="operator",
        requested_at="2026-01-01T00:00:00Z",
        expires_at="2026-01-01T00:05:00Z",
        nonce_hash="nonce-hash-value",
    )
    grant = ApprovalGrant(approval=approval, nonce="raw-nonce-value")
    assert "nonce-hash-value" not in repr(approval)
    assert "raw-nonce-value" not in repr(grant)


def test_load_stub_sessions(tmp_path) -> None:
    path = tmp_path / "sessions.json"
    path.write_text('{"sessions": [{"id": "s1", "title": "hello", "project_id": "p/a"}]}', encoding="utf-8")
    sessions = load_stub_sessions(path)
    assert len(sessions) == 1
    assert sessions[0].id == "s1"
    assert sessions[0].read_only is True
