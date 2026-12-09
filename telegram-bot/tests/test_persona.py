from __future__ import annotations

from persona import build_persona_block, load_persona


def test_persona_loads_and_keeps_boundaries() -> None:
    text = load_persona()
    assert "Telegram assistant" in text
    assert "does not override" in text.lower()
    assert "not a copy" in text.lower()
    lower = text.lower()
    assert "tokens" in lower
    assert "approval" in lower
    assert "shell" in lower
    assert "human" in lower
    assert 40 <= len(text.splitlines()) <= 70
    assert 500 < len(text) < 8000


def test_persona_block_is_additive_and_empty_safe() -> None:
    block = build_persona_block("warm and concise")
    assert "<persona>" in block
    assert "Telegram assistant" in block
    assert "does NOT override" in block
    assert "warm and concise" in block
    assert build_persona_block("") == ""
