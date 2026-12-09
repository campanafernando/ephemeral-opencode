from __future__ import annotations

import logging

import pytest

from config import Config
from handlers import (
    EXPIRED_TOKEN_TEXT,
    INVALID_TOKEN_TEXT,
    NO_PENDING_TEXT,
    PERSONAL_OPS_GENERIC_ERROR_TEXT,
    BotHandler,
)
from personal_client import JobCard, PersonalOpsError, PreparedApplication, SubmitResult
from memory import MemoryStore
from profile import ProfileStore
from store import HistoryStore

from .helpers import FakeLLM, FakeOps, FakeTelegram, GROUP_ID, make_config, make_update


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_cards(count: int = 5) -> list[JobCard]:
    return [
        JobCard(
            url=f"https://www.linkedin.com/jobs/view/{index}/",
            title=f"Vaga {index}",
            company=f"Empresa {index}",
            location="Remoto",
            remote=True,
            easy_apply=True,
        )
        for index in range(1, count + 1)
    ]


class FakePersonalClient:
    def __init__(
        self,
        *,
        cards=None,
        prepared=None,
        submitted=None,
        posts=None,
        search_error=None,
        prepare_error=None,
        submit_error=None,
    ) -> None:
        self.cards = list(cards or [])
        self.posts = list(posts or [])
        self.prepared = prepared or PreparedApplication()
        self.submitted = submitted or SubmitResult(status="submitted", submitted=True)
        self.search_error = search_error
        self.prepare_error = prepare_error
        self.submit_error = submit_error
        self.search_calls = 0
        self.search_kwargs: list[dict[str, object]] = []
        self.posts_calls: list[dict[str, object]] = []
        self.prepare_calls: list[str] = []
        self.submit_calls: list[str] = []

    def search(self, query: str = "", limit=None, **kwargs):
        self.search_calls += 1
        self.search_kwargs.append({"query": query, "limit": limit, **kwargs})
        if self.search_error:
            raise self.search_error
        return list(self.cards)

    def search_posts(self, query: str = "", limit: int = 5, **kwargs):
        self.posts_calls.append({"query": query, "limit": limit, **kwargs})
        return list(self.posts)

    def prepare(self, job_url):
        self.prepare_calls.append(job_url)
        if self.prepare_error:
            raise self.prepare_error
        return self.prepared

    def submit(self, token):
        self.submit_calls.append(token)
        if self.submit_error:
            raise self.submit_error
        return self.submitted


def build_handler(
    tmp_path,
    *,
    personal_client=None,
    personal_ops_enabled: bool = True,
    linkedin_enabled: bool = True,
    auto_submit: bool = False,
    clock: Clock | None = None,
):
    cfg = make_config(
        db_path=str(tmp_path / "history.db"),
        personal_ops_enabled=personal_ops_enabled,
        personal_ops_linkedin_enabled=linkedin_enabled,
        personal_ops_auto_submit=auto_submit,
        accept_plain=True,
    )
    store = HistoryStore(
        cfg.db_path,
        max_messages=cfg.max_history,
        ttl_seconds=cfg.history_ttl_hours * 3600,
        max_content_chars=max(cfg.max_input_chars, cfg.max_reply_chars),
        max_total_chars=cfg.max_context_chars,
        clock=clock or Clock(),
    )
    telegram = FakeTelegram()
    llm = FakeLLM()
    ops = FakeOps()
    profile = ProfileStore(cfg.db_path)
    handler = BotHandler(
        config=cfg,
        telegram=telegram,
        llm=llm,
        store=store,
        ops=ops,
        bot_username="Assistant",
        knowledge="fatos de teste",
        profile=profile,
        personal_client=personal_client,
        clock=clock or Clock(),
    )
    return handler, telegram, llm, store, cfg


def prepare_ready(token: str = "tok-one-time") -> PreparedApplication:
    return PreparedApplication(
        status="preview_ready",
        job_url="https://www.linkedin.com/jobs/view/1/",
        title="Vaga 1",
        company="Empresa 1",
        selected_resume="CV EN.pdf",
        filled_fields=("email", "phone"),
        unknown_fields=("salary",),
        confirmation_required=True,
        confirmation_token=token,
    )


