"""Free-form LinkedIn opportunity inbox, applied filter and digest tests."""

from __future__ import annotations

from handlers import BotHandler
from memory import MemoryStore
from opportunities import OpportunityStore
from personal_client import JobCard, PersonalOpsError, PreparedApplication
from profile import ProfileStore
from store import HistoryStore

from .helpers import FakeLLM, FakeOps, FakeTelegram, GROUP_ID, make_config, make_update


def make_cards():
    return [
        JobCard(
            url="https://www.linkedin.com/jobs/view/1/",
            title="Python Backend",
            company="Acme",
            channel="linkedin_easy_apply",
            easy_apply=True,
        ),
        JobCard(
            url="https://www.linkedin.com/jobs/view/2/",
            title="AI Engineer",
            company="Beta",
            channel="external_ats",
        ),
    ]


class FakePersonalClient:
    def __init__(self, cards=None, prepared=None):
        self.cards = list(cards or [])
        self.prepared = prepared or PreparedApplication(
            status="preview_ready",
            confirmation_required=True,
            confirmation_token="tok-freeform",
        )
        self.search_calls = []
        self.prepare_calls = []

    def search(self, query="", limit=None, **kwargs):
        self.search_calls.append({"query": query, "limit": limit, **kwargs})
        return list(self.cards)

    def prepare(self, job_url, *, profile=None, answers=None):
        self.prepare_calls.append(job_url)
        return self.prepared


def build_handler(
    tmp_path,
    client,
    *,
    digest=False,
    auto_submit=False,
    autopilot=False,
    autopilot_limit=3,
):
    cfg = make_config(
        db_path=str(tmp_path / "bot.db"),
        personal_ops_enabled=True,
        personal_ops_linkedin_enabled=True,
        personal_ops_auto_submit=auto_submit,
        personal_ops_digest_enabled=digest,
        personal_ops_digest_interval_seconds=1800,
        personal_ops_digest_limit=5,
        personal_ops_autopilot_enabled=autopilot,
        personal_ops_autopilot_interval_seconds=300,
        personal_ops_autopilot_limit=autopilot_limit,
        accept_plain=True,
        memory_enabled=True,
    )
    store = HistoryStore(cfg.db_path, max_messages=20, ttl_seconds=3600)
    memory = MemoryStore(cfg.db_path)
    profile = ProfileStore(cfg.db_path)
    opportunities = OpportunityStore(cfg.db_path)
    telegram = FakeTelegram()
    handler = BotHandler(
        config=cfg,
        telegram=telegram,
        llm=FakeLLM(),
        store=store,
        ops=FakeOps(),
        bot_username="Assistant",
        knowledge="fatos de teste",
        memory=memory,
        profile=profile,
        opportunities=opportunities,
        personal_client=client,
    )
    return handler, telegram, opportunities, profile


def test_lead_message_ingests_jobs_and_posts_without_asking(tmp_path):
    client = FakePersonalClient()
    handler, telegram, opportunities, _ = build_handler(tmp_path, client)

    handler.handle_update(
        make_update(
            "Ei, essas oportunidades aqui: "
            "https://www.linkedin.com/jobs/view/1/ "
            "https://www.linkedin.com/jobs/view/2/?trk=abc "
            "https://www.linkedin.com/posts/acme_python"
        )
    )

    text = telegram.sent[-1]["text"]
    assert "2 oportunidade" in text
    assert "2 nova" in text
    assert "1 publicação" in text
    assert opportunities.status("https://www.linkedin.com/jobs/view/1/") == "new"
    assert opportunities.status("https://www.linkedin.com/jobs/view/2/") == "new"
    assert opportunities.status("https://www.linkedin.com/posts/acme_python") == "seen"
    assert client.prepare_calls == []

    # Repeating the same links dedupes them.
    handler.handle_update(make_update("olha essas vagas: https://www.linkedin.com/jobs/view/1/", message_id=11))
    assert "0 nova" in telegram.sent[-1]["text"]


def test_lead_with_apply_intent_prepares_first_job_but_not_post(tmp_path):
    client = FakePersonalClient(cards=make_cards())
    handler, telegram, _, _ = build_handler(tmp_path, client)

    handler.handle_update(
        make_update(
            "olha essas oportunidades e aplica: "
            "https://www.linkedin.com/jobs/view/9/"
        )
    )

    assert client.prepare_calls == ["https://www.linkedin.com/jobs/view/9/"]


def test_aplica_1_after_operator_lead_prepares_the_first_link(tmp_path):
    client = FakePersonalClient()
    handler, telegram, _, _ = build_handler(tmp_path, client)

    handler.handle_update(
        make_update(
            "Ei, essas oportunidades aqui: "
            "https://www.linkedin.com/jobs/view/31/ "
            "https://www.linkedin.com/jobs/view/32/"
        )
    )
    handler.handle_update(make_update("aplica 1", message_id=31))

    assert client.prepare_calls == ["https://www.linkedin.com/jobs/view/31/"]


