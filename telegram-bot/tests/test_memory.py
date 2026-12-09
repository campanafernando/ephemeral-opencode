from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from memory import (
    KINDS,
    MAX_CANDIDATES,
    MemoryItem,
    MemoryStore,
    extract_memory_candidates,
)
from store import HistoryStore, chat_key

from .helpers import GROUP_ID

CHAT = GROUP_ID
OTHER_CHAT = "-1009999999999"

# Build sensitive-looking fixtures without committing literal PII/tokens.
EMAIL = "contato" + "@" + "example.test"
CPF = "123" + "." + "456" + "." + "789" + "-" + "09"
PHONE = "(11) " + "98765" + "-" + "4321"
FAKE_TOKEN = "sk-" + "EXAMPLE" + "-not-real-" + "12345678"


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_store(tmp_path, **kwargs) -> MemoryStore:
    return MemoryStore(tmp_path / "memory.db", clock=Clock(), **kwargs)


def test_schema_indexes_and_permissions(tmp_path):
    path = tmp_path / "memory.db"
    store = MemoryStore(path, clock=Clock())
    store.remember(CHAT, "fact", "deploy", "Railway")
    store.remember_summary(CHAT, "resumo")
    store.close()

    assert (path.stat().st_mode & 0o777) == 0o600
    conn = sqlite3.connect(path)
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    indexes = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    conn.close()
    assert {"memories", "memory_summaries"} <= tables
    assert {
        "idx_memories_chat_updated",
        "idx_memories_chat_kind",
        "idx_memories_expires",
        "idx_memory_summaries_chat",
    } <= indexes
    assert GROUP_ID.encode() not in path.read_bytes()


def test_shares_database_with_history_store(tmp_path):
    path = tmp_path / "telegram-bot.sqlite3"
    clock = Clock()
    history = HistoryStore(path, clock=clock)
    memory = MemoryStore(path, clock=clock)
    try:
        history.append_turn(CHAT, "pergunta", "resposta")
        memory.remember(CHAT, "fact", "deploy", "Railway")
        assert len(history.history(CHAT)) == 2
        assert memory.list(CHAT)[0].value == "Railway"
        assert history.stats()["messages"] == 2
    finally:
        history.close()
        memory.close()

    reopened_history = HistoryStore(path, clock=clock)
    reopened_memory = MemoryStore(path, clock=clock)
    try:
        assert reopened_history.history(CHAT)[-1]["content"] == "resposta"
        assert reopened_memory.list(CHAT)[0].value == "Railway"
    finally:
        reopened_history.close()
        reopened_memory.close()


def test_remember_and_update_same_key(tmp_path):
    clock = Clock()
    store = MemoryStore(tmp_path / "memory.db", clock=clock)

    first = store.remember(
        CHAT,
        "fact",
        "Deploy",
        "Railway",
        tags=["infra", "Deploy", "deploy"],
        confidence=1.7,
    )
    assert isinstance(first, MemoryItem)
    assert first.kind == "fact"
    assert first.key == "deploy"
    assert first.value == "Railway"
    assert first.tags == ("infra", "Deploy")
    assert first.confidence == 1.0
    assert first.created_at == 1000.0
    assert first.updated_at == 1000.0
    assert first.expires_at is None
    assert first.last_used_at is None

    clock.now += 10
    second = store.remember(
        CHAT,
        "fact",
        "deploy",
        "Fly.io",
        tags="infra, cloud",
        source="operator",
        confidence=-1,
        ttl_seconds=60,
    )
    assert second.id == first.id
    assert second.created_at == 1000.0
    assert second.updated_at == 1010.0
    assert second.value == "Fly.io"
    assert second.tags == ("infra", "cloud")
    assert second.source == "operator"
    assert second.confidence == 0.0
    assert second.expires_at == 1070.0

    items = store.list(CHAT)
    assert len(items) == 1
    assert items[0].value == "Fly.io"

    different_kind = store.remember(CHAT, "note", "deploy", "anotação")
    assert different_kind.id != first.id
    assert len(store.list(CHAT)) == 2
    store.close()


