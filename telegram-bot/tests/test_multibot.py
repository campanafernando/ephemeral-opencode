from __future__ import annotations

import logging

import httpx

from app import resolve_front
from config import LOCAL_FRONTS, Config
from gateway_client import GatewayClient
from handlers import BotHandler, parse_command
from persona import PERSONA_PATH, build_persona_block, load_persona, resolve_persona_path
import scope
from scope import KNOWLEDGE_PATH, load_knowledge, resolve_knowledge_path
from store import HistoryStore

from .helpers import GROUP_ID, TOKEN, USER_ID, FakeTelegram, make_config, make_update


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def base_env(**overrides):
    env = {
        "TELEGRAM_BOT_TOKEN": TOKEN,
        "TELEGRAM_GROUP_ID": GROUP_ID,
        "TELEGRAM_ALLOWED_USER_IDS": str(USER_ID),
        "OPENCODE_API_KEY": "test-api-key-not-real",
    }
    env.update(overrides)
    return env


def make_handler(tmp_path, **config_overrides):
    cfg = make_config(db_path=str(tmp_path / "history.db"), **config_overrides)
    store = HistoryStore(
        cfg.db_path,
        max_messages=cfg.max_history,
        ttl_seconds=cfg.history_ttl_hours * 3600,
        max_content_chars=max(cfg.max_input_chars, cfg.max_reply_chars),
        max_total_chars=cfg.max_context_chars,
        clock=Clock(),
    )
    telegram = FakeTelegram()
    handler = BotHandler(
        config=cfg,
        telegram=telegram,
        llm=object(),
        store=store,
        ops=object(),
        bot_username="ExampleBot",
        clock=Clock(),
    )
    return handler, telegram, cfg


def test_defaults_preserve_single_bot_behavior():
    cfg = Config.from_env(base_env())
    assert cfg.bot_name == "Assistant"
    assert cfg.persona_file == "persona.md"
    assert cfg.knowledge_file == "knowledge.md"
    assert cfg.domain == ""
    assert cfg.llm_session_id == "telegram-bot"
    assert cfg.validate() == []


def test_session_id_precedence_assistant_then_opencode_then_default():
    assert (
        Config.from_env(
            base_env(BOT_SESSION_ID="meta-bot", OPENCODE_SESSION_ID="legacy")
        ).llm_session_id
        == "meta-bot"
    )
    assert (
        Config.from_env(base_env(OPENCODE_SESSION_ID="legacy")).llm_session_id
        == "legacy"
    )
    blank = Config.from_env(base_env(BOT_SESSION_ID="  ", OPENCODE_SESSION_ID=""))
    assert blank.llm_session_id == "telegram-bot"


def test_legacy_instance_env_aliases_still_work():
    # Opt-in via the generic env; prefix value is deployment-local data,
    # never a literal in the public tree.
    cfg = Config.from_env(
        base_env(
            BOT_LEGACY_ENV_PREFIX="LEGACY_",
            LEGACY_BOT_NAME="Legacy Name",
            LEGACY_FRONT="finance",
            LEGACY_SESSION_ID="legacy-session",
        )
    )
    assert cfg.bot_name == "Legacy Name"
    assert cfg.front == "finance"
    assert cfg.llm_session_id == "legacy-session"
    # Generic BOT_* wins over the legacy alias when both are set.
    cfg2 = Config.from_env(
        base_env(BOT_NAME="Generic", BOT_LEGACY_ENV_PREFIX="LEGACY_", LEGACY_BOT_NAME="Legacy")
    )
    assert cfg2.bot_name == "Generic"
    # Without the opt-in, legacy-prefixed vars are ignored (no scanning).
    cfg3 = Config.from_env(base_env(LEGACY_BOT_NAME="Ignored", LEGACY_FRONT="meta"))
    assert cfg3.bot_name == "Assistant"
    assert cfg3.front == ""


