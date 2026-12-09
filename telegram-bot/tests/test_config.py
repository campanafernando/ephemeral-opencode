from __future__ import annotations

from config import Config

from .helpers import GROUP_ID, TOKEN, USER_ID, make_config


def base_env(**overrides):
    env = {
        "TELEGRAM_BOT_TOKEN": TOKEN,
        "TELEGRAM_GROUP_ID": GROUP_ID,
        "TELEGRAM_ALLOWED_USER_IDS": f"{USER_ID}, 222222222",
        "OPENCODE_API_KEY": "test-api-key-not-real",
    }
    env.update(overrides)
    return env


def test_from_env_parses_required_and_defaults():
    cfg = Config.from_env(base_env())
    assert cfg.telegram_token == TOKEN
    assert cfg.group_id == GROUP_ID
    assert cfg.allowed_user_ids == frozenset({USER_ID, 222222222})
    assert cfg.api_base == "https://opencode.ai/inference/go/openai/v1"
    assert cfg.model == "deepseek-v4.1-flash"
    assert cfg.poll_timeout == 25
    assert cfg.max_history == 20
    assert cfg.rate_limit == 6
    assert cfg.dry_run is False
    assert cfg.db_path == "/data/telegram-bot.sqlite3"
    assert cfg.backup_url == "http://opencode-backup:8080"
    assert cfg.status_urls == (
        "opencode-backup=http://opencode-backup:8080/health,"
        "backup-drive=http://backup-drive:8080/health,"
        "panel=http://opencode-panel:8080/health"
    )
    assert cfg.gateway_url == "http://backup-drive:8080"
    assert cfg.session_bridge_url == "http://opencode:8788"
    assert cfg.validate() == []


def test_assistant_feature_flags_default_off_and_parse():
    cfg = Config.from_env(base_env())
    assert cfg.persona_enabled is True
    assert cfg.memory_enabled is False
    assert cfg.gateway_enabled is False
    assert cfg.gateway_token == ""

    enabled = Config.from_env(
        base_env(
            BOT_PERSONA_ENABLED="0",
            BOT_MEMORY_ENABLED="1",
            BOT_GATEWAY_ENABLED="1",
            BOT_GATEWAY_TOKEN="not-a-real-token",
            BOT_GATEWAY_URL="http://backup-drive:8080",
        )
    )
    assert enabled.persona_enabled is False
    assert enabled.memory_enabled is True
    assert enabled.gateway_enabled is True
    assert enabled.gateway_token == "not-a-real-token"
    assert "not-a-real-token" not in repr(enabled)
    assert "not-a-real-token" not in str(enabled.safe_summary())


def test_from_env_custom_values_and_clamps():
    cfg = Config.from_env(
        base_env(
            TELEGRAM_POLL_TIMEOUT="999",
            TELEGRAM_MAX_HISTORY="1",
            TELEGRAM_RATE_LIMIT="0",
            OPENCODE_API_BASE="https://api.example.test/v1/",
            OPENCODE_MODEL="m",
            TELEGRAM_MAX_INPUT_CHARS="999999",
            BOT_DRY_RUN="1",
        )
    )
    assert cfg.poll_timeout == 50
    assert cfg.max_history == 2
    assert cfg.rate_limit == 1
    assert cfg.api_base == "https://api.example.test/v1"
    assert cfg.model == "m"
    assert cfg.max_input_chars == 4000
    assert cfg.dry_run is True


def test_validate_reports_names_not_values():
    cfg = Config.from_env({})
    problems = cfg.validate()
    assert "TELEGRAM_BOT_TOKEN" in problems
    assert "TELEGRAM_GROUP_ID" in problems
    assert "TELEGRAM_ALLOWED_USER_IDS" in problems
    assert "OPENCODE_API_KEY" in problems
    assert TOKEN not in " ".join(problems)


def test_group_id_must_be_supergroup_style():
    assert Config.from_env(base_env(TELEGRAM_GROUP_ID="-123")).validate()
    assert Config.from_env(base_env(TELEGRAM_GROUP_ID="123456789")).validate()
    assert Config.from_env(base_env(TELEGRAM_GROUP_ID="-5360754039")).validate() == []
    assert Config.from_env(base_env(TELEGRAM_GROUP_ID="-1009999999999")).validate() == []


def test_invalid_allowlist_entry_is_reported():
    cfg = Config.from_env(base_env(TELEGRAM_ALLOWED_USER_IDS="111,abc,-5"))
    assert cfg.allowed_user_ids == frozenset({111})
    assert cfg.allowed_invalid is True
    assert "TELEGRAM_ALLOWED_USER_IDS(invalid entries)" in cfg.validate()


def test_urls_reject_embedded_credentials():
    cfg = Config.from_env(base_env(OPENCODE_API_BASE="https://user:pass@example.test/v1"))
    assert "OPENCODE_API_BASE" in cfg.validate()
    cfg2 = Config.from_env(base_env(BACKUP_URL="ftp://example.test"))
    assert "BACKUP_URL" in cfg2.validate()


def test_repr_and_summary_do_not_expose_secrets():
    cfg = make_config()
    rendered = repr(cfg) + str(cfg)
    assert TOKEN not in rendered
    assert "test-api-key-not-real" not in rendered
    assert GROUP_ID not in rendered
    summary = cfg.safe_summary()
    assert "telegram_token" not in summary
    assert "api_key" not in summary
    assert summary["allowed_users"] == 2
