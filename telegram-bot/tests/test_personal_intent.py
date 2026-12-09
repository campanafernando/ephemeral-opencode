from __future__ import annotations

import pytest

from personal_intent import (
    APPLY_SCOPE_QUESTION,
    APPROVE_QUESTION,
    BROWSER_MESSAGE_QUESTION,
    DENY_QUESTION,
    UNKNOWN_QUESTION,
    UNLIMITED_QUESTION,
    PersonalIntent,
    detect_action,
    detect_budget_mode,
    detect_provider,
    detect_targets,
    parse_intent,
)


def test_dataclass_defaults_are_safe() -> None:
    intent = PersonalIntent()
    assert intent.action == "unknown"
    assert intent.provider == ""
    assert intent.targets == ()
    assert intent.budget_mode == "none"
    assert intent.confidence == 0.0
    assert intent.needs_clarification is False
    assert intent.question == ""


def test_apply_everything_that_makes_sense_today() -> None:
    intent = parse_intent("aplica em tudo que fizer sentido hoje")
    assert intent.action == "apply"
    assert intent.provider == "linkedin"
    assert intent.targets == ("all",)
    assert intent.target_scope == "all"
    assert intent.budget_mode == "operator/day"
    assert intent.needs_clarification is False
    assert intent.question == ""
    assert intent.confidence >= 0.9


def test_apply_all_day_sets_operator_budget_and_all_target() -> None:
    intent = parse_intent("quero que você aplique o dia todo")
    assert intent.action == "apply"
    assert intent.provider == "linkedin"
    assert intent.targets == ("all",)
    assert intent.budget_mode == "operator/day"
    assert intent.needs_clarification is False


def test_single_deictic_target_means_apply_one() -> None:
    intent = parse_intent("só nessa")
    assert intent.action == "apply"
    assert intent.provider == "linkedin"
    assert intent.targets == ("this",)
    assert intent.target_scope == "single"
    assert intent.budget_mode == "one"
    assert intent.needs_clarification is False


def test_pause_linkedin() -> None:
    intent = parse_intent("pausa o LinkedIn")
    assert intent.action == "pause"
    assert intent.provider == "linkedin"
    assert intent.targets == ()
    assert intent.budget_mode == "none"
    assert intent.needs_clarification is False
    assert intent.confidence >= 0.7


def test_check_jobs_is_monitor_without_clarification() -> None:
    intent = parse_intent("checa vagas")
    assert intent.action == "monitor"
    assert intent.provider == "linkedin"
    assert intent.targets == ()
    assert intent.budget_mode == "none"
    assert intent.needs_clarification is False


def test_message_recruiter_is_browser_and_asks_for_details() -> None:
    intent = parse_intent("manda mensagem pro recruiter")
    assert intent.action == "browser"
    assert intent.provider == "linkedin"
    assert intent.targets == ()
    assert intent.needs_clarification is True
    assert intent.question == BROWSER_MESSAGE_QUESTION
    assert "recrutador" in intent.question
    assert "mensagem" in intent.question
    assert intent.confidence <= 0.7


def test_explicit_list_targets() -> None:
    intent = parse_intent("aplica 2 e 4")
    assert intent.action == "apply"
    assert intent.targets == ("2", "4")
    assert intent.target_scope == "list"
    assert intent.budget_mode == "few"
    assert intent.needs_clarification is False


def test_top_n_targets() -> None:
    intent = parse_intent("as 3 melhores")
    assert intent.action == "apply"  # inferred from the bare target
    assert intent.targets == ("top:3",)
    assert intent.target_scope == "list"
    assert intent.budget_mode == "few"
    assert intent.needs_clarification is False


def test_all_target_and_many_budget() -> None:
    intent = parse_intent("aplica em todas")
    assert intent.targets == ("all",)
    assert intent.budget_mode == "many"
    assert intent.needs_clarification is False


def test_english_apply_all_today() -> None:
    intent = parse_intent("apply to all jobs today")
    assert intent.action == "apply"
    assert intent.provider == "linkedin"
    assert intent.targets == ("all",)
    assert intent.budget_mode == "operator/day"
    assert intent.needs_clarification is False


