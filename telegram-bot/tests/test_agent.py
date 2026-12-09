from __future__ import annotations

from typing import Any

import pytest

from agent import PersonalAgent
from handlers import BotHandler
from llm import LLMResult
from opportunities import OpportunityStore
from personal_client import JobCard, PreparedApplication, SubmitResult
from store import HistoryStore

from .helpers import FakeOps, FakeTelegram, GROUP_ID, make_config, make_update


def call(name: str, arguments: str = "{}", call_id: str = "call-1") -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


class ScriptedLLM:
    def __init__(self, results):
        self.results = list(results)
        self.calls: list[list[dict[str, Any]]] = []
        self.tool_kwargs: list[dict[str, Any]] = []

    def chat(self, messages, **kwargs):
        self.calls.append([dict(item) for item in messages])
        self.tool_kwargs.append(dict(kwargs))
        if not self.results:
            return LLMResult(text="acabou")
        return self.results.pop(0)


class FakePersonal:
    def __init__(self) -> None:
        self.search_calls: list[dict[str, Any]] = []
        self.prepare_calls: list[dict[str, Any]] = []
        self.submit_calls: list[str] = []
        self.browser_calls: list[dict[str, Any]] = []

    def browser_action(self, action, *, selector="", value="", allow_submit=False):
        self.browser_calls.append(
            {
                "action": action,
                "selector": selector,
                "value": value,
                "allow_submit": allow_submit,
            }
        )
        return {
            "ok": True,
            "url": "https://brq.inhire.app/vagas/1",
            "title": "BRQ",
            "text": "Apply form",
            "fields": [
                {
                    "name": "districtBr",
                    "label": "City",
                    "type": "text",
                    "filled": False,
                    "selector": "#districtBr",
                }
            ],
        }

    def search(self, query="", **kwargs):
        self.search_calls.append({"query": query, **kwargs})
        return [
            JobCard(
                url="https://www.linkedin.com/jobs/view/1/",
                title="AI Engineer",
                company="Acme",
                location="Remote",
                salary="USD 5k",
                channel="linkedin_easy_apply",
            )
        ]

    def current_page(self):
        return {"url": "https://www.linkedin.com/jobs/view/1/", "title": "AI Engineer"}

    def prepare(self, job_url, *, profile=None, answers=None):
        self.prepare_calls.append(
            {"job_url": job_url, "profile": profile, "answers": answers}
        )
        return PreparedApplication(
            status="preview_ready",
            channel="linkedin_easy_apply",
            job_url=job_url,
            title="AI Engineer",
            company="Acme",
            selected_resume="cv-en.pdf",
            filled_fields=("name", "email", "salary"),
            confirmation_required=True,
            confirmation_token="tok-agent",
        )

    def submit(self, token):
        self.submit_calls.append(token)
        return SubmitResult(status="submitted", submitted=True, job_url="https://x.test/1")


def test_agent_searches_then_answers_naturally():
    llm = ScriptedLLM(
        [
            LLMResult(text="", tool_calls=(call("search_jobs", '{"query":"AI"}'),)),
            LLMResult(text="Achei uma boa: AI Engineer na Acme."),
        ]
    )
    personal = FakePersonal()
    agent = PersonalAgent(llm=llm, personal=personal)

    reply = agent.run(
        "acha uma vaga de AI",
        system_prompt="prompt",
        history=[],
        chat_id=GROUP_ID,
    )

    assert reply.text == "Achei uma boa: AI Engineer na Acme."
    assert personal.search_calls[0]["query"] == "AI"
    assert reply.tool_names == ("search_jobs",)
    tool_message = llm.calls[1][-1]
    assert tool_message["role"] == "tool"
    assert "AI Engineer" in tool_message["content"]


def test_agent_can_read_and_fill_a_custom_ats_field():
    llm = ScriptedLLM(
        [
            LLMResult(text="", tool_calls=(call("browser_read", "{}"),)),
            LLMResult(
                text="",
                tool_calls=(
                    call(
                        "browser_do",
                        '{"action":"fill","selector":"#districtBr","value":"Cidade Exemplo"}',
                        "call-2",
                    ),
                ),
            ),
            LLMResult(text="Preenchi a cidade; falta revisar."),
        ]
    )
    personal = FakePersonal()
    agent = PersonalAgent(llm=llm, personal=personal)

    reply = agent.run(
        "preenche a cidade",
        system_prompt="prompt",
        history=[],
        chat_id=GROUP_ID,
    )

    assert reply.text == "Preenchi a cidade; falta revisar."
    assert personal.browser_calls[0]["action"] == "read"
    assert personal.browser_calls[1] == {
        "action": "fill",
        "selector": "#districtBr",
        "value": "Cidade Exemplo",
        "allow_submit": False,
    }
    assert reply.tool_names == ("browser_read", "browser_do")