def test_new_envs_override_and_domain_is_lowercased():
    cfg = Config.from_env(
        base_env(
            BOT_NAME="🎯 ExampleMedia",
            BOT_PERSONA_FILE="/data/bots/meta/persona.md",
            BOT_KNOWLEDGE_FILE="bots/meta/knowledge.md",
            BOT_DOMAIN="Meta",
        )
    )
    assert cfg.bot_name == "🎯 ExampleMedia"
    assert cfg.persona_file == "/data/bots/meta/persona.md"
    assert cfg.knowledge_file == "bots/meta/knowledge.md"
    assert cfg.domain == "meta"


def test_safe_summary_has_identity_without_secrets():
    cfg = Config.from_env(base_env(BOT_DOMAIN="infra"))
    summary = cfg.safe_summary()
    assert summary["bot_name"] == "Assistant"
    assert summary["domain"] == "infra"
    assert summary["session_id"] == "telegram-bot"
    assert TOKEN not in str(summary)
    assert "test-api-key-not-real" not in str(summary)


def test_resolve_persona_missing_falls_back_with_warning(tmp_path, caplog):
    missing = tmp_path / "missing-persona.md"
    with caplog.at_level(logging.WARNING, logger="telegram_bot.persona"):
        assert resolve_persona_path(str(missing)) == PERSONA_PATH
    assert "persona" in caplog.text.lower()
    assert resolve_persona_path("persona.md") == PERSONA_PATH
    assert resolve_persona_path(None) == PERSONA_PATH
    assert resolve_persona_path("") == PERSONA_PATH


def test_resolve_persona_existing_absolute_and_relative(tmp_path):
    custom = tmp_path / "custom.md"
    custom.write_text("persona customizada", encoding="utf-8")
    assert resolve_persona_path(str(custom)) == custom
    assert load_persona(custom) == "persona customizada"


def test_resolve_knowledge_missing_falls_back_with_warning(tmp_path, caplog):
    missing = tmp_path / "missing-knowledge.md"
    with caplog.at_level(logging.WARNING, logger="telegram_bot.scope"):
        assert resolve_knowledge_path(str(missing)) == KNOWLEDGE_PATH
    assert "knowledge" in caplog.text.lower()
    assert resolve_knowledge_path("knowledge.md") == KNOWLEDGE_PATH
    # Fallback still loads the packaged default knowledge.
    assert load_knowledge(resolve_knowledge_path(str(missing))) == load_knowledge()


def test_handler_uses_configured_persona_and_knowledge_files(tmp_path):
    persona_file = tmp_path / "persona-meta.md"
    persona_file.write_text("PERSONA-CUSTOM-XYZ", encoding="utf-8")
    knowledge_file = tmp_path / "knowledge-meta.md"
    knowledge_file.write_text("KNOWLEDGE-CUSTOM-XYZ", encoding="utf-8")
    handler, _, _ = make_handler(
        tmp_path,
        persona_file=str(persona_file),
        knowledge_file=str(knowledge_file),
    )
    assert handler._knowledge == "KNOWLEDGE-CUSTOM-XYZ"
    assert "PERSONA-CUSTOM-XYZ" in handler._persona_block