def test_english_parity_for_pause_and_top_targets() -> None:
    pt = parse_intent("pausa o LinkedIn")
    en = parse_intent("pause linkedin")
    assert (pt.action, pt.provider, pt.targets) == (en.action, en.provider, en.targets)

    pt_top = parse_intent("as 3 melhores")
    en_top = parse_intent("the 3 best")
    assert (pt_top.action, pt_top.targets, pt_top.budget_mode) == (
        en_top.action,
        en_top.targets,
        en_top.budget_mode,
    )


def test_english_only_this_matches_single_target() -> None:
    pt = parse_intent("só nessa")
    en = parse_intent("only this")
    assert (pt.action, pt.targets, pt.budget_mode) == (
        en.action,
        en.targets,
        en.budget_mode,
    )


def test_apply_without_target_asks_scope_question() -> None:
    intent = parse_intent("aplica")
    assert intent.action == "apply"
    assert intent.targets == ()
    assert intent.needs_clarification is True
    assert intent.question == APPLY_SCOPE_QUESTION
    assert intent.budget_mode == "none"


def test_apply_to_jobs_without_selector_does_not_invent_all() -> None:
    intent = parse_intent("aplica nas vagas")
    assert intent.action == "apply"
    assert intent.targets == ()
    assert intent.needs_clarification is True
    assert intent.question == APPLY_SCOPE_QUESTION


def test_unlimited_request_requires_confirmation() -> None:
    intent = parse_intent("aplica sem limite")
    assert intent.action == "apply"
    assert intent.targets == ("all",)
    assert intent.budget_mode == "unlimited_requested"
    assert intent.needs_clarification is True
    assert intent.question == UNLIMITED_QUESTION
    assert intent.confidence <= 0.7


def test_approve_without_target_asks_for_id() -> None:
    intent = parse_intent("approve")
    assert intent.action == "approve"
    assert intent.targets == ()
    assert intent.budget_mode == "none"
    assert intent.needs_clarification is True
    assert intent.question == APPROVE_QUESTION
    assert "id" in intent.question
    assert intent.confidence <= 0.7


def test_deny_negation_wins_over_approve() -> None:
    intent = parse_intent("não aprovo")
    assert intent.action == "deny"
    assert intent.needs_clarification is True
    assert intent.question == DENY_QUESTION


def test_approve_and_deny_with_explicit_number_have_no_question() -> None:
    approve = parse_intent("aprova o 12")
    assert approve.action == "approve"
    assert approve.targets == ("12",)
    assert approve.needs_clarification is False
    assert approve.question == ""

    deny = parse_intent("recusa o 7")
    assert deny.action == "deny"
    assert deny.targets == ("7",)
    assert deny.needs_clarification is False


def test_browser_open_has_no_clarification() -> None:
    intent = parse_intent("abre o navegador")
    assert intent.action == "browser"
    assert intent.provider == ""
    assert intent.targets == ()
    assert intent.needs_clarification is False


def test_resume_stop_and_status() -> None:
    assert parse_intent("retoma o linkedin").action == "resume"
    assert parse_intent("stop").action == "stop"
    status = parse_intent("status")
    assert status.action == "status"
    assert status.provider == ""
    assert status.needs_clarification is False


def test_unknown_and_empty_inputs() -> None:
    for text in ("conversa fiada", "", "   ", None):
        intent = parse_intent(text)
        assert intent.action == "unknown"
        assert intent.provider == ""
        assert intent.targets == ()
        assert intent.needs_clarification is True
        assert intent.question == UNKNOWN_QUESTION
        assert intent.confidence <= 0.1


def test_generic_provider_hint_is_supported() -> None:
    monitor = parse_intent("monitora o generic")
    assert monitor.action == "monitor"
    assert monitor.provider == "generic"
    assert monitor.needs_clarification is False

    apply = parse_intent("aplica no generic")
    assert apply.action == "apply"
    assert apply.provider == "generic"
    assert apply.needs_clarification is True