def test_linkedin_flag_off_keeps_read_only_preview(tmp_path):
    class ExplodingClient(FakePersonalClient):
        def search(self):  # pragma: no cover - must not run
            raise AssertionError("live client must not run when the flag is off")

        def prepare(self, job_url):  # pragma: no cover
            raise AssertionError("live client must not run when the flag is off")

    handler, telegram, llm, store, _ = build_handler(
        tmp_path, personal_client=ExplodingClient(), linkedin_enabled=False
    )

    handler.handle_update(make_update("checa vagas"))

    assert telegram.sent[0]["text"].startswith("Plano somente leitura:")
    assert llm.calls == []
    assert store.history(GROUP_ID) == []


def test_monitor_shows_five_compact_cards_and_skips_llm(tmp_path):
    client = FakePersonalClient(cards=make_cards(6))
    handler, telegram, llm, store, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("checa vagas"))

    reply = telegram.sent[-1]["text"]
    assert reply.startswith("Vagas encontradas (5):")
    assert "1. Vaga 1 — Empresa 1" in reply
    assert "5. Vaga 5 — Empresa 5" in reply
    assert "Vaga 6" not in reply
    assert "aplica 2" in reply
    assert client.search_calls == 1
    assert llm.calls == []
    assert store.history(GROUP_ID) == []


def test_apply_uses_cached_cards_and_stores_one_pending_token(tmp_path):
    client = FakePersonalClient(cards=make_cards(5), prepared=prepare_ready("tok-abc"))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("checa vagas"))
    handler.handle_update(make_update("aplica 2", message_id=11))

    assert client.search_calls == 1
    assert client.prepare_calls == ["https://www.linkedin.com/jobs/view/2/"]
    preview = telegram.sent[-1]["text"]
    assert "Prévia da candidatura" in preview
    assert "Vaga 2" in preview
    assert "/confirmar tok-abc" in preview
    assert "uso único" in preview
    assert len(handler._pending) == 1
    assert handler._pending[GROUP_ID].token == "tok-abc"
    assert "tok-abc" not in repr(handler._pending[GROUP_ID])


def test_apply_without_cache_searches_then_prepares_selected_job(tmp_path):
    client = FakePersonalClient(cards=make_cards(5), prepared=prepare_ready("tok-xyz"))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 3"))

    assert client.search_calls == 1
    assert client.prepare_calls == ["https://www.linkedin.com/jobs/view/3/"]
    assert "/confirmar tok-xyz" in telegram.sent[-1]["text"]


def test_confirm_submits_once_and_clears_pending(tmp_path):
    clock = Clock()
    client = FakePersonalClient(cards=make_cards(5), prepared=prepare_ready("tok-abc"))
    handler, telegram, _, _, _ = build_handler(
        tmp_path, personal_client=client, clock=clock
    )

    handler.handle_update(make_update("aplica 1"))
    handler.handle_update(make_update("/confirmar tok-abc", message_id=11))

    assert client.submit_calls == ["tok-abc"]
    assert telegram.sent[-1]["text"].startswith("Candidatura enviada: Vaga 1")
    assert handler._pending == {}

    handler.handle_update(make_update("/confirmar tok-abc", message_id=12))
    assert client.submit_calls == ["tok-abc"]
    assert telegram.sent[-1]["text"] == NO_PENDING_TEXT


def test_plain_confirm_text_is_accepted_when_enabled(tmp_path):
    client = FakePersonalClient(cards=make_cards(5), prepared=prepare_ready("tok-plain"))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))
    handler.handle_update(make_update("confirmar tok-plain", message_id=11))

    assert client.submit_calls == ["tok-plain"]
    assert "Candidatura enviada" in telegram.sent[-1]["text"]


def test_invalid_token_does_not_submit_and_keeps_pending(tmp_path):
    client = FakePersonalClient(cards=make_cards(5), prepared=prepare_ready("tok-right"))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))
    handler.handle_update(make_update("/confirmar tok-wrong", message_id=11))

    assert client.submit_calls == []
    assert telegram.sent[-1]["text"] == INVALID_TOKEN_TEXT
    assert handler._pending[GROUP_ID].token == "tok-right"


def test_expired_token_does_not_submit_and_clears_pending(tmp_path):
    clock = Clock()
    client = FakePersonalClient(cards=make_cards(5), prepared=prepare_ready("tok-old"))
    handler, telegram, _, _, _ = build_handler(
        tmp_path, personal_client=client, clock=clock
    )

    handler.handle_update(make_update("aplica 1"))
    clock.now += 601
    handler.handle_update(make_update("/confirmar tok-old", message_id=11))

    assert client.submit_calls == []
    assert telegram.sent[-1]["text"] == EXPIRED_TOKEN_TEXT
    assert handler._pending == {}