def test_handler_missing_custom_files_fall_back_to_defaults(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        handler, _, _ = make_handler(
            tmp_path,
            persona_file=str(tmp_path / "absent-persona.md"),
            knowledge_file=str(tmp_path / "absent-knowledge.md"),
        )
    assert handler._knowledge == load_knowledge()
    assert handler._persona_block == build_persona_block(load_persona())
    assert "falling back" in caplog.text


def test_id_allowlisted_answers_with_identity(tmp_path):
    handler, telegram, _ = make_handler(
        tmp_path,
        bot_name="🎯 ExampleMedia",
        domain="meta",
        llm_session_id="meta-ads-prod",
    )
    handler.handle_update(make_update("/id"))
    assert len(telegram.sent) == 1
    text = telegram.sent[0]["text"]
    assert GROUP_ID in text
    assert "supergroup" in text
    assert "ExampleMedia" in text
    assert "meta-ads-prod" in text
    assert "domínio: meta" in text
    assert TOKEN not in text


def test_id_default_identity(tmp_path):
    handler, telegram, _ = make_handler(tmp_path)
    handler.handle_update(make_update("/id"))
    text = telegram.sent[0]["text"]
    assert "ExampleBot" in text
    assert "telegram-bot" in text
    assert GROUP_ID in text


def test_id_non_allowlisted_user_is_ignored(tmp_path):
    handler, telegram, _ = make_handler(tmp_path)
    handler.handle_update(make_update("/id", user_id=999999))
    assert telegram.sent == []


def test_id_wrong_group_dm_and_channel_are_ignored(tmp_path):
    handler, telegram, _ = make_handler(tmp_path)
    handler.handle_update(make_update("/id", chat_id="-1009999999999"))
    handler.handle_update(make_update("/id", chat_id="12345", chat_type="private"))
    handler.handle_update(make_update("/id", chat_type="channel"))
    assert telegram.sent == []


def test_help_uses_bot_name_and_lists_id(tmp_path):
    handler, telegram, _ = make_handler(tmp_path, bot_name="💰 ExampleFinance")
    handler.handle_update(make_update("/help"))
    text = telegram.sent[0]["text"]
    assert text.startswith("💰 ExampleFinance")
    assert "/id" in text


def test_parse_id_command_addressing():
    assert parse_command("/id", "ExampleBot").name == "id"
    assert parse_command("/id@ExampleBot", "ExampleBot").explicit_to_bot is True
    assert parse_command("/id@OutroBot", "ExampleBot") is None


def test_scope_module_exposes_resolver():
    assert scope.resolve_knowledge_path is resolve_knowledge_path


# -- BOT_FRONT resolution (gateway fronts, best-effort) ----------------


class FakeFrontsGateway:
    def __init__(self, fronts=None, exc=None):
        self._fronts = list(fronts or [])
        self._exc = exc
        self.calls = 0

    def fronts(self):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return [dict(item) for item in self._fronts]


def _timeout_numbers(value):
    numbers = []
    if isinstance(value, bool):
        return numbers
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, dict):
        for item in value.values():
            numbers.extend(_timeout_numbers(item))
        return numbers
    if isinstance(value, (list, tuple)):
        for item in value:
            numbers.extend(_timeout_numbers(item))
        return numbers
    for attr in ("connect", "read", "write", "pool"):
        numbers.extend(_timeout_numbers(getattr(value, attr, None)))
    return numbers


def test_resolve_front_without_front_makes_no_gateway_call():
    cfg = Config.from_env(base_env())
    fake = FakeFrontsGateway(exc=AssertionError("no gateway call expected"))
    assert resolve_front(cfg, gateway=fake) is cfg
    assert fake.calls == 0
    assert cfg.front == ""
    assert cfg.bot_name == "Assistant"
    assert cfg.llm_session_id == "telegram-bot"


def test_front_env_prefills_all_local_fronts():
    for slug, entry in LOCAL_FRONTS.items():
        cfg = Config.from_env(base_env(BOT_FRONT=slug))
        assert cfg.front == slug
        assert cfg.front_emoji == entry["emoji"]
        assert cfg.bot_name == f"{entry['emoji']} {entry['bot_name']}"
        assert cfg.llm_session_id == entry["session_id"]
        assert cfg.domain == slug
        assert cfg.safe_summary()["front"] == slug


def test_gateway_front_wins_over_local():
    cfg = Config.from_env(base_env(BOT_FRONT="meta"))
    fake = FakeFrontsGateway(
        fronts=[
            {"slug": "infra", "name": "ExampleBot", "emoji": "📡", "session_id": "gw-infra"},
            {"slug": "meta", "name": "Meta GW", "emoji": "🎯", "session": "gw-meta"},
        ]
    )
    resolved = resolve_front(cfg, gateway=fake)
    assert fake.calls == 1
    assert resolved.bot_name == "🎯 Meta GW"
    assert resolved.llm_session_id == "gw-meta"
    assert resolved.domain == "meta"
    assert resolved.front_emoji == "🎯"


