from __future__ import annotations

from handlers import BotHandler
from memory import MemoryStore
from persona import build_persona_block, load_persona
from store import HistoryStore

from .helpers import FakeLLM, FakeOps, FakeTelegram, GROUP_ID, make_config, make_update


def make_handler(tmp_path, *, orchestrator=None):
    config = make_config(
        db_path=str(tmp_path / "bot.db"),
        memory_enabled=True,
        persona_enabled=True,
        accept_plain=True,
    )
    store = HistoryStore(config.db_path, max_messages=20, ttl_seconds=3600)
    memory = MemoryStore(config.db_path)
    telegram = FakeTelegram()
    llm = FakeLLM(text="Boa. Vamos nessa.")
    handler = BotHandler(
        config=config,
        telegram=telegram,
        llm=llm,
        store=store,
        ops=FakeOps(),
        bot_username="Assistant",
        knowledge="fatos de teste",
        memory=memory,
        orchestrator=orchestrator,
        persona_block=build_persona_block(load_persona()),
    )
    return handler, telegram, llm, memory


def test_remember_and_memory_list(tmp_path):
    handler, telegram, _, memory = make_handler(tmp_path)
    handler.handle_update(make_update("/remember prefiro respostas curtas"))
    assert memory.search(GROUP_ID, "respostas curtas")
    handler.handle_update(make_update("/memory", message_id=11))
    assert "preferencia" in telegram.sent[-1]["text"].lower()
    handler.handle_update(make_update("/forget preferencia_respostas_curtas", message_id=12))
    assert memory.forget(GROUP_ID, key="preferencia_respostas_curtas") == 0


def test_persona_and_memory_are_injected_before_llm(tmp_path):
    handler, telegram, llm, memory = make_handler(tmp_path)
    memory.remember(GROUP_ID, "preference", "tom", "informal e direto", tags=("estilo",))
    handler.handle_update(make_update("/ask como você responderia isso?"))
    assert len(llm.calls) == 1
    system = llm.calls[0][0]["content"]
    assert "<persona>" in system
    assert "<memory_context>" in system
    assert "informal e direto" in system
    assert telegram.sent[-1]["text"] == "Boa. Vamos nessa."


def test_free_text_explicit_memory_is_captured(tmp_path):
    handler, _, _, memory = make_handler(tmp_path)
    handler.handle_update(make_update("lembre que o projeto canário é personal/alpha"))
    assert memory.list(GROUP_ID)


def test_help_lists_memory_and_persona_commands(tmp_path):
    handler, telegram, _, _ = make_handler(tmp_path)
    handler.handle_update(make_update("/help"))
    text = telegram.sent[-1]["text"]
    assert "/memory" in text
    assert "/remember" in text
    assert "/persona" in text


class FakeOrchestrator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def handle(self, text: str, *, chat_id=None):
        self.calls.append((text, chat_id))
        return "Projetos (1):\n- personal/alpha"


def test_gateway_command_uses_orchestrator(tmp_path):
    orchestrator = FakeOrchestrator()
    handler, telegram, _, _ = make_handler(tmp_path, orchestrator=orchestrator)
    handler.handle_update(make_update("/projects"))
    assert orchestrator.calls and orchestrator.calls[0][0] == "/projects"
    assert "personal/alpha" in telegram.sent[-1]["text"]


def test_gateway_command_without_orchestrator_is_friendly(tmp_path):
    handler, telegram, _, _ = make_handler(tmp_path)
    handler.handle_update(make_update("/projects"))
    assert "não está configurado" in telegram.sent[-1]["text"].lower()


def test_persona_adjust_and_reset_are_stored_in_memory(tmp_path):
    handler, telegram, llm, memory = make_handler(tmp_path)
    handler.handle_update(make_update("/persona adjust seja mais direto e use menos emoji"))
    assert memory.search(GROUP_ID, "persona_style")
    handler.handle_update(make_update("/ask como você responderia?"))
    system = llm.calls[0][0]["content"]
    assert "Ajuste explícito do operador" in system
    assert "menos emoji" in system
    handler.handle_update(make_update("/persona reset", message_id=12))
    assert memory.search(GROUP_ID, "persona_style") == []