def test_confirm_rejects_tokens_with_extra_words(tmp_path):
    client = FakePersonalClient(cards=make_cards(5), prepared=prepare_ready("tok-abc"))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))
    handler.handle_update(make_update("/confirmar tok-abc extra", message_id=11))

    assert client.submit_calls == []
    assert "Use `/confirmar <token>`" in telegram.sent[-1]["text"]


def test_search_api_error_is_friendly_and_never_logs_secrets(tmp_path, caplog):
    secret_url = "http://personal.internal.example/api/personal"
    secret_token = "super-secret-personal-token"
    client = FakePersonalClient(
        search_error=PersonalOpsError("timeout", 504)
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    with caplog.at_level(logging.DEBUG, logger="telegram_bot"):
        handler.handle_update(make_update("checa vagas"))

    reply = telegram.sent[-1]["text"]
    assert "Não consegui falar com a integração" in reply
    assert "personal-ops linkedin failed kind=timeout status=504" in caplog.text
    assert secret_url not in caplog.text
    assert secret_token not in caplog.text
    assert "checa vagas" not in caplog.text


def test_prepare_needs_human_shows_reason_and_no_pending(tmp_path):
    prepared = PreparedApplication(status="needs_human", reason="login")
    client = FakePersonalClient(cards=make_cards(5), prepared=prepared)
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))

    reply = telegram.sent[-1]["text"]
    assert "login/senha" in reply
    assert "expirado" in reply
    assert "Nada foi enviado" in reply
    assert handler._pending == {}


def test_apply_out_of_range_does_not_prepare(tmp_path):
    client = FakePersonalClient(cards=make_cards(5))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 9"))

    assert client.prepare_calls == []
    assert "Não encontrei essa vaga" in telegram.sent[-1]["text"]


def test_uncertain_submit_is_reported_without_retry(tmp_path):
    client = FakePersonalClient(
        cards=make_cards(5),
        prepared=prepare_ready("tok-uncertain"),
        submitted=SubmitResult(status="uncertain", reason="submit_outcome_unknown"),
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))
    handler.handle_update(make_update("/confirmar tok-uncertain", message_id=11))

    assert client.submit_calls == ["tok-uncertain"]
    assert "pode ter acontecido" in telegram.sent[-1]["text"]
    assert handler._pending == {}


def test_api_error_on_prepare_is_friendly(tmp_path):
    client = FakePersonalClient(
        cards=make_cards(5),
        prepare_error=PersonalOpsError("unauthorized", 401),
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))

    assert "credencial" in telegram.sent[-1]["text"]
    assert handler._pending == {}


def test_config_parses_linkedin_settings_and_redacts_secrets():
    url = "https://personal.example.test/api/personal"
    token = "config-secret-token"
    cfg = Config.from_env(
        {
            "PERSONAL_OPS_LINKEDIN_ENABLED": "1",
            "PERSONAL_OPS_API_URL": url + "/",
            "PERSONAL_OPS_TOKEN": token,
        }
    )

    assert cfg.personal_ops_linkedin_enabled is True
    assert cfg.personal_ops_api_url == url
    assert cfg.personal_ops_token == token
    assert token not in repr(cfg)
    assert token not in str(cfg.safe_summary())
    assert url not in repr(cfg)
    assert url not in str(cfg.safe_summary())
    assert cfg.safe_summary()["personal_ops_linkedin"] is True


def test_config_linkedin_flag_defaults_off():
    cfg = Config.from_env({})
    assert cfg.personal_ops_linkedin_enabled is False
    assert cfg.personal_ops_api_url == ""
    assert cfg.personal_ops_token == ""


def test_search_action_passes_query_and_limit_without_easy_apply(tmp_path):
    client = FakePersonalClient(cards=make_cards(3))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("busca 5 vagas python django offshore"))

    assert client.search_calls == 1
    kwargs = client.search_kwargs[-1]
    assert kwargs["query"] == "python django offshore"
    assert kwargs["limit"] == 5
    assert "easy_apply" not in kwargs
    assert telegram.sent[-1]["text"].startswith("Vagas encontradas (3):")
    assert any("Vaga 1" in sent["text"] for sent in telegram.sent)


