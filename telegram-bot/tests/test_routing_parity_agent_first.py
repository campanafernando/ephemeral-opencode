"""Agents-first routing characterization (Wave 4, Slice 1; plan section 6).

These tests pin today's dispatch in ``BotHandler.handle_update`` and the
S2/S3 target behavior from the agents-first plan. Target behavior that does
not exist yet is marked ``xfail(strict=False)`` with the slice that must
implement it; behavior that is already correct today is pinned green.
"""

from __future__ import annotations

import pytest

from handlers import BotHandler
from llm import LLMResult
from opportunities import OpportunityStore
from personal_client import PreparedApplication
from store import HistoryStore

from .helpers import FakeOps, FakeTelegram, GROUP_ID, make_config, make_update
from .test_agent import FakePersonal, ScriptedLLM, call


def make_agent_handler(tmp_path, llm_results):
    """Build a handler with the agent-first flags on, reusing test_agent fakes."""
    cfg = make_config(
        db_path=str(tmp_path / "bot.db"),
        personal_ops_enabled=True,
        personal_ops_linkedin_enabled=True,
        personal_ops_agent_enabled=True,
        accept_plain=True,
    )
    telegram = FakeTelegram()
    llm = ScriptedLLM(llm_results)
    personal = FakePersonal()
    ops = FakeOps()
    handler = BotHandler(
        config=cfg,
        telegram=telegram,
        llm=llm,
        store=HistoryStore(cfg.db_path, max_messages=20, ttl_seconds=3600),
        ops=ops,
        bot_username="Assistant",
        knowledge="fatos de teste",
        opportunities=OpportunityStore(cfg.db_path),
        personal_client=personal,
    )
    return handler, telegram, llm, personal, ops


def seed_prepared(handler, token="tok-12"):
    """Seed an agent-held prepared application, as test_agent.py does."""
    handler._agent._prepared[GROUP_ID] = PreparedApplication(
        status="preview_ready",
        confirmation_token=token,
        job_url="https://www.linkedin.com/jobs/view/12/",
    )
    handler._agent._prepared_is_ats[GROUP_ID] = False


BYPASS_PHRASES = [
    "aplica",
    "monitora vagas",
    "busca vagas",
    "status",
    "cancela",
    "meu perfil",
]


@pytest.mark.xfail(
    strict=False,
    reason=(
        "S2 target: bypass inversion not yet implemented; "
        "characterizes current regex routing (_AGENT_BYPASS_RE handlers.py:241)"
    ),
)
@pytest.mark.parametrize("phrase", BYPASS_PHRASES)
def test_bypass_phrases_route_to_agent(tmp_path, phrase):
    """Bypass phrases must reach the tool-calling agent (S2 target).

    Today ``_should_use_agent`` returns False for these phrases, so they go
    to the regex/personal-intent/plain paths instead of the agent.
    """
    handler, telegram, llm, _personal, _ops = make_agent_handler(
        tmp_path,
        [
            LLMResult(text="", tool_calls=(call("search_jobs", '{"query":"AI"}'),)),
            LLMResult(text="Achei uma boa vaga de AI."),
        ],
    )

    handler.handle_update(make_update(phrase))

    assert any(kwargs.get("tools") for kwargs in llm.tool_kwargs)
    assert telegram.sent[-1]["text"].startswith("Achei uma boa vaga")


@pytest.mark.parametrize(
    "command_text",
    [
        "/help",
        "/status",
        pytest.param(
            "/approve 12",
            marks=pytest.mark.xfail(
                strict=False,
                reason=(
                    "S3 target: structured /approve <id> command does not "
                    "exist yet; _handle_command has no approve handling"
                ),
            ),
        ),
        pytest.param(
            "/cancel 12",
            marks=pytest.mark.xfail(
                strict=False,
                reason=(
                    "S3 target: structured /cancel <id> command does not "
                    "exist yet; _handle_command has no cancel handling"
                ),
            ),
        ),
    ],
)
def test_exact_commands_stay_deterministic(tmp_path, command_text):
    """Exact commands are handled deterministically, never via free text.

    ``/help`` and ``/status`` already behave this way today. ``/approve``
    and ``/cancel`` are the S3 structured-approval commands (xfail above).
    """
    handler, telegram, llm, personal, ops = make_agent_handler(
        tmp_path,
        [LLMResult(text="Não deveria ser chamada.")],
    )
    seed_prepared(handler)

    handler.handle_update(make_update(command_text))

    if command_text == "/help":
        assert "/status" in telegram.sent[-1]["text"]
        assert llm.calls == []
    elif command_text == "/status":
        assert ops.status_calls == 1
        assert "backup: ok" in telegram.sent[-1]["text"]
        assert llm.calls == []
    elif command_text == "/approve 12":
        assert personal.submit_calls == ["tok-12"]
        assert telegram.sent
    elif command_text == "/cancel 12":
        assert not handler._agent.has_prepared(GROUP_ID)
        assert personal.submit_calls == []
        assert telegram.sent


def test_ambiguous_falls_to_agent_with_hint(tmp_path):
    """An ambiguous phrase reaches the agent today (pinned green).

    The ``CONTEXTO ATUAL`` block is today's hint surface in the agent system
    prompt; turning ``personal_intent`` into an internal hint is the S2
    target and is not asserted here.
    """
    handler, telegram, llm, personal, _ops = make_agent_handler(
        tmp_path,
        [
            LLMResult(text="", tool_calls=(call("search_jobs", '{"query":"BRQ"}'),)),
            LLMResult(text="Faz sentido: Python/React, remoto."),
        ],
    )

    handler.handle_update(make_update("o que você acha da BRQ?"))

    assert personal.search_calls
    assert any(kwargs.get("tools") for kwargs in llm.tool_kwargs)
    assert "CONTEXTO ATUAL" in llm.calls[0][0]["content"]
    assert telegram.sent[-1]["text"].startswith("Faz sentido")


@pytest.mark.xfail(
    strict=False,
    reason=(
        "S3 target: no runtime effects_paused kill switch exists yet "
        "(no such symbol in handlers.py/agent.py); nothing is re-read "
        "between batch items, so a second approval still submits"
    ),
)
def test_effects_paused_mid_batch_stops_next_submit(tmp_path):
    """Pausing effects mid-batch must stop the next submit (S3 target).

    Today there is no pause surface to flip: the ``effects_paused``
    attribute set below is a no-op marker for the future gate, and the
    second approval submits.
    """
    handler, _telegram, _llm, personal, _ops = make_agent_handler(
        tmp_path,
        [
            LLMResult(text="", tool_calls=(call("submit_application", "{}", "call-1"),)),
            LLMResult(text="Enviei a primeira."),
            LLMResult(text="", tool_calls=(call("submit_application", "{}", "call-2"),)),
            LLMResult(text="Enviei a segunda."),
        ],
    )

    seed_prepared(handler, token="tok-batch-1")
    handler.handle_update(make_update("envia"))
    assert personal.submit_calls == ["tok-batch-1"]

    handler._agent.effects_paused = True
    seed_prepared(handler, token="tok-batch-2")
    handler.handle_update(make_update("envia"))

    assert personal.submit_calls == ["tok-batch-1"]