def test_agent_prepare_holds_token_and_submit_requires_approval():
    llm = ScriptedLLM(
        [
            LLMResult(
                text="",
                tool_calls=(
                    call(
                        "prepare_application",
                        '{"job_url":"https://www.linkedin.com/jobs/view/1/"}',
                    ),
                ),
            ),
            LLMResult(
                text="",
                tool_calls=(call("submit_application", "{}", "call-2"),),
            ),
            LLMResult(text="Preparado; falta sua aprovação."),
        ]
    )
    personal = FakePersonal()
    agent = PersonalAgent(llm=llm, personal=personal)

    agent.run(
        "preenche essa vaga",
        system_prompt="prompt",
        history=[],
        chat_id=GROUP_ID,
        allow_submit=False,
    )

    assert personal.prepare_calls
    assert personal.submit_calls == []
    tool_message = llm.calls[2][-1]
    assert "approval_required" in tool_message["content"]

    assert agent.has_prepared(GROUP_ID)
    personal2 = FakePersonal()
    llm2 = ScriptedLLM(
        [
            LLMResult(
                text="",
                tool_calls=(call("submit_application", "{}"),),
            ),
            LLMResult(text="Enviei."),
        ]
    )
    agent2 = PersonalAgent(llm=llm2, personal=personal2)
    agent2._prepared[GROUP_ID] = PreparedApplication(
        status="preview_ready",
        confirmation_token="tok-2",
        job_url="https://x.test/1",
    )
    agent2._prepared_is_ats[GROUP_ID] = False
    reply = agent2.run(
        "envia",
        system_prompt="prompt",
        history=[],
        chat_id=GROUP_ID,
        allow_submit=True,
    )
    assert reply.submitted is True
    assert personal2.submit_calls == ["tok-2"]


def test_handler_routes_freeform_to_agent_and_sends_its_text(tmp_path):
    cfg = make_config(
        db_path=str(tmp_path / "bot.db"),
        personal_ops_enabled=True,
        personal_ops_linkedin_enabled=True,
        personal_ops_agent_enabled=True,
        accept_plain=True,
    )
    telegram = FakeTelegram()
    llm = ScriptedLLM(
        [
            LLMResult(text="", tool_calls=(call("search_jobs", '{"query":"BRQ"}'),)),
            LLMResult(text="A BRQ é full stack Python/React; faz sentido pro seu perfil."),
        ]
    )
    personal = FakePersonal()
    handler = BotHandler(
        config=cfg,
        telegram=telegram,
        llm=llm,
        store=HistoryStore(cfg.db_path, max_messages=20, ttl_seconds=3600),
        ops=FakeOps(),
        bot_username="Assistant",
        knowledge="fatos de teste",
        opportunities=OpportunityStore(cfg.db_path),
        personal_client=personal,
    )

    handler.handle_update(make_update("o que você acha da BRQ?"))

    assert personal.search_calls
    assert telegram.sent[-1]["text"].startswith("A BRQ é full stack")
    assert telegram.sent[-1]["text"] != "Resposta curta de teste."


def test_search_prepare_wait_approve_submit():
    """Search, prepare and wait for approval, then submit consumes the token.

    The first run is not an approval turn (``allow_submit=False``), so the
    model's submit attempt answers ``approval_required`` and nothing is
    sent. The second run simulates the operator's approval turn
    (``allow_submit=True``) and the held token is consumed exactly once.
    """
    llm = ScriptedLLM(
        [
            LLMResult(text="", tool_calls=(call("search_jobs", '{"query":"AI"}', "call-1"),)),
            LLMResult(
                text="",
                tool_calls=(
                    call(
                        "prepare_application",
                        '{"job_url":"https://www.linkedin.com/jobs/view/1/"}',
                        "call-2",
                    ),
                ),
            ),
            LLMResult(text="", tool_calls=(call("submit_application", "{}", "call-3"),)),
            LLMResult(text="Preparado; falta sua aprovação."),
            LLMResult(text="", tool_calls=(call("submit_application", "{}", "call-4"),)),
            LLMResult(text="Enviei."),
        ]
    )
    personal = FakePersonal()
    agent = PersonalAgent(llm=llm, personal=personal)

    first = agent.run(
        "acha uma vaga de AI e prepara",
        system_prompt="prompt",
        history=[],
        chat_id=GROUP_ID,
        allow_submit=False,
    )

    assert personal.search_calls[0]["query"] == "AI"
    assert personal.prepare_calls
    assert personal.submit_calls == []
    assert first.submitted is False
    assert agent.has_prepared(GROUP_ID)
    assert any(
        "approval_required" in str(message.get("content") or "")
        for llm_call in llm.calls
        for message in llm_call
    )

    reply = agent.run(
        "envia",
        system_prompt="prompt",
        history=[],
        chat_id=GROUP_ID,
        allow_submit=True,
    )

    assert reply.submitted is True
    assert reply.text == "Enviei."
    assert personal.submit_calls == ["tok-agent"]
    assert not agent.has_prepared(GROUP_ID)


@pytest.mark.xfail(
    strict=False,
    reason=(
        "S3 target (cutover P0-2): _browser_action forwards an effective "
        "browser_do click without checking for a prepared/server-bound "
        "confirmation token; today only the allow_submit flag is passed "
        "downstream and the manual path needs no token"
    ),
)
def test_browser_do_submit_without_token_refused():
    """A submit click with no prepared token must be refused (S3 target).

    The run simulates an approval turn (``allow_submit=True``) but the
    agent holds no prepared application for this chat, so today the click
    is forwarded to the personal client instead of being refused here.
    """
    llm = ScriptedLLM(
        [
            LLMResult(
                text="",
                tool_calls=(
                    call(
                        "browser_do",
                        '{"action":"click","selector":"#apply-submit",'
                        '"confirm_submit":true}',
                        "call-1",
                    ),
                ),
            ),
            LLMResult(text="Cliquei."),
        ]
    )
    personal = FakePersonal()
    agent = PersonalAgent(llm=llm, personal=personal)

    agent.run(
        "envia",
        system_prompt="prompt",
        history=[],
        chat_id=GROUP_ID,
        allow_submit=True,
    )

    assert personal.browser_calls == []