def test_preenche_o_form_uses_the_tab_already_open(tmp_path):
    class CurrentPageClient(FakePersonalClient):
        def current_page(self):
            return {
                "url": "https://www.linkedin.com/jobs/view/77/?trk=x",
                "title": "Vaga aberta",
            }

    client = CurrentPageClient(cards=[])
    handler, telegram, _, _ = build_handler(tmp_path, client)

    handler.handle_update(make_update("preenche o form pra mim"))

    assert client.prepare_calls == [
        "https://www.linkedin.com/jobs/view/77/?trk=x"
    ]
    assert any("preencher o máximo" in item["text"] for item in telegram.sent)


def test_preenche_o_form_opens_the_job_and_asks_nothing_else(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/41/",
        title="Python Backend",
        channel="linkedin_easy_apply",
        easy_apply=True,
    )
    client = FakePersonalClient(cards=[card])
    handler, telegram, _, _ = build_handler(tmp_path, client)

    handler.handle_update(make_update("só preenche o form pra mim"))

    assert client.prepare_calls == [card.url]
    assert any("preencher o máximo" in item["text"] for item in telegram.sent)


def test_post_only_lead_never_prepares(tmp_path):
    client = FakePersonalClient()
    handler, telegram, _, _ = build_handler(tmp_path, client)

    handler.handle_update(
        make_update(
            "essas publicações: https://www.linkedin.com/posts/acme_python"
        )
    )

    assert client.prepare_calls == []
    assert "não vou aplicar em posts" in telegram.sent[-1]["text"]


def test_ja_apliquei_marks_url_applied_and_filters_next(tmp_path):
    cards = make_cards()
    client = FakePersonalClient(cards=cards)
    handler, telegram, opportunities, _ = build_handler(tmp_path, client)

    handler.handle_update(
        make_update(
            "já apliquei nessa https://www.linkedin.com/jobs/view/1/"
        )
    )

    assert opportunities.status("https://www.linkedin.com/jobs/view/1/") == "applied"
    assert "Anotei como aplicada" in telegram.sent[-1]["text"]
    assert handler._select_jobs(("next",), cards)[0].title == "AI Engineer"


def test_digest_sends_only_new_and_marks_seen(tmp_path):
    cards = make_cards()
    client = FakePersonalClient(cards=cards)
    handler, telegram, opportunities, _ = build_handler(
        tmp_path, client, digest=True
    )
    handler._memory.remember(
        GROUP_ID, "fact", "job_intent", "python backend ai remote latam"
    )
    opportunities.mark_applied(cards[0].url)

    assert handler.maybe_run_digest() is True
    text = telegram.sent[-1]["text"]
    assert "oportunidades novas" in text
    assert "AI Engineer" in text
    assert "Python Backend" not in text
    assert opportunities.status(cards[1].url) == "seen"

    # Within the interval and after seen, no duplicate send.
    sent = len(telegram.sent)
    handler._last_digest_at = 0.0
    assert handler.maybe_run_digest() is False
    assert len(telegram.sent) == sent


def test_autonomous_mode_asks_unknown_question_instead_of_skipping(tmp_path):
    class UnknownQuestionClient(FakePersonalClient):
        def prepare(self, job_url, *, profile=None, answers=None):
            self.prepare_calls.append(job_url)
            raise PersonalOpsError(
                "conflict",
                409,
                reason="unknown_required_question",
                unknown_fields=("How many years of Python experience?",),
            )

    client = UnknownQuestionClient(cards=make_cards()[:1])
    handler, telegram, _, _ = build_handler(
        tmp_path, client, auto_submit=True
    )

    handler.handle_update(make_update("aplica 1"))

    replies = "\n".join(item["text"] for item in telegram.sent)
    assert "How many years of Python experience?" in replies
    assert "Pergunta 1/1" in replies
    assert GROUP_ID in handler._pending_questions
    assert handler._pending == {}


def test_prepare_refuses_an_already_applied_card(tmp_path):
    cards = make_cards()
    client = FakePersonalClient(cards=cards)
    handler, telegram, opportunities, _ = build_handler(tmp_path, client)
    opportunities.mark_applied(cards[0].url)

    prepared = handler._prepare_card(cards[0], make_update("aplica 1"))

    assert prepared is False
    assert client.prepare_calls == []
    assert "já foi aplicada" in telegram.sent[-1]["text"]


def test_aplica_1_after_digest_prepares_the_listed_card(tmp_path):
    cards = make_cards()
    client = FakePersonalClient(cards=cards)
    handler, telegram, _, _ = build_handler(tmp_path, client, digest=True)

    assert handler.maybe_run_digest() is True
    handler.handle_update(make_update("aplica 1", message_id=21))

    assert client.prepare_calls == [cards[0].url]


def test_meus_dados_alias_returns_masked_profile_status(tmp_path):
    client = FakePersonalClient()
    handler, telegram, _, profile = build_handler(tmp_path, client)
    profile.set("email", "test" + "@" + "example.test")

    handler.handle_update(make_update("meus dados"))

    text = telegram.sent[-1]["text"]
    assert "Perfil do operador" in text
    assert "***@" in text
    assert "test" + "@" + "example.test" not in text