def test_all_actions_are_reachable() -> None:
    cases = {
        "aplica": "apply",
        "checa vagas": "monitor",
        "pausa": "pause",
        "retoma": "resume",
        "para tudo": "stop",
        "status": "status",
        "abre o navegador": "browser",
        "approve": "approve",
        "nega": "deny",
        "xyz sem sentido": "unknown",
    }
    for text, expected in cases.items():
        assert parse_intent(text).action == expected, text


def test_all_budget_modes_are_reachable() -> None:
    cases = {
        "aplica só nessa": "one",
        "aplica 2 e 4": "few",
        "aplica em todas": "many",
        "aplica hoje": "operator/day",
        "aplica sem limite": "unlimited_requested",
    }
    for text, expected in cases.items():
        assert parse_intent(text).budget_mode == expected, text


def test_all_target_scopes_are_reachable() -> None:
    assert parse_intent("aplica só nessa").target_scope == "single"
    assert parse_intent("aplica 2 e 4").target_scope == "list"
    assert parse_intent("aplica em todas").target_scope == "all"
    assert parse_intent("aplica").target_scope == "none"


def test_never_invents_ids_or_targets() -> None:
    for text in (
        "aplica em tudo que fizer sentido hoje",
        "só nessa",
        "checa vagas",
        "pausa o LinkedIn",
        "manda mensagem pro recruiter",
    ):
        intent = parse_intent(text)
        assert all(not any(char.isdigit() for char in target) for target in intent.targets)

    assert parse_intent("aplica 2 e 4").targets == ("2", "4")
    assert parse_intent("as 3 melhores").targets == ("top:3",)


def test_confidence_is_bounded_and_question_is_single() -> None:
    phrases = (
        "aplica em tudo que fizer sentido hoje",
        "quero que você aplique o dia todo",
        "só nessa",
        "pausa o LinkedIn",
        "checa vagas",
        "manda mensagem pro recruiter",
        "aplica 2 e 4",
        "as 3 melhores",
        "aplica em todas",
        "apply to all jobs today",
        "aplica sem limite",
        "approve",
        "nega",
        "abre o navegador",
        "status",
        "xyz sem sentido",
        "",
    )
    for text in phrases:
        intent = parse_intent(text)
        assert 0.0 <= intent.confidence <= 1.0
        assert intent.needs_clarification == bool(intent.question)
        if intent.question:
            assert intent.question.count("?") == 1
            assert "\n" not in intent.question


def test_helpers_are_deterministic_and_case_insensitive() -> None:
    assert detect_action("PAUSA O LINKEDIN") == "pause"
    assert detect_targets("APLICA 2 E 4") == ("2", "4")
    assert detect_budget_mode("APLICA HOJE", ("all",)) == "operator/day"
    assert detect_provider("LinkedIn", "apply") == "linkedin"
    assert detect_provider("navegador", "browser") == ""

    first = parse_intent("aplica em tudo que fizer sentido hoje")
    second = parse_intent("aplica em tudo que fizer sentido hoje")
    assert first == second


def test_as_dict_serializes_targets_as_list() -> None:
    data = parse_intent("aplica 2 e 4").as_dict()
    assert data["action"] == "apply"
    assert data["provider"] == "linkedin"
    assert data["targets"] == ["2", "4"]
    assert data["budget_mode"] == "few"
    assert data["needs_clarification"] is False
    assert data["question"] == ""
    assert isinstance(data["confidence"], float)
    assert data["query"] == ""
    assert data["limit"] is None


def test_search_intent_extracts_query_and_explicit_limit() -> None:
    intent = parse_intent("busca 5 vagas python django offshore")
    assert intent.action == "search"
    assert intent.query == "python django offshore"
    assert intent.limit == 5
    assert intent.needs_clarification is False
    assert intent.as_dict()["query"] == "python django offshore"
    assert intent.as_dict()["limit"] == 5


def test_search_without_query_or_count_is_safe() -> None:
    intent = parse_intent("busca vagas")
    assert intent.action == "search"
    assert intent.query == ""
    assert intent.limit is None


