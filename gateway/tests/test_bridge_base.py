from __future__ import annotations

import pytest

from gateway.bridges.base import (
    ALL_CAPABILITIES,
    EXECUTE_CAPABILITIES,
    EXECUTE_SCOPES,
    KNOWN_SCOPES,
    READ_ONLY_CAPABILITIES,
    READ_SCOPES,
    BaseBridge,
    Bridge,
    NullBridge,
    RenderedMessage,
    clip_text,
    is_execute_scope,
    is_known_scope,
    is_read_scope,
    normalize_scope,
)


def test_canonical_scope_sets_are_explicit_and_disjoint() -> None:
    expected_read = {
        "repo:read",
        "repo:diff",
        "docs:read",
        "session:list",
        "session:read",
        "session:handoff",
        "job:read",
        "event:read",
        "bridge:read",
    }
    expected_execute = {
        "session:prompt",
        "session:create",
        "job:enqueue",
        "browser:job",
        "repo:write",
        "deploy",
        "shell",
    }
    assert expected_read <= READ_SCOPES
    assert expected_execute <= EXECUTE_SCOPES
    assert READ_SCOPES.isdisjoint(EXECUTE_SCOPES)
    assert KNOWN_SCOPES == READ_SCOPES | EXECUTE_SCOPES
    assert READ_ONLY_CAPABILITIES == READ_SCOPES
    assert EXECUTE_CAPABILITIES == EXECUTE_SCOPES
    assert ALL_CAPABILITIES == KNOWN_SCOPES
    for scope in KNOWN_SCOPES:
        assert scope == scope.lower()
        assert " " not in scope


def test_normalize_scope_is_strict() -> None:
    assert normalize_scope(" repo:read ") == "repo:read"
    assert normalize_scope("SESSION:PROMPT") == "session:prompt"
    assert normalize_scope("git:status") is None
    assert normalize_scope("repo") is None
    assert normalize_scope("") is None
    assert normalize_scope(None) is None


def test_scope_helpers_mark_read_and_execute() -> None:
    assert is_read_scope("repo:diff")
    assert not is_read_scope("deploy")
    assert is_execute_scope("job:enqueue")
    assert not is_execute_scope("event:read")
    assert is_known_scope("shell")
    assert not is_known_scope("root")
    assert not is_known_scope(None)


def test_base_bridge_info_supports_and_capability_filter() -> None:
    bridge = BaseBridge(
        "reader",
        kind="test",
        enabled=True,
        capabilities={"repo:read", "DOCS:READ", "not:a:scope", ""},
        description="test bridge",
    )
    assert bridge.name == "reader"
    assert bridge.kind == "test"
    assert bridge.enabled is True
    assert bridge.capabilities == frozenset({"repo:read", "docs:read"})
    assert bridge.supports(" repo:read ") is True
    assert bridge.supports("REPO:READ") is True
    assert bridge.supports("docs:read") is True
    assert bridge.supports("deploy") is False
    assert bridge.supports("not:a:scope") is False
    assert bridge.supports(None) is False
    info = bridge.info()
    assert info.name == "reader"
    assert info.kind == "test"
    assert info.enabled is True
    assert info.capabilities == frozenset({"repo:read", "docs:read"})
    assert info.description == "test bridge"


def test_base_bridge_rejects_empty_name() -> None:
    with pytest.raises(ValueError):
        BaseBridge("   ")


def test_null_bridge_is_disabled_and_grants_nothing() -> None:
    bridge = NullBridge()
    assert bridge.name == "null"
    assert bridge.kind == "null"
    assert bridge.enabled is False
    assert bridge.capabilities == frozenset()
    assert bridge.supports("repo:read") is False
    assert bridge.supports("shell") is False
    info = bridge.info()
    assert info.enabled is False
    assert info.capabilities == frozenset()


def test_bridge_protocol_runtime_check() -> None:
    bridge = BaseBridge("x", capabilities={"repo:read"})
    assert isinstance(bridge, Bridge)
    assert isinstance(NullBridge(), Bridge)
    assert not isinstance(object(), Bridge)
    assert bridge.send(None) is False
    assert NullBridge().send(None) is False

    class Incomplete:
        name = "incomplete"

    assert not isinstance(Incomplete(), Bridge)


def test_rendered_message_clips_and_tracks_truncation() -> None:
    message = RenderedMessage.clipped("x" * 5_000, metadata={"kind": "test"})
    assert len(message.text) <= 3_500
    assert message.truncated is True
    assert message.metadata == {"kind": "test"}

    short = RenderedMessage.clipped("hello", limit=100)
    assert short.text == "hello"
    assert short.truncated is False


def test_clip_text_preserves_limit_and_newlines() -> None:
    assert clip_text("abc", 10) == "abc"
    assert clip_text("abcdef", 5, suffix="..") == "abc.."
    assert clip_text("abcdef", 2, suffix="...") == "ab"
    assert clip_text("abcdef", 0) == ""
    assert clip_text("linha1\nlinha2", 100) == "linha1\nlinha2"