def test_dead_card_auto_skips_to_next_without_asking(tmp_path):
    cards = make_cards(2)
    client = PrepareMapClient(
        cards,
        {
            cards[0].url: PersonalOpsError(
                "conflict", 409, reason="ambiguous_state"
            ),
            cards[1].url: prepare_ready("tok-after-dead"),
        },
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._last_jobs[GROUP_ID] = tuple(cards)

    handler.handle_update(make_update("aplica 1"))

    assert client.prepare_calls == [cards[0].url, cards[1].url]
    reply = "\n".join(item["text"] for item in telegram.sent)
    assert "O que você quer fazer" not in reply
    assert "/confirmar tok-after-dead" in reply
    assert "Candidatura enviada" not in reply
    assert handler._pending


def test_checkpoint_stops_for_password_without_guessing(tmp_path):
    client = FakePersonalClient(
        cards=make_cards(1),
        prepare_error=PersonalOpsError(
            "conflict", 409, reason="checkpoint"
        ),
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))

    reply = telegram.sent[-1]["text"]
    assert "login/senha" in reply
    assert "não vou adivinhar" in reply
    assert "Candidatura enviada" not in reply


def test_confirm_conflict_reason_does_not_retry_or_claim_success(tmp_path):
    client = FakePersonalClient(cards=make_cards(3), prepared=prepare_ready("tok-c"))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))
    client.submit_error = PersonalOpsError(
        "conflict", 409, reason="ambiguous_state"
    )
    handler.handle_update(make_update("/confirmar tok-c", message_id=11))

    assert client.submit_calls == ["tok-c"]
    reply = telegram.sent[-1]["text"]
    assert "estado ambíguo" in reply
    assert "Nada foi enviado" in reply
    assert "Candidatura enviada" not in reply
    assert handler._pending == {}


def test_conflict_without_reason_keeps_generic_fallback(tmp_path):
    client = FakePersonalClient(
        cards=make_cards(3),
        prepare_error=PersonalOpsError("conflict", 409),
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))

    reply = telegram.sent[-1]["text"]
    assert "conflito no formulário" in reply
    assert "tenta ats" in reply
    assert "Candidatura enviada" not in reply


def test_cards_show_channel_label_from_api(tmp_path):
    cards = [
        {
            "title": "Vaga Gupy",
            "company": "Empresa",
            "url": "https://example.gupy.io/job/1",
            "channel": "gupy",
        }
    ]
    client = FakePersonalClient(cards=cards)
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("monitora vagas"))

    assert "Gupy" in telegram.sent[-1]["text"]


def test_personal_ops_timeout_defaults_and_override():
    assert Config.from_env({}).personal_ops_timeout == 120.0
    assert Config.from_env({"PERSONAL_OPS_TIMEOUT": "180"}).personal_ops_timeout == 180.0


class RoutingPersonalClient(FakePersonalClient):
    def __init__(self, mapping, **kwargs):
        super().__init__(**kwargs)
        self.mapping = {key: list(value) for key, value in mapping.items()}

    def search(self, query: str = "", limit=None, **kwargs):
        self.search_calls += 1
        self.search_kwargs.append({"query": query, "limit": limit, **kwargs})
        return list(self.mapping.get(query, []))