def test_search_does_not_capture_monitor_or_apply_verbs() -> None:
    monitor = parse_intent("monitora vagas")
    assert (monitor.action, monitor.query, monitor.limit) == ("monitor", "", None)

    check = parse_intent("checa vagas")
    assert (check.action, check.query, check.limit) == ("monitor", "", None)

    apply = parse_intent("aplica 1")
    assert (apply.action, apply.query, apply.limit) == ("apply", "", None)
    assert apply.targets == ("1",)



@pytest.mark.parametrize(
    ("text", "targets"),
    [
        ("só nessa", ("this",)),
        ("essa vaga", ("this",)),
        ("aplica 2 e 4", ("2", "4")),
        ("aplica 2, 4 e 9", ("2", "4", "9")),
        ("aplica em todas", ("all",)),
        ("aplica", ()),
    ],
)
def test_target_extraction_table(text: str, targets: tuple[str, ...]) -> None:
    assert parse_intent(text).targets == targets


def test_does_not_match_a_number_inside_a_larger_number() -> None:
    intent = parse_intent("aplica no job 2026")
    assert intent.targets == ()
    assert intent.needs_clarification is True


def test_search_query_strips_application_instructions_and_sources():
    text = (
        "busca pra mim 5 vagas python backend latam offshore no linkedin "
        "ou links relacionados e aplique os formulários conforme necessário "
        "e use meu cv"
    )

    intent = parse_intent(text)

    assert intent.action == "search"
    assert intent.query == "python backend latam offshore"
    assert intent.limit == 5
    assert intent.apply_requested is True


def test_search_correction_uses_previous_query_instead_of_sentence():
    text = (
        "Vc pesquisou direito as vagas no LinkedIn? você precisa abrir o "
        "browser e navegar pesquisando vagas e publicações. Obviamente vc vai "
        "ter resultados"
    )

    intent = parse_intent(text)

    assert intent.action == "search"
    assert intent.retry_search is True
    assert intent.query == ""


def test_search_query_keeps_location_when_not_an_instruction():
    intent = parse_intent("busca 3 vagas python django remoto latam")

    assert intent.action == "search"
    assert intent.query == "python django remoto latam"
    assert intent.limit == 3


@pytest.mark.parametrize(
    ("text", "query", "limit", "apply_requested"),
    [
        ("busca 5 vagas python backend latam offshore e aplique", "python backend latam offshore", 5, True),
        ("procura 10 vagas django remoto no linkedin", "django remoto", 10, False),
        ("pesquisa 3 vagas fastapi brasil e use meu cv", "fastapi brasil", 3, True),
        ("buscar 2 jobs react remote", "react remote", 2, False),
        ("encontra 4 vagas node latam e aplique os formulários", "node latam", 4, True),
        ("busca vagas python backend", "python backend", None, False),
        ("busca pra mim 1 vaga go remoto e use meu cv", "go remoto", 1, True),
        ("procura 7 vagas java offshore e aplique", "java offshore", 7, True),
    ],
)
def test_messy_search_variants_are_normalized(
    text, query, limit, apply_requested
):
    intent = parse_intent(text)

    assert intent.action == "search"
    assert intent.query == query
    assert intent.limit == limit
    assert intent.apply_requested is apply_requested


def test_years_of_experience_are_not_job_targets():
    intent = parse_intent(
        "SE CANDIDATE EU JÁ FALEI QUE EU TENHO 9 ANOS DE PYTHON E 6 DE SOFTWARE"
    )

    assert intent.action == "apply"
    assert intent.targets == ()


@pytest.mark.parametrize(
    "text",
    [
        "deu certo já parta pra próxima",
        "próxima",
        "parta pra próxima",
        "vai pra próxima",
        "segue",
        "next",
    ],
)
def test_next_phrase_applies_to_next_card(text):
    intent = parse_intent(text)

    assert intent.action == "apply"
    assert intent.targets == ("next",)
    assert intent.needs_clarification is False