def test_chat_isolation_and_hash_acceptance(tmp_path):
    store = make_store(tmp_path)
    hashed = chat_key(CHAT)

    store.remember(CHAT, "fact", "canal", "telegram")
    store.remember(OTHER_CHAT, "fact", "canal", "outro")
    assert [item.value for item in store.search(CHAT, "canal")] == ["telegram"]
    assert [item.value for item in store.search(OTHER_CHAT, "canal")] == ["outro"]

    assert [item.value for item in store.list(hashed)] == ["telegram"]
    store.remember(hashed, "fact", "canal", "atualizado")
    assert len(store.list(CHAT)) == 1
    assert store.list(CHAT)[0].value == "atualizado"
    store.close()


def test_remember_rejects_empty_and_invalid(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(ValueError):
        store.remember(CHAT, "fact", "chave", "   ")
    with pytest.raises(ValueError):
        store.remember(CHAT, "fact", "   ", "valor")
    with pytest.raises(ValueError):
        store.remember(CHAT, "inventado", "chave", "valor")
    with pytest.raises(ValueError):
        store.remember(CHAT, "", "chave", "valor")
    assert store.list(CHAT) == []
    store.close()


@pytest.mark.parametrize(
    "value",
    [
        "senha" + "=" + "abcd1234",
        "token" + ": " + "abc123xyz",
        "api_key" + "=" + "deadbeef",
        "meu token é " + "abc123",
        FAKE_TOKEN,
        EMAIL,
        CPF,
        PHONE,
    ],
)
def test_remember_rejects_secret_and_pii(tmp_path, value):
    store = make_store(tmp_path)
    with pytest.raises(ValueError) as excinfo:
        store.remember(CHAT, "fact", "dado", value)
    message = str(excinfo.value)
    assert value not in message
    assert "example.test" not in message
    assert store.list(CHAT) == []
    store.close()


def test_remember_rejects_secret_looking_key(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(ValueError):
        store.remember(CHAT, "fact", "senha", "hunter2")
    with pytest.raises(ValueError):
        store.remember(CHAT, "fact", "api_key", "valor-qualquer")
    with pytest.raises(ValueError):
        store.remember(CHAT, "fact", "chave", "valor-qualquer")
    assert store.list(CHAT) == []
    store.close()


def test_kind_aliases(tmp_path):
    store = make_store(tmp_path)
    assert store.remember(CHAT, "preferência", "tom", "curto").kind == "preference"
    assert store.remember(CHAT, "nota", "extra", "texto").kind == "note"
    assert store.remember(CHAT, "decisão", "banco", "sqlite").kind == "decision"
    assert {item.kind for item in store.list(CHAT)} <= KINDS
    store.close()


def test_search_is_accent_and_case_insensitive(tmp_path):
    store = make_store(tmp_path)
    store.remember(
        CHAT,
        "fact",
        "deploy",
        "Produção usa Railway",
        tags=("Infraestrutura",),
    )
    store.remember(CHAT, "preference", "tom", "respostas curtas")

    assert [item.key for item in store.search(CHAT, "PRODUCAO")] == ["deploy"]
    assert [item.key for item in store.search(CHAT, "produção")] == ["deploy"]
    assert [item.key for item in store.search(CHAT, "INFRAESTRUTURA")] == ["deploy"]
    assert [item.key for item in store.search(CHAT, "railway")] == ["deploy"]
    assert [item.key for item in store.search(CHAT, "curtas")] == ["tom"]
    assert len(store.search(CHAT, "")) == 2
    store.close()


def test_search_orders_by_score_then_recency(tmp_path):
    clock = Clock()
    store = MemoryStore(tmp_path / "memory.db", clock=clock)

    store.remember(CHAT, "fact", "deploy", "Railway")
    clock.now += 10
    store.remember(CHAT, "note", "outro", "deploy")
    clock.now += 10
    store.remember(CHAT, "fact", "deploy_extra", "Fly.io")

    results = store.search(CHAT, "deploy")
    assert [item.key for item in results] == [
        "deploy_extra",  # key match, newest
        "deploy",  # key match, older
        "outro",  # value match
    ]
    store.close()


def test_search_kinds_filter_and_limit(tmp_path):
    store = make_store(tmp_path)
    store.remember(CHAT, "fact", "fato", "um")
    store.remember(CHAT, "preference", "pref", "dois")
    store.remember(CHAT, "decision", "dec", "três")

    preferences = store.search(CHAT, "", kinds="preference")
    assert [item.key for item in preferences] == ["pref"]
    assert [item.key for item in store.search(CHAT, "", kinds=("fact", "decision"))] == [
        "dec",
        "fato",
    ]
    assert len(store.search(CHAT, "", limit=1)) == 1
    assert ["pref"] == [item.key for item in store.search(CHAT, "", kinds=["preference"])]
    store.close()


def test_list_limit_and_recency(tmp_path):
    clock = Clock()
    store = MemoryStore(tmp_path / "memory.db", clock=clock)
    for index in range(5):
        store.remember(CHAT, "fact", f"k{index}", f"v{index}")
        clock.now += 1

    assert [item.key for item in store.list(CHAT)] == ["k4", "k3", "k2", "k1", "k0"]
    assert [item.key for item in store.list(CHAT, limit=2)] == ["k4", "k3"]
    store.close()


def test_forget_by_key_kind_id_and_requires_criterion(tmp_path):
    store = make_store(tmp_path)
    first = store.remember(CHAT, "fact", "a", "1")
    store.remember(CHAT, "preference", "b", "2")
    third = store.remember(CHAT, "fact", "c", "3")
    store.remember(OTHER_CHAT, "fact", "a", "outro")

    with pytest.raises(ValueError):
        store.forget(CHAT)

    assert store.forget(CHAT, key="A") == 1
    assert store.forget(CHAT, kind="preference") == 1
    assert store.forget(CHAT, id=third.id) == 1
    assert store.forget(CHAT, id=first.id) == 0
    assert store.list(CHAT) == []
    assert len(store.list(OTHER_CHAT)) == 1
    store.close()


def test_ttl_expiry_stats_and_prune(tmp_path):
    clock = Clock()
    store = MemoryStore(
        tmp_path / "memory.db", default_ttl_seconds=5, clock=clock
    )
    store.remember(CHAT, "fact", "curta", "expira")
    clock.now += 6

    assert store.list(CHAT) == []
    assert store.search(CHAT, "expira") == []
    assert store.stats(CHAT)["items"] == 0
    assert store.stats(CHAT)["expired"] == 1
    assert store.prune() == 1
    assert store.stats(CHAT)["expired"] == 0

    clock.now += 100
    store.remember(CHAT, "fact", "longa", "fica", ttl_seconds=60)
    clock.now += 59
    assert len(store.list(CHAT)) == 1
    clock.now += 2
    assert store.list(CHAT) == []
    assert store.prune() == 1
    store.close()


def test_max_items_prune_keeps_newest(tmp_path):
    clock = Clock()
    store = MemoryStore(tmp_path / "memory.db", max_items=3, clock=clock)
    for index in range(5):
        store.remember(CHAT, "fact", f"k{index}", f"v{index}")
        clock.now += 1

    assert [item.key for item in store.list(CHAT)] == ["k4", "k3", "k2"]
    assert store.stats(CHAT)["items"] == 3
    assert store.prune() == 0
    store.close()


def test_context_format_limit_and_empty(tmp_path):
    store = make_store(tmp_path)
    assert store.context(CHAT) == ""

    store.remember(CHAT, "fact", "deploy", "Railway produção")
    store.remember(CHAT, "preference", "tom", "respostas curtas", tags=("estilo",))
    store.remember_summary(CHAT, "resumo operacional")

    text = store.context(CHAT, "", limit=2)
    assert text.startswith("<memory>\n")
    assert text.endswith("</memory>")
    assert "resumo: resumo operacional" in text
    assert "- fact: deploy = Railway produção" in text
    assert "tags: estilo" in text

    relevant = store.context(CHAT, "deploy", limit=2)
    assert "deploy" in relevant
    assert "tags: estilo" not in relevant

    short = store.context(CHAT, "", limit=8, max_chars=120)
    assert short.startswith("<memory>")
    assert short.endswith("</memory>")
    assert len(short) <= 120
    store.close()


def test_context_marks_last_used(tmp_path):
    clock = Clock()
    store = MemoryStore(tmp_path / "memory.db", clock=clock)
    item = store.remember(CHAT, "fact", "deploy", "Railway")
    assert item.last_used_at is None

    clock.now += 30
    store.context(CHAT, "deploy")
    assert store.list(CHAT)[0].last_used_at == 1030.0
    store.close()


def test_summaries_are_redacted_limited_and_latest(tmp_path):
    store = make_store(tmp_path)
    first_id = store.remember_summary(CHAT, "primeiro resumo")
    assert isinstance(first_id, int)
    assert store.latest_summary(CHAT) == "primeiro resumo"
    assert store.latest_summary(OTHER_CHAT) is None

    store.remember_summary(CHAT, "segundo resumo", covers_until_id=42)
    assert store.latest_summary(CHAT) == "segundo resumo"
    assert store.latest_summary(OTHER_CHAT) is None

    store.remember_summary(CHAT, "contato " + EMAIL + " " + "x" * 200, max_chars=120)
    latest = store.latest_summary(CHAT)
    assert latest is not None
    assert EMAIL not in latest
    assert "[email]" in latest
    assert len(latest) <= 120

    store.remember_summary(CHAT, "y" * 500, max_chars=40)
    assert len(store.latest_summary(CHAT)) <= 40

    with pytest.raises(ValueError):
        store.remember_summary(CHAT, "   ")
    with pytest.raises(ValueError):
        store.remember_summary(CHAT, "")

    store.close()
    conn = sqlite3.connect(tmp_path / "memory.db")
    row = conn.execute(
        "SELECT covers_until_id FROM memory_summaries WHERE summary = 'segundo resumo'"
    ).fetchone()
    conn.close()
    assert row == (42,)


def test_summary_redacts_secret_assignment(tmp_path):
    store = make_store(tmp_path)
    store.remember_summary(CHAT, "senha: minha senha longa\nresto do resumo")
    latest = store.latest_summary(CHAT)
    assert latest is not None
    assert "minha senha longa" not in latest
    assert "[redacted]" in latest
    store.close()


def test_summary_retention_is_bounded(tmp_path):
    store = make_store(tmp_path)
    for index in range(25):
        store.remember_summary(CHAT, f"resumo {index}")

    assert store.stats(CHAT)["summaries"] == 20
    assert store.latest_summary(CHAT) == "resumo 24"
    store.close()


def test_reopen_preserves_memories_and_summaries(tmp_path):
    path = tmp_path / "memory.db"
    clock = Clock()
    store = MemoryStore(path, clock=clock)
    item = store.remember(CHAT, "fact", "deploy", "Railway")
    store.remember_summary(CHAT, "resumo persistente")
    store.close()

    reopened = MemoryStore(path, clock=clock)
    assert reopened.list(CHAT)[0].id == item.id
    assert reopened.list(CHAT)[0].value == "Railway"
    assert reopened.latest_summary(CHAT) == "resumo persistente"

    updated = reopened.remember(CHAT, "fact", "deploy", "Fly.io")
    assert updated.id == item.id
    assert len(reopened.list(CHAT)) == 1
    reopened.close()


def test_stats_counts_without_content(tmp_path):
    store = make_store(tmp_path)
    store.remember(CHAT, "fact", "a", "1")
    store.remember(CHAT, "preference", "b", "2")
    store.remember_summary(CHAT, "resumo")
    assert store.stats(CHAT) == {
        "items": 2,
        "kinds": 2,
        "expired": 0,
        "summaries": 1,
    }
    store.close()


def test_closed_store_raises(tmp_path):
    store = make_store(tmp_path)
    store.close()
    with pytest.raises(RuntimeError):
        store.list(CHAT)
    with pytest.raises(RuntimeError):
        store.remember(CHAT, "fact", "a", "b")
    store.close()  # idempotent


def test_concurrent_remember_and_search(tmp_path):
    store = make_store(tmp_path, max_items=100)

    def worker(index: int) -> None:
        for turn in range(10):
            store.remember(
                CHAT,
                "fact",
                f"key_{index}_{turn}",
                f"value {index}-{turn}",
            )
            store.search(CHAT, f"value {index}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(worker, range(4)))

    assert store.stats(CHAT)["items"] == 40
    assert len(store.list(CHAT, limit=100)) == 40
    store.close()


def test_repr_hides_value(tmp_path):
    store = make_store(tmp_path)
    item = store.remember(CHAT, "fact", "rotulo", "valor-que-nao-deve-ir-para-log")
    assert item.value == "valor-que-nao-deve-ir-para-log"
    assert "valor-que-nao-deve-ir-para-log" not in repr(item)
    assert "valor-que-nao-deve-ir-para-log" not in str(store)
    store.close()


def test_extract_portuguese_patterns():
    text = (
        "Lembre-se que o deploy usa Railway.\n"
        "Prefiro respostas curtas.\n"
        "Decidimos que o banco fica no volume.\n"
        "Regra: nunca rodar duas instâncias.\n"
        "Meu projeto é o ephemeral-opencode.\n"
        "modelo=glm-5.3-flash"
    )
    candidates = extract_memory_candidates(text)
    assert [item["kind"] for item in candidates] == [
        "note",
        "preference",
        "decision",
        "decision",
        "project",
        "fact",
    ]
    assert candidates[0]["key"] == "lembrete_deploy_usa_railway"
    assert candidates[0]["value"] == "o deploy usa Railway"
    assert candidates[1]["key"] == "preferencia_respostas_curtas"
    assert candidates[2]["key"] == "decisao_banco_fica_volume"
    assert candidates[3]["tags"] == ("regra",)
    assert candidates[4]["key"] == "projeto_ephemeral_opencode"
    assert candidates[4]["value"] == "ephemeral-opencode"
    assert candidates[5]["key"] == "modelo"
    assert candidates[5]["value"] == "glm-5.3-flash"
    assert candidates[5]["tags"] == ("explicit",)
    for candidate in candidates:
        assert candidate["kind"] in KINDS
        assert isinstance(candidate["tags"], tuple)
        assert 0.0 <= candidate["confidence"] <= 1.0
    assert candidates == extract_memory_candidates(text)


def test_extract_english_patterns():
    text = (
        "Remember that backups run nightly. "
        "I prefer short answers. "
        "Rule: one instance only. "
        "My project is Assistant. "
        "we decided that Redis is optional."
    )
    candidates = extract_memory_candidates(text)
    assert [item["kind"] for item in candidates] == [
        "note",
        "preference",
        "decision",
        "project",
        "decision",
    ]
    assert candidates[0]["key"] == "lembrete_backups_run_nightly"
    assert candidates[3]["value"] == "Assistant"


def test_extract_key_value_and_quotes():
    candidates = extract_memory_candidates(
        'canal=telegram nota="usa espaço" vazio='
    )
    assert [(item["key"], item["value"]) for item in candidates] == [
        ("canal", "telegram"),
        ("nota", "usa espaço"),
    ]


def test_extract_skips_secrets_and_pii():
    text = "\n".join(
        [
            "lembre que a senha é abc123",
            "lembre que meu token é abc123",
            "lembre que o contato é " + EMAIL,
            "cpf=" + CPF,
            "telefone=" + PHONE,
            "token=" + FAKE_TOKEN,
        ]
    )
    assert extract_memory_candidates(text) == []

    mixed = "lembre que a senha é abc123\nlembre que o deploy é seguro"
    candidates = extract_memory_candidates(mixed)
    assert len(candidates) == 1
    assert candidates[0]["key"] == "lembrete_deploy_seguro"


def test_extract_does_not_invent_and_caps_count():
    assert extract_memory_candidates("o deploy usa Railway e o banco fica no volume") == []
    assert extract_memory_candidates("") == []

    text = "\n".join(f"lembre que fato numero {index}" for index in range(20))
    candidates = extract_memory_candidates(text)
    assert len(candidates) == MAX_CANDIDATES
    assert [item["value"] for item in candidates] == [
        f"fato numero {index}" for index in range(MAX_CANDIDATES)
    ]
    assert all(len(item["value"]) <= 500 for item in candidates)
