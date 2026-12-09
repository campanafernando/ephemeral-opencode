"""Offline tests for the pending-question -> operator answer -> retry flow."""

from __future__ import annotations

from handlers import BotHandler
from memory import MemoryStore
from personal_client import JobCard, PersonalOpsError, PreparedApplication
from profile import ProfileStore
from store import HistoryStore

from .helpers import FakeLLM, FakeOps, FakeTelegram, GROUP_ID, make_config, make_update

Q1 = (
    "Have you built and deployed n8n workflows involving APIs, webhooks, "
    "conditional logic, and error handling?"
)
Q2 = (
    "Have you developed AI agents that use Claude, OpenAI, or other LLM APIs "
    "to perform multi-step tasks?"
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_cards() -> list[JobCard]:
    return [
        JobCard(
            url=f"https://www.linkedin.com/jobs/view/{index}/",
            title=f"Vaga {index}",
            company=f"Empresa {index}",
            location="Remoto",
            remote=True,
            easy_apply=True,
        )
        for index in range(1, 3)
    ]


def preview(token: str = "tok-pending") -> PreparedApplication:
    return PreparedApplication(
        status="preview_ready",
        job_url="https://www.linkedin.com/jobs/view/1/",
        title="Vaga 1",
        company="Empresa 1",
        selected_resume="CV EN.pdf",
        filled_fields=("email",),
        unknown_fields=(),
        confirmation_required=True,
        confirmation_token=token,
    )


class PendingFakeClient:
    """First prepare asks questions; later prepares record answers and preview."""

    def __init__(self, questions=(Q1, Q2), *, second_questions=(), preview_token="tok-pending"):
        self.questions = tuple(questions)
        self.second_questions = tuple(second_questions)
        self.preview_token = preview_token
        self.search_calls: list[dict[str, object]] = []
        self.prepare_calls: list[tuple[str, object]] = []
        self.submit_calls: list[str] = []
        self.answers_seen: list[object] = []

    def search(self, query: str = "", limit=None, **kwargs):
        self.search_calls.append({"query": query, "limit": limit, **kwargs})
        days = int(kwargs.get("posted_within_days") or 0)
        if days == 30:
            return make_cards()
        if days == 7:
            return []
        return make_cards()

    def prepare(self, job_url, *, profile=None, answers=None):
        self.prepare_calls.append((job_url, answers))
        self.answers_seen.append(answers)
        call = len(self.prepare_calls)
        if call == 1 and self.questions:
            raise PersonalOpsError(
                "conflict",
                409,
                reason="unknown_required_question",
                unknown_fields=self.questions,
            )
        if call == 2 and self.second_questions:
            raise PersonalOpsError(
                "conflict",
                409,
                reason="unknown_required_question",
                unknown_fields=self.second_questions,
            )
        return preview(self.preview_token)

    def submit(self, token):
        self.submit_calls.append(token)
        raise AssertionError("pending flow must never submit")


def build_handler(tmp_path, client):
    cfg = make_config(
        db_path=str(tmp_path / "bot.db"),
        personal_ops_enabled=True,
        personal_ops_linkedin_enabled=True,
        accept_plain=True,
        memory_enabled=True,
    )
    store = HistoryStore(cfg.db_path, max_messages=20, ttl_seconds=3600)
    memory = MemoryStore(cfg.db_path)
    profile = ProfileStore(cfg.db_path)
    telegram = FakeTelegram()
    llm = FakeLLM()
    handler = BotHandler(
        config=cfg,
        telegram=telegram,
        llm=llm,
        store=store,
        ops=FakeOps(),
        bot_username="Assistant",
        knowledge="fatos de teste",
        memory=memory,
        profile=profile,
        personal_client=client,
        clock=Clock(),
    )
    return handler, telegram, llm, memory


def test_two_questions_are_asked_and_retried_with_both_answers(tmp_path):
    client = PendingFakeClient()
    handler, telegram, llm, memory = build_handler(tmp_path, client)
    handler._last_jobs[GROUP_ID] = tuple(make_cards())

    handler.handle_update(make_update("aplica 1"))
    assert "Pergunta 1/2" in telegram.sent[-1]["text"]
    assert Q1 in telegram.sent[-1]["text"]
    assert "Sim / Não" in telegram.sent[-1]["text"]
    assert GROUP_ID in handler._pending_questions

    handler.handle_update(make_update("Yes", message_id=11))
    assert "Pergunta 2/2" in telegram.sent[-1]["text"]
    assert Q2 in telegram.sent[-1]["text"]

    handler.handle_update(make_update("sim", message_id=12))
    urls = [url for url, _ in client.prepare_calls]
    assert urls == [
        "https://www.linkedin.com/jobs/view/1/",
        "https://www.linkedin.com/jobs/view/1/",
    ]
    answers = client.answers_seen[-1]
    assert answers is not None
    assert "Yes" in answers.values()
    assert len(answers) >= 2
    assert "/confirmar tok-pending" in telegram.sent[-1]["text"]
    assert handler._pending_questions == {}
    assert client.submit_calls == []
    assert llm.calls == []

    facts = memory.list(GROUP_ID, limit=20)
    values = {item.value for item in facts}
    assert "Yes" in values
    assert all("pending_question" in item.tags for item in facts)


def test_free_text_then_remaining_question_continues(tmp_path):
    client = PendingFakeClient(
        questions=("How many years of Python experience do you have?",),
        second_questions=("Do you require visa sponsorship?",),
    )
    handler, telegram, _, _ = build_handler(tmp_path, client)
    handler._last_jobs[GROUP_ID] = tuple(make_cards())

    handler.handle_update(make_update("aplica 1"))
    assert "How many years of Python experience" in telegram.sent[-1]["text"]
    assert "Responda com o texto" in telegram.sent[-1]["text"]

    handler.handle_update(make_update("9", message_id=11))
    assert "Pergunta 1/1" in telegram.sent[-1]["text"]
    assert "Do you require visa sponsorship?" in telegram.sent[-1]["text"]

    handler.handle_update(make_update("No", message_id=12))
    assert len(client.prepare_calls) == 3
    answers = client.answers_seen[-1]
    assert "9" in answers.values()
    assert "No" in answers.values()
    assert "/confirmar tok-pending" in telegram.sent[-1]["text"]


def test_ambiguous_yes_no_answer_does_not_retry_or_invent(tmp_path):
    client = PendingFakeClient(questions=(Q2,))
    handler, telegram, _, _ = build_handler(tmp_path, client)
    handler._last_jobs[GROUP_ID] = tuple(make_cards())

    handler.handle_update(make_update("aplica 1"))
    assert len(client.prepare_calls) == 1

    handler.handle_update(make_update("talvez", message_id=11))
    assert len(client.prepare_calls) == 1
    assert "Não entendi essa resposta" in telegram.sent[-1]["text"]
    assert GROUP_ID in handler._pending_questions


def test_cancel_clears_pending_without_retry(tmp_path):
    client = PendingFakeClient(questions=(Q1,))
    handler, telegram, _, _ = build_handler(tmp_path, client)
    handler._last_jobs[GROUP_ID] = tuple(make_cards())

    handler.handle_update(make_update("aplica 1"))
    handler.handle_update(make_update("cancela", message_id=11))

    assert handler._pending_questions == {}
    assert len(client.prepare_calls) == 1
    assert "cancelei" in telegram.sent[-1]["text"].lower()


def test_monitor_tries_seven_days_then_falls_back_to_thirty(tmp_path):
    client = PendingFakeClient()
    handler, telegram, _, _ = build_handler(tmp_path, client)

    handler.handle_update(make_update("monitora vagas"))

    days = [call.get("posted_within_days") for call in client.search_calls]
    assert days == [7, 30]
    assert any("30 dias" in item["text"] for item in telegram.sent)
    assert "Vagas encontradas" in telegram.sent[-1]["text"]


def test_monitor_non_empty_seven_day_window_skips_fallback(tmp_path):
    class SevenDayClient(PendingFakeClient):
        def search(self, query: str = "", limit=None, **kwargs):
            self.search_calls.append({"query": query, "limit": limit, **kwargs})
            return make_cards()

    client = SevenDayClient()
    handler, _, _, _ = build_handler(tmp_path, client)

    handler.handle_update(make_update("monitora vagas"))

    days = [call.get("posted_within_days") for call in client.search_calls]
    assert days == [7]


class AtsProfileFakeClient(PendingFakeClient):
    def __init__(self):
        super().__init__(questions=())
        self.prepare_ats_calls: list[dict] = []
        self.submit_ats_calls: list[str] = []

    def prepare_ats(self, job_url, *, channel="", profile=None, cv_ref=""):
        self.prepare_ats_calls.append(
            {"job_url": job_url, "channel": channel, "profile": dict(profile or {})}
        )
        if len(self.prepare_ats_calls) == 1:
            raise PersonalOpsError(
                "conflict",
                409,
                reason="missing_profile_value",
                unknown_fields=("Full name", "Email", "Phone"),
            )
        return PreparedApplication(
            status="preview_ready",
            channel="gupy",
            job_url=job_url,
            filled_fields=("full_name", "email", "phone"),
            confirmation_required=True,
            confirmation_token="tok-ats-profile",
        )

    def submit_ats(self, token):
        self.submit_ats_calls.append(token)
        return SubmitResult(status="submitted", submitted=True)


def test_ats_missing_core_fields_are_asked_and_retried_with_canonical_keys(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/9/",
        title="Vaga Gupy",
        company="Empresa",
        channel="gupy",
    )
    client = AtsProfileFakeClient()
    handler, telegram, _, memory = build_handler(tmp_path, client)
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(make_update("aplica 1"))
    assert "Pergunta 1/3: Full name" in telegram.sent[-1]["text"]

    handler.handle_update(make_update("Test Candidate", message_id=11))
    assert handler._profile.get("full_name") == "Test Candidate"
    assert "Pergunta 2/3: Email" in telegram.sent[-1]["text"]
    handler.handle_update(make_update("test@example.test", message_id=12))
    assert handler._profile.get("email") == "test@example.test"
    assert "Pergunta 3/3: Phone" in telegram.sent[-1]["text"]
    handler.handle_update(make_update("+10000000000", message_id=13))
    assert handler._profile.get("phone") == "+10000000000"

    assert len(client.prepare_ats_calls) == 2
    profile = client.prepare_ats_calls[-1]["profile"]
    assert profile["full_name"] == "Test Candidate"
    assert profile["email"] == "test@example.test"
    assert profile["phone"] == "+10000000000"
    assert "/confirmar tok-ats-profile" in telegram.sent[-1]["text"]
    assert handler._pending[GROUP_ID].kind == "ats"
    assert client.submit_calls == []
    assert client.submit_ats_calls == []
    # The memory store intentionally rejects e-mail/phone PII; the current
    # application still receives them via the in-flight flow answers.
    values = {item.value for item in memory.list(GROUP_ID, limit=20)}
    assert "Test Candidate" in values
    assert "test@example.test" not in values


class AtsCaptchaThenPreviewClient(AtsProfileFakeClient):
    def prepare_ats(self, job_url, *, channel="", profile=None, cv_ref=""):
        self.prepare_ats_calls.append(
            {"job_url": job_url, "channel": channel, "profile": dict(profile or {})}
        )
        call = len(self.prepare_ats_calls)
        if call == 1:
            raise PersonalOpsError(
                "conflict",
                409,
                reason="missing_profile_value",
                unknown_fields=("Full name", "Email"),
            )
        if call == 2:
            raise PersonalOpsError("conflict", 409, reason="captcha")
        return PreparedApplication(
            status="preview_ready",
            channel="gupy",
            job_url=job_url,
            confirmation_required=True,
            confirmation_token="tok-after-captcha",
        )


def test_continuar_after_captcha_keeps_collected_profile_answers(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/9/",
        title="Vaga Gupy",
        company="Empresa",
        channel="gupy",
    )
    client = AtsCaptchaThenPreviewClient()
    handler, telegram, _, _ = build_handler(tmp_path, client)
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(make_update("aplica 1"))
    handler.handle_update(make_update("Test Candidate", message_id=11))
    handler.handle_update(make_update("test@example.test", message_id=12))
    assert "CAPTCHA detectado" in telegram.sent[-1]["text"]

    handler.handle_update(make_update("continuar", message_id=13))
    assert len(client.prepare_ats_calls) == 3
    profile = client.prepare_ats_calls[-1]["profile"]
    assert profile["full_name"] == "Test Candidate"
    assert profile["email"] == "test@example.test"
    assert "/confirmar tok-after-captcha" in telegram.sent[-1]["text"]


class ProfileAtsClient(PendingFakeClient):
    def __init__(self):
        super().__init__(questions=())
        self.prepare_ats_calls: list[dict] = []

    def prepare_ats(self, job_url, *, channel="", profile=None, cv_ref=""):
        self.prepare_ats_calls.append(
            {"job_url": job_url, "channel": channel, "profile": dict(profile or {})}
        )
        return PreparedApplication(
            status="preview_ready",
            channel="gupy",
            job_url=job_url,
            confirmation_required=True,
            confirmation_token="tok-ats",
        )


def test_ats_uses_durable_profile_and_does_not_ask_again(tmp_path):
    card = JobCard(
        url="https://www.linkedin.com/jobs/view/9/",
        title="Vaga Gupy",
        company="Empresa",
        channel="gupy",
    )
    client = ProfileAtsClient()
    handler, telegram, _, _ = build_handler(tmp_path, client)
    handler._profile.set_many(
        {
            "full_name": "Test Candidate",
            "email": "test" + "@" + "example.test",
            "phone": "+10000000000",
            "linkedin": "https://www.linkedin.com/in/test",
        }
    )
    handler._last_jobs[GROUP_ID] = (card,)

    handler.handle_update(make_update("aplica 1"))

    assert client.prepare_ats_calls
    profile = client.prepare_ats_calls[0]["profile"]
    assert profile["full_name"] == "Test Candidate"
    assert profile["email"] == "test" + "@" + "example.test"
    assert not any("Pergunta " in item["text"] for item in telegram.sent)
    assert "/confirmar tok-ats" in telegram.sent[-1]["text"]


def test_profile_command_sets_status_masks_and_resets(tmp_path):
    client = ProfileAtsClient()
    handler, telegram, _, _ = build_handler(tmp_path, client)

    handler.handle_update(make_update("/profile set email = test@example.test"))
    assert handler._profile.get("email") == "test@example.test"

    handler.handle_update(make_update("/profile", message_id=11))
    text = telegram.sent[-1]["text"]
    assert "email" in text
    assert "***@" in text
    assert "test@example.test" not in text

    handler.handle_update(make_update("/profile reset", message_id=12))
    assert handler._profile.get_all() == {}