def test_search_ack_and_broad_clean_query_with_auto_prepare(tmp_path):
    client = FakePersonalClient(
        cards=make_cards(1), prepared=prepare_ready("tok-search")
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(
        make_update(
            "busca pra mim 5 vagas python backend latam offshore no linkedin "
            "ou links relacionados e aplique os formulários e use meu cv"
        )
    )

    assert telegram.sent[0]["text"].startswith("Ok!")
    kwargs = client.search_kwargs[-1]
    assert kwargs["query"] == "python backend latam offshore"
    assert kwargs["limit"] == 5
    assert kwargs["broad"] is True
    assert any(call.get("easy_apply") for call in client.search_kwargs)
    assert client.prepare_calls == ["https://www.linkedin.com/jobs/view/1/"]
    assert telegram.sent[-1]["text"].startswith("Prévia da candidatura")


def test_empty_exact_search_falls_back_to_simplified_query(tmp_path):
    card = make_cards(1)[0]
    client = RoutingPersonalClient(
        {
            "python backend latam offshore": [],
            "python backend": [card],
        }
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("busca 5 vagas python backend latam offshore"))

    assert client.search_calls == 3
    assert [call["query"] for call in client.search_kwargs] == [
        "python backend latam offshore",
        "python backend latam offshore",
        "python backend",
    ]
    assert any("ampliar" in sent["text"] for sent in telegram.sent)
    assert telegram.sent[-1]["text"].startswith("Vagas encontradas")


def test_search_followup_explains_and_retries_broad(tmp_path):
    client = RoutingPersonalClient(
        {
            "python backend latam offshore": [],
            "python backend": [],
        }
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("busca 5 vagas python backend latam offshore"))
    handler.handle_update(make_update("como não?", message_id=11))

    assert any("filtro rígido" in sent["text"] for sent in telegram.sent)
    assert client.search_calls >= 3


class PrepareMapClient(FakePersonalClient):
    def __init__(self, cards, prepare_map, **kwargs):
        super().__init__(cards=cards, **kwargs)
        self.prepare_map = dict(prepare_map)

    def prepare(self, job_url):
        self.prepare_calls.append(job_url)
        value = self.prepare_map[job_url]
        if isinstance(value, Exception):
            raise value
        return value


def test_auto_apply_tries_next_easy_apply_when_first_is_stale(tmp_path):
    cards = make_cards(2)
    first_url = cards[0].url
    second_url = cards[1].url
    client = PrepareMapClient(
        cards,
        {
            first_url: PersonalOpsError("conflict", 409, reason="no_easy_apply"),
            second_url: prepare_ready("tok-second"),
        },
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("busca 2 vagas python e aplique"))

    assert client.prepare_calls == [first_url, second_url]
    assert any("próxima" in sent["text"] for sent in telegram.sent)
    assert telegram.sent[-1]["text"].startswith("Prévia da candidatura")
    assert handler._pending[GROUP_ID].token == "tok-second"


def test_conflict_message_includes_unknown_question_label(tmp_path):
    client = FakePersonalClient(
        cards=make_cards(1),
        prepare_error=PersonalOpsError(
            "conflict",
            409,
            reason="unknown_required_question",
            unknown_fields=("How many years of Python experience?",),
        ),
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("aplica 1"))

    replies = "\n".join(item["text"] for item in telegram.sent)
    assert "How many years of Python experience?" in replies
    assert "Pergunta 1/1" in replies
    assert "Responda com o texto da sua resposta." in replies
    assert "Nada foi enviado" in replies
    assert GROUP_ID in handler._pending_questions


def test_auto_apply_stops_on_unknown_required_question_and_asks_operator(tmp_path):
    cards = make_cards(2)
    first_url = cards[0].url
    client = PrepareMapClient(
        cards,
        {
            first_url: PersonalOpsError(
                "conflict",
                409,
                reason="unknown_required_question",
                unknown_fields=("How many years of Python experience?",),
            ),
            cards[1].url: prepare_ready("tok-second"),
        },
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("busca 2 vagas python e aplique"))

    assert client.prepare_calls == [first_url]
    assert any(
        "How many years of Python experience?" in sent["text"]
        for sent in telegram.sent
    )
    assert not any("Parei aqui" in sent["text"] for sent in telegram.sent)
    assert GROUP_ID in handler._pending_questions


class AnswersRecordingClient(FakePersonalClient):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.answers_seen = None

    def prepare(self, job_url, *, profile=None, answers=None):
        self.prepare_calls.append(job_url)
        self.answers_seen = answers
        return self.prepared


def test_personal_ops_remembers_operator_answers_and_prepares_this_job(tmp_path):
    memory = MemoryStore(str(tmp_path / "memory.db"))
    card = make_cards(1)[0]
    client = AnswersRecordingClient(prepared=prepare_ready("tok-memory"))
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._memory = memory
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(
        make_update(
            "pra essa aí se candidate responda 6 anos de development e 9 de "
            "python ja adicione na memória e use o cv de ref pra responder oq "
            "puder bora"
        )
    )

    assert client.prepare_calls == [card.url]
    assert client.answers_seen["years_python"] == "9"
    assert client.answers_seen["years_development"] == "6"
    keys = {item.key for item in memory.list(GROUP_ID, limit=50)}
    assert {"years_python", "years_development"} <= keys
    assert telegram.sent[-1]["text"].startswith("Prévia da candidatura")


# --------------------------------------------------------------------------- #
# external ATS / Gupy routing
# --------------------------------------------------------------------------- #
class AtsFakeClient(FakePersonalClient):
    def __init__(self, *, ats_prepared=None, ats_errors=None, **kwargs):
        super().__init__(**kwargs)
        self.ats_prepared = ats_prepared or PreparedApplication(
            status="preview_ready",
            channel="gupy",
            job_url="https://acme.gupy.io/jobs/1",
            filled_fields=("email",),
            confirmation_required=True,
            confirmation_token="tok-ats",
        )
        self.ats_errors = list(ats_errors or [])
        self.prepare_ats_calls: list[dict] = []
        self.submit_ats_calls: list[str] = []

    def prepare_ats(self, job_url, *, channel="", profile=None, cv_ref=""):
        self.prepare_ats_calls.append(
            {"job_url": job_url, "channel": channel, "profile": profile}
        )
        if self.ats_errors:
            raise self.ats_errors.pop(0)
        return self.ats_prepared

    def submit_ats(self, token):
        self.submit_ats_calls.append(token)
        return SubmitResult(status="submitted", submitted=True)


def test_gupy_card_routes_to_ats_and_confirms_with_submit_ats(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/9/",
        title="Vaga Gupy",
        company="Empresa",
        channel="gupy",
    )
    client = AtsFakeClient(cards=[card])
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(make_update("aplica 1"))
    assert client.prepare_calls == []
    assert client.prepare_ats_calls[0]["channel"] == "gupy"
    assert "/confirmar tok-ats" in telegram.sent[-1]["text"]
    assert handler._pending[GROUP_ID].kind == "ats"

    handler.handle_update(make_update("/confirmar tok-ats", message_id=11))
    assert client.submit_ats_calls == ["tok-ats"]
    assert client.submit_calls == []
    assert "Candidatura enviada" in telegram.sent[-1]["text"]


def test_easy_apply_failure_falls_back_to_ats_automatically(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/9/",
        title="Vaga Easy",
        company="Empresa",
        easy_apply=True,
    )
    client = AtsFakeClient(
        cards=[card],
        prepare_error=PersonalOpsError(
            "conflict", 409, reason="no_easy_apply"
        ),
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(make_update("aplica 1"))

    assert len(client.prepare_calls) == 1
    assert len(client.prepare_ats_calls) == 1
    assert client.prepare_ats_calls[0]["channel"] == "external_ats"
    assert "/confirmar tok-ats" in telegram.sent[-1]["text"]
    assert handler._pending[GROUP_ID].kind == "ats"


def test_ats_not_found_asks_decision_and_tenta_ats_retries(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/9/",
        title="Vaga ATS",
        company="Empresa",
        channel="external_ats",
    )
    client = AtsFakeClient(
        cards=[card],
        ats_errors=[
            PersonalOpsError(
                "conflict", 409, reason="external_apply_not_found"
            )
        ],
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(make_update("aplica 1"))
    decision = telegram.sent[-1]["text"]
    assert "nenhuma abriu" in decision.lower()
    assert "tenta ats" in decision

    handler.handle_update(make_update("tenta ats", message_id=11))
    assert len(client.prepare_ats_calls) == 2
    assert "/confirmar tok-ats" in telegram.sent[-1]["text"]


def test_direct_form_url_is_prepared_with_ats(tmp_path):
    client = AtsFakeClient()
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(make_update("https://boards.greenhouse.io/acme/jobs/1"))

    assert len(client.prepare_ats_calls) == 1
    assert (
        client.prepare_ats_calls[0]["job_url"]
        == "https://boards.greenhouse.io/acme/jobs/1"
    )
    assert "/confirmar tok-ats" in telegram.sent[-1]["text"]


def test_ats_captcha_asks_operator_to_verify_and_continuar_retries(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/9/",
        title="Vaga ATS",
        company="Empresa",
        channel="external_ats",
    )
    client = AtsFakeClient(
        cards=[card],
        ats_errors=[
            PersonalOpsError("conflict", 409, reason="captcha")
        ],
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(make_update("aplica 1"))
    text = telegram.sent[-1]["text"]
    assert "Review rápido" in text
    assert "CAPTCHA detectado" in text
    assert "Verify you are human" in text
    assert "continuar" in text
    assert len(client.prepare_ats_calls) == 1

    handler.handle_update(make_update("continuar", message_id=11))
    assert len(client.prepare_ats_calls) == 2
    assert "/confirmar tok-ats" in telegram.sent[-1]["text"]


def test_auto_submit_sends_without_confirmar_or_token(tmp_path):
    client = FakePersonalClient(
        cards=make_cards(1), prepared=prepare_ready("tok-auto")
    )
    handler, telegram, _, _, _ = build_handler(
        tmp_path, personal_client=client, auto_submit=True
    )

    handler.handle_update(make_update("aplica 1"))

    assert client.submit_calls == ["tok-auto"]
    texts = "\n".join(item["text"] for item in telegram.sent)
    assert "Review rápido" in texts
    assert "Enviando automaticamente" in texts
    assert "Candidatura enviada" in texts
    assert "/confirmar" not in texts
    assert "tok-auto" not in texts
    assert handler._pending == {}


def test_password_or_login_asks_operator_without_guessing(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/9/",
        title="Vaga ATS",
        company="Empresa",
        channel="external_ats",
    )
    client = AtsFakeClient(
        cards=[card],
        ats_errors=[
            PersonalOpsError("conflict", 409, reason="login")
        ],
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(make_update("aplica 1"))
    text = telegram.sent[-1]["text"]
    assert "Review rápido" in text
    assert "login/senha" in text
    assert "não vou adivinhar" in text
    assert len(client.prepare_ats_calls) == 1


def test_next_after_auto_submit_prepares_the_following_card(tmp_path):
    cards = make_cards(3)
    client = FakePersonalClient(cards=cards, prepared=prepare_ready("tok-next"))
    handler, telegram, _, _, _ = build_handler(
        tmp_path, personal_client=client, auto_submit=True
    )
    handler._last_jobs[GROUP_ID] = tuple(cards)

    handler.handle_update(make_update("aplica 1"))
    assert client.prepare_calls == [cards[0].url]
    assert client.submit_calls == ["tok-next"]

    handler.handle_update(
        make_update("deu certo já parta pra próxima", message_id=11)
    )
    assert client.prepare_calls == [cards[0].url, cards[1].url]
    assert "Candidatura enviada" in telegram.sent[-1]["text"]


def test_next_skips_failed_card(tmp_path):
    cards = make_cards(2)
    client = FakePersonalClient(
        cards=cards,
        prepare_error=PersonalOpsError(
            "conflict", 409, reason="captcha"
        ),
    )
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._last_jobs[GROUP_ID] = tuple(cards)

    handler.handle_update(make_update("aplica 1"))
    assert GROUP_ID in handler._failed_cards

    handler.handle_update(make_update("próxima", message_id=11))
    assert client.prepare_calls == [cards[0].url, cards[1].url]


def test_search_includes_recent_publications_when_requested(tmp_path):
    cards = make_cards(1)
    posts = [
        JobCard(
            title="Python backend remote LATAM",
            company="Acme",
            url="https://www.linkedin.com/posts/acme_python",
            channel="web_post",
        )
    ]
    client = FakePersonalClient(cards=cards, posts=posts)
    handler, telegram, _, _, _ = build_handler(tmp_path, personal_client=client)

    handler.handle_update(
        make_update("busca 5 vagas python backend e publicações recentes")
    )

    texts = "\n".join(item["text"] for item in telegram.sent)
    assert "Publicações recentes" in texts
    assert "linkedin.com/posts/acme_python" in texts
    assert client.posts_calls


def test_posts_query_prefers_durable_role_intent_over_noisy_text(tmp_path):
    client = FakePersonalClient(
        cards=make_cards(1),
        posts=[
            JobCard(
                title="Python backend remote LATAM",
                company="Acme",
                url="https://www.linkedin.com/posts/acme_python",
                channel="web_post",
            )
        ],
    )
    handler, _, _, _, _ = build_handler(tmp_path, personal_client=client)
    handler._memory = MemoryStore(str(tmp_path / "memory.db"))
    handler._memory.remember(
        GROUP_ID, "fact", "job_intent", "python backend ai remote latam"
    )

    handler.handle_update(
        make_update(
            "continue procurando vagas no linkedin, aba publicações, "
            "pesquisar python backend ai remote latam e filtrar pelas mais recentes"
        )
    )

    assert client.posts_calls
    assert client.posts_calls[0]["query"] == "python backend ai remote latam"