def test_explicit_env_wins_over_gateway():
    cfg = Config.from_env(
        base_env(
            BOT_FRONT="meta",
            BOT_NAME="Custom Name",
            BOT_SESSION_ID="custom-session",
            BOT_DOMAIN="CustomDomain",
        )
    )
    fake = FakeFrontsGateway(
        fronts=[{"slug": "meta", "name": "Meta GW", "emoji": "🎯", "session_id": "gw-meta"}]
    )
    resolved = resolve_front(cfg, gateway=fake)
    assert resolved.bot_name == "Custom Name"
    assert resolved.llm_session_id == "custom-session"
    assert resolved.domain == "customdomain"

    legacy = Config.from_env(
        base_env(BOT_FRONT="meta", OPENCODE_SESSION_ID="legacy-session")
    )
    assert resolve_front(legacy, gateway=fake).llm_session_id == "legacy-session"


def test_gateway_error_falls_back_to_local_without_leaking_secret(caplog):
    cfg = Config.from_env(base_env(BOT_FRONT="meta"))
    fake = FakeFrontsGateway(exc=RuntimeError("boom secret-token-do-not-log"))
    with caplog.at_level(logging.WARNING, logger="telegram_bot"):
        resolved = resolve_front(cfg, gateway=fake)
    assert resolved.bot_name == "🎯 Meta Assistant"
    assert resolved.llm_session_id == "assistant-meta"
    assert resolved.domain == "meta"
    assert "front" in caplog.text.lower()
    assert "secret-token-do-not-log" not in caplog.text


def test_front_missing_from_gateway_list_falls_back_to_local(caplog):
    cfg = Config.from_env(base_env(BOT_FRONT="loja"))
    fake = FakeFrontsGateway(
        fronts=[{"slug": "infra", "name": "ExampleBot", "emoji": "📡", "session_id": "gw-infra"}]
    )
    with caplog.at_level(logging.WARNING, logger="telegram_bot"):
        resolved = resolve_front(cfg, gateway=fake)
    assert resolved.bot_name == "🛍️ Store Assistant"
    assert resolved.llm_session_id == "assistant-store"
    assert resolved.domain == "loja"
    assert "not found" in caplog.text


def test_gateway_client_fronts_bearer_path_cache_and_timeout():
    gw_token = "test-gateway-token-not-real"
    calls = []
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "GET"
        assert request.url.path == "/api/gateway/fronts"
        assert request.headers["authorization"] == f"Bearer {gw_token}"
        captured["timeout"] = request.extensions.get("timeout")
        return httpx.Response(
            200,
            json={
                "schema_version": "gateway/v1",
                "fronts": [
                    {"slug": "meta", "name": "ExampleMedia", "emoji": "🎯", "session_id": "example-meta"}
                ],
            },
        )

    http = httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)
    try:
        client = GatewayClient("http://gateway.example.test", gw_token, client=http, timeout=5.0)
        first = client.fronts()
        first[0]["slug"] = "mutated"
        second = client.fronts()
        assert second == [
            {"slug": "meta", "name": "ExampleMedia", "emoji": "🎯", "session_id": "example-meta"}
        ]
        assert len(calls) == 1
        numbers = _timeout_numbers(captured.get("timeout"))
        assert numbers and max(numbers) <= 2.0
        assert gw_token not in repr(client)
    finally:
        http.close()


def test_id_shows_front(tmp_path):
    handler, telegram, _ = make_handler(
        tmp_path,
        front="meta",
        front_emoji="🎯",
        bot_name="🎯 ExampleMedia",
        domain="meta",
        llm_session_id="example-meta",
    )
    handler.handle_update(make_update("/id"))
    text = telegram.sent[0]["text"]
    assert "frente: meta" in text
    assert "🎯" in text
