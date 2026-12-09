"""Command routing, allowlists, rate limiting and LLM orchestration."""

from __future__ import annotations

import hmac
import logging
import math
import re
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Optional, Sequence

import scope
from agent import AGENT_RULES, PersonalAgent
from config import Config
from llm import LLMAuthError, LLMError
from media import MediaError
from memory import extract_memory_candidates
from persona import build_persona_block, load_persona, resolve_persona_path
from personal_client import PersonalOpsError
from personal_intent import BUDGET_NONE, PersonalIntent, fold_text, parse_intent
from telegram import TelegramError

LOGGER = logging.getLogger("telegram_bot.handlers")

HELP_TEXT = """Assistant — bot do ephemeral-opencode.

Comandos:
/help — esta ajuda
/status — saúde dos serviços
/backup — último snapshot e workspace
/freelancer — projetos e bids no Freelancer
/ask <pergunta> — pergunta ao modelo
/id — chat, bot e sessão deste grupo (onboarding)

Você também pode mencionar o bot em uma mensagem.
Escopo: workspace, infra, carreira/vagas e dia a dia.
Consultas são read-only; execução exige aprovação explícita."""

RATE_TEXT = "Muitas mensagens em pouco tempo. Tente de novo em {seconds}s."
ASK_USAGE = "Use `/ask <pergunta>` ou mencione o bot com a pergunta."
LLM_AUTH_TEXT = (
    "O modelo recusou a credencial configurada (401/403). "
    "O operador precisa revisar `OPENCODE_API_KEY`."
)
LLM_RATE_TEXT = "O modelo está com limite de uso agora. Tente novamente em instantes."
LLM_TIMEOUT_TEXT = "Não consegui consultar o modelo agora (timeout/rede). Tente novamente."
LLM_EMPTY_TEXT = "O modelo não retornou uma resposta utilizável. Tente reformular a pergunta."
LLM_ERROR_TEXT = "Não consegui consultar o modelo agora. Tente novamente mais tarde."

_COMMAND_RE = re.compile(
    r"^/([A-Za-z0-9_]+)(?:@([A-Za-z0-9_]+))?(?:\s+([\s\S]*))?$"
)

# Personal-ops intent preview (read-only).  The flag defaults to off in
# ``Config`` so this code path is inert unless explicitly enabled.
PERSONAL_OPS_MIN_CONFIDENCE = 0.6
PERSONAL_OPS_ACTIONS = frozenset(
    {
        "apply",
        "search",
        "monitor",
        "pause",
        "resume",
        "stop",
        "status",
        "browser",
        "approve",
        "deny",
    }
)
_ACTION_LABELS = {
    "apply": "aplicar",
    "search": "buscar vagas",
    "monitor": "monitorar",
    "pause": "pausar",
    "resume": "retomar",
    "stop": "parar",
    "status": "ver o status",
    "browser": "abrir o navegador",
    "approve": "aprovar",
    "deny": "negar",
}
_BUDGET_LABELS = {
    "one": "uma vaga",
    "few": "poucas vagas",
    "many": "várias vagas",
    "operator/day": "o dia do operador",
    "unlimited_requested": "sem limite (a confirmar)",
}

# Live LinkedIn flow (flag-gated; the read-only preview above is unchanged
# whenever ``PERSONAL_OPS_LINKEDIN_ENABLED`` is off).
PERSONAL_OPS_CARDS = 5
PERSONAL_OPS_PENDING_TTL_SECONDS = 600
PENDING_QUESTION_TTL_SECONDS = 1800
_CONFIRM_TEXT_RE = re.compile(r"^confirmar(?:\s+(\S+))?\s*$", re.IGNORECASE)
CONFIRM_USAGE_TEXT = "Use `/confirmar <token>` com o token exibido na prévia."
NO_PENDING_TEXT = (
    "Não há candidatura preparada para confirmar. Use `aplica <vaga>` primeiro."
)
INVALID_TOKEN_TEXT = "Token inválido. Confira o token exibido na prévia."
EXPIRED_TOKEN_TEXT = (
    "Esse token expirou. Prepare a candidatura de novo com `aplica <vaga>`."
)
PERSONAL_OPS_UNAVAILABLE_TEXT = (
    "Não consegui falar com a integração do LinkedIn agora. Tente de novo em instantes."
)
PERSONAL_OPS_GENERIC_ERROR_TEXT = (
    "Não consegui concluir essa ação do LinkedIn agora. Nada foi enviado."
)
PERSONAL_OPS_NO_JOBS_TEXT = "Nenhuma vaga encontrada agora."
PERSONAL_OPS_NO_MATCH_TEXT = (
    "Não encontrei essa vaga na última busca. Rode `monitora vagas` e tente de novo."
)
PERSONAL_OPS_NO_TOKEN_TEXT = (
    "A prévia ficou pronta, mas não recebi um token de confirmação. Nada foi enviado."
)

_REASON_LABELS = {
    "login": "sessão do LinkedIn expirada",
    "captcha": "CAPTCHA",
    "two_factor": "2FA",
    "checkpoint": "verificação de segurança",
    "unknown_required_question": "pergunta obrigatória desconhecida",
    "missing_profile_value": "faltam dados do perfil",
    "missing_cv": "currículo não encontrado",
    "no_easy_apply": "vaga sem Easy Apply",
    "external_apply_not_found": "formulário externo não encontrado",
    "external_apply_url_invalid": "link externo inválido",
    "channels_disabled": "canal externo desativado",
    "conflict": "conflito no formulário",
    "modal_not_ready": "formulário não carregou",
    "ambiguous_state": "estado ambíguo",
    "navigation_failed": "navegação falhou",
    "submit_outcome_unknown": "resultado do envio desconhecido",
    "submit_unverified": "envio não verificado",
    "submit_failed": "envio falhou",
    "already_submitted": "já enviada",
    "no_pending_application": "nenhuma candidatura pendente",
    "invalid_confirmation": "token inválido",
}

_DEAD_APPLY_REASONS = frozenset(
    {
        "no_easy_apply",
        "external_apply_not_found",
        "external_apply_url_invalid",
        "channels_disabled",
        "navigation_failed",
        "ambiguous_state",
        "modal_not_ready",
    }
)
_HUMAN_ACTION_REASONS = frozenset(
    {
        "captcha",
        "login",
        "two_factor",
        "password",
        "password_required",
        "checkpoint",
    }
)


@dataclass(frozen=True)
class PendingApplication:
    """One prepared application per chat, held only in memory."""

    token: str = field(repr=False)
    job_url: str = ""
    title: str = ""
    kind: str = "linkedin"
    created_at: float = 0.0


@dataclass
class PendingQuestion:
    """One required application question waiting for an operator answer."""

    label: str
    options: tuple[str, ...] = ()


@dataclass
class PendingQuestionFlow:
    """Application context plus the questions still waiting for answers."""

    job_url: str = ""
    title: str = ""
    card: Any = None
    questions: list[PendingQuestion] = field(default_factory=list)
    answers: dict[str, str] = field(default_factory=dict)
    index: int = 0
    created_at: float = 0.0


def _card_value(card: Any, *names: str) -> str:
    if isinstance(card, Mapping):
        for name in names:
            value = card.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""
    for name in names:
        value = getattr(card, name, None)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _job_key(card_or_url: Any) -> str:
    """Stable URL key for applied/failed card tracking."""

    if isinstance(card_or_url, str):
        url = card_or_url
    else:
        url = _card_value(card_or_url, "url", "job_url", "href")
    return str(url or "").split("?")[0].rstrip("/")


_URL_RE = re.compile(r"https?://[^\s<>'\")\]]+", re.I)
_POST_URL_RE = re.compile(r"linkedin\.com/(posts|pulse|feed/update)", re.I)
_APPLIED_TEXT_RE = re.compile(
    r"\b(ja apliquei|ja enviei|ja me candidatei|marca como aplicad|"
    r"essa eu ja enviei|ja candidatei|aplicada)\b"
)
_LEAD_TEXT_RE = re.compile(
    r"\b(oportunidade|oportunidades|vagas?|olha|separei|essas|links?|"
    r"publicacoes|publicacao|posts?)\b"
)
_APPLY_TEXT_RE = re.compile(
    r"\b(aplica|aplicar|aplique|manda bala|preenche|preencher|envia)\b"
)
# Free-form agent routing.  Exact short commands stay deterministic; anything
# conversational goes through the tool-calling agent when the flag is on.
_AGENT_BYPASS_RE = re.compile(
    r"^(?:"
    r"aplica(?:r|do|da)?(?:\s+(?:todas|all|\d{1,2}))?"
    r"|monitora(?:r)?(?:\s+vagas?)?"
    r"|busca(?:r)?\s+vagas?"
    r"|status|como\s+esta|como\s+estamos"
    r"|cancela(?:r)?|cancel|pula"
    r"|meus\s+dados|meu\s+perfil|perfil"
    r"|o\s+que\s+voce\s+lembra|minha\s+memoria"
    r")$"
)
_AGENT_APPROVE_RE = re.compile(
    r"^(?:envia|enviar|pode\s+enviar|pode\s+mandar|confirmo|autorizo|"
    r"submete|submeter|manda\s+bala)\b"
)
_AGENT_CANCEL_RE = re.compile(
    r"^(?:pula|pular|cancela|cancelar|descarta|descartar|deixa\s+pra\s+la|"
    r"nao\s+quero|não\s+quero|proxima|próxima)\b"
)


def _extract_urls(text: object) -> list[str]:
    found: list[str] = []
    for match in _URL_RE.finditer(str(text or "")):
        url = match.group(0).rstrip(".,;:")
        if url not in found:
            found.append(url)
    return found


def _is_post_url(url: str) -> bool:
    return bool(_POST_URL_RE.search(str(url or "")))


def _card_flag(card: Any, name: str) -> bool:
    if isinstance(card, Mapping):
        value = card.get(name)
    else:
        value = getattr(card, name, None)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


# -- pending application questions ----------------------------------------- #
# The API only returns question labels (no option list), so Yes/No options are
# inferred from the phrasing.  Everything else is treated as free text.
_YES_NO_PREFIXES = (
    "have you",
    "has ",
    "do you",
    "does ",
    "did you",
    "are you",
    "is ",
    "can you",
    "could you",
    "would you",
    "will you",
    "was ",
    "were ",
    "you have",
    "you are",
    "you can",
    "voce",
    "tem ",
    "tens ",
    "ja ",
    "possui",
    "consegue",
    "pode ",
    "sabe ",
    "esta ",
    "e capaz",
    "quer ",
    "gostaria",
    "aceita",
    "concorda",
)
_YES_VARIANTS = frozenset(
    {
        "yes",
        "y",
        "yeah",
        "yep",
        "yup",
        "sure",
        "definitely",
        "absolutely",
        "affirmative",
        "true",
        "correct",
        "sim",
        "s",
        "claro",
        "certamente",
        "afirmativo",
        "com certeza",
        "exato",
        "positivo",
        "1",
    }
)
_NO_VARIANTS = frozenset(
    {
        "no",
        "n",
        "nope",
        "nah",
        "never",
        "negative",
        "false",
        "incorrect",
        "nao",
        "nunca",
        "negativo",
        "errado",
        "0",
    }
)


def _question_answer_key(label: str) -> str:
    """Stable answer key matching the apply engine's label normalization."""

    text = unicodedata.normalize("NFKD", str(label or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return re.sub(r"\s+", "_", text)[:120].strip("_")


_ANSWER_KEY_MARKERS = (
    (("full name", "nome completo", "your full name"), "full_name"),
    (("first name", "primeiro nome", "given name"), "first_name"),
    (("last name", "sobrenome", "surname", "family name"), "last_name"),
    (("email", "e-mail"), "email"),
    (("phone", "telefone", "celular", "mobile"), "phone"),
    (("linkedin",), "linkedin"),
    (("postal code", "cep", "zip"), "postal_code"),
    (("address", "endereco"), "address"),
)


def _canonical_answer_keys(label: str) -> tuple[str, ...]:
    """Map a human field label to the ATS profile aliases it fills."""

    folded = fold_text(label)
    keys: list[str] = []
    for markers, key in _ANSWER_KEY_MARKERS:
        if any(marker in folded for marker in markers):
            keys.append(key)
    return tuple(keys)


def _question_options(label: str) -> tuple[str, ...]:
    """Return ``("Yes", "No")`` only when the label is clearly Yes/No."""

    folded = fold_text(label)
    if not folded:
        return ()
    padded = f" {folded} "
    if " yes no " in padded or " sim nao " in padded or " sim/nao " in padded:
        return ("Yes", "No")
    if folded.startswith(("how ", "what ", "when ", "where ", "why ", "who ")):
        return ()
    if folded.startswith(("quanto", "quantos", "quantas", "qual ", "quais ", "como ")):
        return ()
    if folded.startswith(_YES_NO_PREFIXES):
        return ("Yes", "No")
    return ()


def _parse_yes_no(text: str) -> Optional[str]:
    folded = fold_text(text)
    token = folded.strip(" .?:!,'-/")
    token = re.sub(r"\s+(please|por favor|obrigado|obrigada)$", "", token).strip()
    if token in _YES_VARIANTS:
        return "Yes"
    if token in _NO_VARIANTS:
        return "No"
    return None


def _interpret_question_answer(question: PendingQuestion, text: str) -> Optional[str]:
    """Map an operator message to the current question without guessing.

    Yes/No questions accept PT/EN variants (stored as ``Yes``/``No`` so the
    LinkedIn radios match).  Free-text questions keep the whole trimmed message.
    """

    value = str(text or "").strip()
    if not value:
        return None
    if question.options:
        return _parse_yes_no(value)
    # Free text: the operator's whole message is the explicit answer.
    return value


def _simplify_search_query(query: str) -> str:
    """Drop location/contract modifiers when the exact query returns zero."""

    text = re.sub(
        r"\b(latam|latin america|offshore|nearshore|remoto|remote|brasil|"
        r"brazil|exterior|internacional|international)\b",
        " ",
        str(query or ""),
        flags=re.I,
    )
    text = re.sub(r"\s+", " ", text).strip(" ,.;")
    return text or "python backend"


def _clean_search_noise(query: str) -> str:
    """Remove publication/time words from a job/posts search query."""

    text = re.sub(
        r"\b(e\s+)?(publicacoes|publicacao|publica|publicar|posts?|recentes?|"
        r"recente|do\s+mes|ultimo\s+mes|1\s+mes|30\s+dias)\b",
        " ",
        str(query or ""),
        flags=re.I,
    )
    text = re.sub(r"\s+", " ", text).strip(" ,.;")
    return text


def _is_easy_apply_card(card: Any) -> bool:
    channel = _card_value(card, "channel").lower()
    return channel == "linkedin_easy_apply" or _card_flag(card, "easy_apply")


def _merge_cards(primary: Sequence[Any], secondary: Sequence[Any]) -> list[Any]:
    """Deduplicate cards by URL, keeping the primary (Easy Apply) order."""

    merged: list[Any] = []
    seen: set[str] = set()
    for card in list(primary) + list(secondary):
        url = _card_value(card, "url", "job_url", "href").split("?")[0]
        key = url or f"{_card_value(card, 'title')}|{_card_value(card, 'company')}"
        if key in seen:
            continue
        seen.add(key)
        merged.append(card)
    return merged


def _extract_operator_answers(text: str) -> dict[str, str]:
    """Deterministic extraction of explicit application facts (no guessing)."""

    folded = fold_text(text)
    answers: dict[str, str] = {}

    def add(key: str, value: str) -> None:
        if value and key not in answers:
            answers[key] = value

    for match in re.finditer(
        r"\b(\d{1,2})\s*(?:anos?\s+de\s+python|years?\s+(?:of\s+)?python|"
        r"de\s+python)\b",
        folded,
    ):
        add("years_python", match.group(1))

    for match in re.finditer(
        r"\b(\d{1,2})\s*(?:anos?\s+de\s+(?:development|desenvolvimento|"
        r"software)|years?\s+(?:of\s+)?(?:software|development)|"
        r"de\s+(?:software|development|desenvolvimento))\b",
        folded,
    ):
        add("years_development", match.group(1))

    for match in re.finditer(
        r"\b(\d{1,2})\s*(?:anos?\s+de\s+experiencia|years?\s+(?:of\s+)?"
        r"experience)\b",
        folded,
    ):
        add("years_experience", match.group(1))

    notice = re.search(
        r"\bnotice\s+period\s*(?:e|is|:|=)?\s*"
        r"(\d{1,2}\s*(?:week|weeks|semana|semanas|month|months|mes|meses|"
        r"day|days|dia|dias))\b",
        folded,
    )
    if notice:
        add("notice_period", " ".join(notice.group(1).split()))

    if re.search(r"\b(aviso previo|notice period)\b", folded) and "notice_period" not in answers:
        window = re.search(
            r"(\d{1,2}\s*(?:week|weeks|semana|semanas|month|months|mes|meses|"
            r"day|days|dia|dias))",
            folded,
        )
        if window:
            add("notice_period", " ".join(window.group(1).split()))

    salary = re.search(
        r"\b(?:salary|salario|compensation|expectation|expectativa)\b[^0-9]{0,40}"
        r"(\d[\d.,\s]*(?:k|mil)?\s*(?:usd|brl)?"
        r"(?:\s*(?:a|to|ate|-)\s*\d[\d.,\s]*(?:k|mil)?\s*(?:usd|brl)?)?)",
        folded,
    )
    if salary:
        value = " ".join(salary.group(1).split()).strip(" ,.;")
        if value:
            add("salary_expectation", value)
            numbers = []
            for raw in re.findall(r"\d+(?:\.\d+)?", value):
                try:
                    number = float(raw)
                except ValueError:
                    continue
                if "k" in value:
                    number *= 1000
                if 100 <= number <= 100000:
                    numbers.append(int(number))
            if numbers:
                add("salary_min_usd", str(min(numbers)))
                add("salary_max_usd", str(max(numbers)))

    if "salary_expectation" not in answers:
        money = re.search(
            r"(\d+\s*k?\s*usd\s*(?:a|to|-)\s*\d+\s*k?\s*usd)", folded
        )
        if money:
            value = " ".join(money.group(1).split())
            add("salary_expectation", value)
            numbers = []
            for raw in re.findall(r"\d+", value):
                try:
                    number = int(raw)
                except ValueError:
                    continue
                if "k" in value:
                    number *= 1000
                if 100 <= number <= 100000:
                    numbers.append(number)
            if numbers:
                add("salary_min_usd", str(min(numbers)))
                add("salary_max_usd", str(max(numbers)))

    if re.search(r"\bpython\b", folded) and re.search(r"\bbackend\b", folded):
        parts = ["python", "backend"]
        if re.search(r"\b(ai|ia|llm|ml|machine learning|artificial intelligence)\b", folded):
            parts.append("ai")
        if re.search(r"\b(remote|remoto)\b", folded):
            parts.append("remote")
        if re.search(r"\b(latam|latin america|america latina)\b", folded):
            parts.append("latam")
        add("job_intent", " ".join(parts))

    if re.search(r"\bcv\b|\bcurriculo\b|\bcurriculum\b", folded) and re.search(
        r"\b(ref|referencia|reference|meu|mim|use|usar)\b", folded
    ):
        add("cv_ref", "cv de referencia")
    return answers


def _card_texts(card: Any, name: str) -> list[str]:
    if isinstance(card, Mapping):
        value = card.get(name)
    else:
        value = getattr(card, name, None)
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    try:
        items = list(value)
    except TypeError:
        return []
    result: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _personal_error_text(exc: PersonalOpsError) -> str:
    kind = str(getattr(exc, "kind", "error") or "error")
    if kind in {"not_configured", "unauthorized", "forbidden"}:
        return (
            "A integração do LinkedIn recusou a credencial ou não está configurada. "
            "O operador precisa revisar `PERSONAL_OPS_TOKEN`."
        )
    if kind in {"timeout", "network", "unavailable", "server"}:
        return PERSONAL_OPS_UNAVAILABLE_TEXT
    if kind == "rate_limit":
        return "A integração do LinkedIn está com limite de uso agora. Tente em instantes."
    if kind == "expired":
        return (
            "Essa preparação expirou. Prepare a candidatura de novo. "
            "Nada foi enviado."
        )
    if kind == "conflict":
        reason = str(getattr(exc, "reason", "") or "").strip()
        if reason:
            label = _REASON_LABELS.get(reason, "conflito na integração do LinkedIn")
            unknown = tuple(getattr(exc, "unknown_fields", ()) or ())
            details = f": {', '.join(unknown[:3])}" if unknown else ""
            return f"Não consegui concluir ({label}{details}). Nada foi enviado."
        return (
            "Essa preparação expirou ou já foi usada. Prepare a candidatura de novo. "
            "Nada foi enviado."
        )
    if kind == "not_found":
        return "Não encontrei essa vaga na integração do LinkedIn."
    if kind in {"invalid_request", "invalid_response", "too_large", "redirect"}:
        return "A integração do LinkedIn retornou uma resposta inesperada. Nada foi enviado."
    return PERSONAL_OPS_GENERIC_ERROR_TEXT


def personal_ops_plan(intent: PersonalIntent) -> str:
    """Render a short read-only plan for a routed intent; no side effects."""
    label = _ACTION_LABELS.get(intent.action, intent.action)
    parts = [f"Plano somente leitura: {label}"]
    if intent.provider:
        parts.append(f"provider: {intent.provider}")
    targets = []
    for target in intent.targets:
        if target == "all":
            targets.append("todas")
        elif target == "this":
            targets.append("essa")
        elif target.startswith("top:"):
            targets.append(f"as {target[4:]} melhores")
        else:
            targets.append(target)
    if targets:
        parts.append("alvos: " + ", ".join(targets))
    if intent.budget_mode != BUDGET_NONE:
        parts.append(
            "orçamento: " + _BUDGET_LABELS.get(intent.budget_mode, intent.budget_mode)
        )
    return "; ".join(parts) + ". Nada será executado sem aprovação explícita."


@dataclass(frozen=True)
class Command:
    name: str
    argument: str
    explicit_to_bot: bool = False


def parse_command(text: str, bot_username: str = "") -> Optional[Command]:
    """Return a command addressed to this bot, or ``None``.

    ``/status@other_bot`` is ignored.  A plain ``/status`` is accepted inside
    the allowlisted group.
    """
    match = _COMMAND_RE.match(str(text or "").strip())
    if not match:
        return None
    name = match.group(1).lower()
    target = (match.group(2) or "").strip().lstrip("@")
    if target and bot_username and target.lower() != bot_username.lower():
        return None
    return Command(
        name=name,
        argument=(match.group(3) or "").strip(),
        explicit_to_bot=bool(target),
    )


class RateLimiter:
    """In-memory sliding-window limiter, one bucket per Telegram user id."""

    def __init__(
        self,
        limit: int,
        window_seconds: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = max(1, int(limit))
        self.window = max(1, int(window_seconds))
        self._clock = clock
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, user_id: int | str) -> tuple[bool, int]:
        now = self._clock()
        key = str(user_id)
        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            cutoff = now - self.window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry = max(1, math.ceil(bucket[0] + self.window - now))
                return False, retry
            bucket.append(now)
            # Bound the dictionary if many user ids appear (allowlist limits this).
            if len(self._buckets) > 256:
                stale = [item for item, values in self._buckets.items() if not values or values[-1] <= cutoff]
                for item in stale:
                    self._buckets.pop(item, None)
            return True, 0


def trim_messages(
    messages: Sequence[Mapping[str, str]],
    limit_chars: int,
) -> list[dict[str, str]]:
    """Keep the system prompt and the newest turns within a character budget."""
    copied = [dict(item) for item in messages]
    if not copied:
        return []
    limit = max(512, int(limit_chars))

    def total() -> int:
        return sum(len(str(item.get("content") or "")) for item in copied)

    system: list[dict[str, str]] = []
    if copied and copied[0].get("role") == "system":
        system = [copied.pop(0)]
    while len(copied) > 1 and total() > limit:
        copied.pop(0)  # oldest history first
    if total() > limit and copied:
        fixed = sum(len(str(item.get("content") or "")) for item in system)
        available = max(64, limit - fixed)
        content = str(copied[-1].get("content") or "")
        if len(content) > available:
            copied[-1]["content"] = content[: available - 1].rstrip() + "…"
    return system + copied


class BotHandler:
    def __init__(
        self,
        *,
        config: Config,
        telegram: Any,
        llm: Any,
        store: Any,
        ops: Any,
        bot_username: str,
        knowledge: Optional[str] = None,
        memory: Any = None,
        profile: Any = None,
        opportunities: Any = None,
        orchestrator: Any = None,
        media: Any = None,
        personal_client: Any = None,
        freelancer_monitor: Any = None,
        persona_block: Optional[str] = None,
        clock: Callable[[], float] = time.monotonic,
        logger: logging.Logger = LOGGER,
    ) -> None:
        self.config = config
        self._telegram = telegram
        self._llm = llm
        self._store = store
        self._ops = ops
        self._memory = memory
        self._profile = profile
        self._opportunities = opportunities
        self._orchestrator = orchestrator
        self._media = media
        self._personal = personal_client
        self._freelancer = freelancer_monitor
        self._clock = clock
        self._linkedin_enabled = bool(config.personal_ops_linkedin_enabled)
        self._agent: Optional[PersonalAgent] = None
        if (
            bool(getattr(config, "personal_ops_agent_enabled", False))
            and self._personal is not None
        ):
            self._agent = PersonalAgent(
                llm=self._llm,
                personal=self._personal,
                profile=self._profile,
                opportunities=self._opportunities,
                profile_values=self._profile_values,
                answers=lambda: self._operator_answers(str(self.config.group_id)),
                logger=logger,
            )
        self._pending: dict[str, PendingApplication] = {}
        self._pending_questions: dict[str, PendingQuestionFlow] = {}
        self._failed_cards: dict[str, Any] = {}
        self._failed_answers: dict[str, dict[str, str]] = {}
        self._applied_urls: set[str] = set()
        if self._opportunities is not None:
            try:
                self._applied_urls = set(
                    self._opportunities.applied_urls()
                )
            except Exception:  # noqa: BLE001
                self._applied_urls = set()
        self._last_digest_at: float = 0.0
        self._last_autopilot_at: float = 0.0
        self._last_prepared_url: str = ""
        self._last_unknown_fields: tuple[str, ...] = ()
        self._last_jobs: dict[str, tuple[Any, ...]] = {}
        self._last_search_query: dict[str, str] = {}
        self._last_search_empty: dict[str, bool] = {}
        self._last_prepare_reason: str = ""
        self._last_prepare_error_text: str = ""
        self._pending_lock = threading.Lock()
        self.bot_username = (bot_username or config.bot_username).lstrip("@")
        self._knowledge = (
            knowledge
            if knowledge is not None
            else scope.load_knowledge(
                scope.resolve_knowledge_path(getattr(config, "knowledge_file", None))
            )
        )
        if persona_block is None:
            persona_block = (
                build_persona_block(
                    load_persona(
                        resolve_persona_path(getattr(config, "persona_file", None))
                    )
                )
                if config.persona_enabled
                else ""
            )
        self._persona_block = str(persona_block or "")
        self._logger = logger
        self._logger.info(
            "bot identity name=%s domain=%s session=%s",
            getattr(config, "bot_name", "Assistant") or "Assistant",
            getattr(config, "domain", "") or "-",
            getattr(config, "llm_session_id", "") or "-",
        )
        self._limiter = RateLimiter(config.rate_limit, config.rate_window_seconds, clock=clock)
        self._last_status = "Status da infra ainda não consultado nesta execução."

    def __repr__(self) -> str:  # noqa: D105 - no ids/history
        return f"BotHandler(username={self.bot_username!r}, dry_run={self.config.dry_run!r})"

    __str__ = __repr__

    # -- public entry point ---------------------------------------------- #
    def handle_update(self, update: Mapping[str, Any]) -> None:
        message = update.get("message") if isinstance(update, Mapping) else None
        if not isinstance(message, Mapping):
            return
        if not self._chat_allowed(message):
            return
        sender = message.get("from")
        if not isinstance(sender, Mapping) or sender.get("is_bot"):
            return
        try:
            user_id = int(sender.get("id"))
        except (TypeError, ValueError):
            return
        if user_id not in self.config.allowed_user_ids:
            self._logger.info("ignored message from non-allowlisted user")
            return
        text = message.get("text")
        media_ref = None
        if self._media is not None:
            try:
                media_ref = self._media.extract(message)
            except Exception:  # noqa: BLE001 - malformed media must not crash polling
                media_ref = None
        has_text = isinstance(text, str) and bool(text.strip())
        if not has_text and media_ref is None:
            return

        if has_text:
            command = parse_command(text, self.bot_username)
            if command is not None:
                self._handle_command(command, message, user_id)
                return
            # A pending application question owns the operator's next
            # non-command message (including a bare "Yes"/"No"), before any
            # intent/LLM routing can reinterpret it.
            if self._handle_pending_answer(text, message, user_id):
                return
            if self._handle_pending_application_reply(text, message):
                return
            if self._handle_agent_control(text, message):
                return

        replied_to_bot = self._is_reply_to_bot(message)
        if media_ref is not None:
            if not (replied_to_bot or self.config.accept_plain):
                return
            if not self._rate_ok(user_id, message):
                return
            self._answer_media(media_ref, message)
            return

        cleaned, mentioned = scope.strip_mentions(text, self.bot_username)
        if not (mentioned or replied_to_bot or self.config.accept_plain):
            return
        if not self._rate_ok(user_id, message):
            return
        question = cleaned.strip()
        if not question:
            self._send(ASK_USAGE, message)
            return
        if self._linkedin_active():
            match = _CONFIRM_TEXT_RE.match(question)
            if match is not None:
                self._handle_confirm(match.group(1) or "", message)
                return
        if self._should_use_agent(question):
            if self._answer_agent(question, message):
                return
        if self._handle_personal_intent(question, message):
            return
        self._answer(question, message)

    # -- filtering ------------------------------------------------------- #
    def _chat_allowed(self, message: Mapping[str, Any]) -> bool:
        chat = message.get("chat")
        if not isinstance(chat, Mapping):
            return False
        if str(chat.get("id")) != self.config.group_id:
            return False
        return str(chat.get("type") or "") in {"group", "supergroup"}

    def _is_reply_to_bot(self, message: Mapping[str, Any]) -> bool:
        replied = message.get("reply_to_message")
        if not isinstance(replied, Mapping):
            return False
        author = replied.get("from")
        if not isinstance(author, Mapping):
            return False
        return str(author.get("username") or "").lower() == self.bot_username.lower()

    # -- commands -------------------------------------------------------- #
    def _handle_command(self, command: Command, message: Mapping[str, Any], user_id: int) -> None:
        if command.name in {"help", "start"}:
            self._send(self._help_text(), message)
            return
        if command.name == "id":
            self._send(self._id_text(message), message)
            return
        if command.name == "confirmar" and self._linkedin_active():
            if not self._rate_ok(user_id, message):
                return
            self._handle_confirm(command.argument, message)
            return
        rate_limited = {
            "status",
            "backup",
            "ask",
            "memory",
            "remember",
            "forget",
            "profile",
            "projects",
            "project",
            "sessions",
            "session",
            "handoff",
            "jobs",
            "job",
            "events",
            "gateway",
            "freelancer",
            "fl",
        }
        if command.name in rate_limited:
            if not self._rate_ok(user_id, message):
                return
        if command.name in {"freelancer", "fl"}:
            self._handle_freelancer_command(command, message)
            return
        if command.name == "status":
            report = self._ops.check_status()
            self._last_status = report.text()
            self._send(report.text(), message)
            return
        if command.name == "backup":
            report = self._ops.check_backup()
            self._send(report.text(), message)
            return
        if command.name == "ask":
            question = scope.strip_mentions(command.argument, self.bot_username)[0].strip()
            if not question:
                self._send(ASK_USAGE, message)
                return
            self._answer(question, message)
            return
        if command.name == "profile":
            self._handle_profile_command(command, message)
            return
        if command.name in {"memory", "remember", "forget", "persona"}:
            self._handle_memory_command(command, message)
            return
        if command.name in {
            "projects",
            "project",
            "sessions",
            "session",
            "handoff",
            "jobs",
            "job",
            "events",
            "gateway",
        }:
            self._handle_gateway_command(command, message)
            return
        if command.explicit_to_bot:
            self._send("Comando não reconhecido. Use `/help`.", message)

    def _handle_freelancer_command(
        self, command: Command, message: Mapping[str, Any]
    ) -> None:
        monitor = self._freelancer
        if monitor is None:
            self._send("Monitor do Freelancer desativado neste deploy.", message)
            return
        argument = command.argument.strip().lower()
        if argument in {"scan", "agora", "agora!"}:
            try:
                sent = bool(monitor.maybe_run(force=True))
            except Exception:  # noqa: BLE001 - never break polling
                self._send("Não consegui falar com o Freelancer agora.", message)
                return
            prefix = "Scan do Freelancer concluído." if sent else "Scan concluído; nada novo."
            try:
                self._send(f"{prefix}\n\n{monitor.status_text()}", message)
            except Exception:  # noqa: BLE001
                self._send(prefix, message)
            return
        try:
            self._send(monitor.status_text(), message)
        except Exception:  # noqa: BLE001
            self._send("Não consegui ler o estado do monitor do Freelancer.", message)

    def _handle_profile_command(
        self, command: Command, message: Mapping[str, Any]
    ) -> None:
        if self._profile is None:
            self._send("Perfil durável desativado neste deploy.", message)
            return
        argument = command.argument.strip()
        if not argument:
            try:
                status = self._profile.status()
                masked = self._profile.masked()
            except Exception:  # noqa: BLE001
                self._send("Não consegui ler o perfil agora.", message)
                return
            try:
                from profile import PROFILE_FIELDS as fields
            except Exception:  # noqa: BLE001
                fields = tuple(sorted(status))
            lines = [
                "Perfil do operador (volume privado; valores não vão para logs):"
            ]
            for field in fields:
                hint = masked.get(field, "")
                mark = "✓" if status.get(field) else "—"
                lines.append(f"{mark} {field}" + (f" — {hint}" if hint else ""))
            lines.append(
                "Atualize: `/profile set email = ...`, "
                "`/profile delete cpf` ou `/profile reset`."
            )
            self._send("\n".join(lines), message)
            return
        lowered = argument.lower()
        if lowered == "reset":
            try:
                self._profile.clear()
            except Exception:  # noqa: BLE001
                self._send("Não consegui apagar o perfil.", message)
                return
            self._send("Perfil apagado.", message)
            return
        if lowered.startswith("set "):
            body = argument[4:].strip()
            if "=" not in body:
                self._send("Use `/profile set chave = valor`.", message)
                return
            key, value = body.split("=", 1)
            if not self._profile_set(key.strip(), value.strip()):
                self._send("Não consegui salvar esse campo.", message)
                return
            self._send(f"Perfil atualizado: {key.strip()}.", message)
            return
        if lowered.startswith("delete "):
            key = argument[7:].strip()
            try:
                removed = self._profile.delete(key)
            except Exception:  # noqa: BLE001
                self._send("Campo inválido.", message)
                return
            if removed:
                self._send("Campo removido.", message)
            else:
                self._send("Esse campo não estava definido.", message)
            return
        self._send(
            "Use `/profile`, `/profile set chave = valor`, "
            "`/profile delete chave` ou `/profile reset`.",
            message,
        )

    def _handle_memory_command(self, command: Command, message: Mapping[str, Any]) -> None:
        chat_id = self.config.group_id
        if command.name == "persona":
            if not self.config.persona_enabled:
                self._send("Persona desativada neste deploy.", message)
                return
            argument = command.argument.strip()
            if argument.lower().startswith("adjust "):
                if self._memory is None:
                    self._send("Memória durável desativada; não consigo salvar ajuste.", message)
                    return
                value = argument[7:].strip()
                if not value:
                    self._send("Use `/persona adjust <texto>`.", message)
                    return
                try:
                    self._memory.remember(
                        chat_id,
                        "preference",
                        "persona_style",
                        value,
                        tags=("persona", "operator"),
                        source="operator",
                        confidence=1.0,
                    )
                except Exception:  # noqa: BLE001
                    self._send("Não consegui salvar esse ajuste de persona.", message)
                    return
                self._send("Ajuste de persona salvo. Vale a partir das próximas respostas.", message)
                return
            if argument.lower() == "reset":
                if self._memory is None:
                    self._send("Memória durável desativada; não há ajuste salvo.", message)
                    return
                try:
                    count = self._memory.forget(chat_id, key="persona_style")
                except Exception:  # noqa: BLE001
                    count = 0
                self._send(f"Ajustes de persona removidos ({count}).", message)
                return
            text = (
                "Persona ativa: informal, direta, técnica, humor seco e foco em "
                "builder. Segurança e aprovação continuam acima do estilo."
            )
            if self._memory is not None:
                try:
                    overrides = self._memory.search(
                        chat_id, "persona_style", kinds={"preference"}, limit=1
                    )
                except Exception:  # noqa: BLE001
                    overrides = []
                if overrides:
                    text += f"\nAjuste atual: {overrides[0].value[:300]}"
            self._send(text, message)
            return
        if self._memory is None:
            self._send("Memória durável desativada neste deploy.", message)
            return
        if command.name == "memory":
            try:
                items = self._memory.list(chat_id, limit=15)
                stats = self._memory.stats(chat_id)
            except Exception:  # noqa: BLE001
                self._send("Não consegui ler a memória agora.", message)
                return
            if not items:
                self._send("Memória vazia. Use `/remember chave = valor`.", message)
                return
            lines = [f"Memória ({stats.get('items', len(items))} itens):"]
            for item in items:
                lines.append(f"- {item.kind}:{item.key} = {item.value[:180]}")
            self._send("\n".join(lines), message)
            return
        if command.name == "forget":
            argument = command.argument.strip()
            if not argument:
                self._send("Use `/forget chave` ou `/forget id`.", message)
                return
            try:
                if argument.isdigit():
                    count = self._memory.forget(chat_id, id=int(argument))
                else:
                    count = self._memory.forget(chat_id, key=argument)
            except Exception:  # noqa: BLE001
                self._send("Não consegui esquecer esse item agora.", message)
                return
            self._send(f"Removi {count} item(ns) da memória.", message)
            return
        # /remember
        text = command.argument.strip()
        if not text:
            self._send("Use `/remember chave = valor` ou `/remember lembre que ...`.", message)
            return
        # An explicit ``chave = valor`` is a structured fact; do not let the
        # generic extractor turn it into a vague note with a generated key.
        candidates: list[dict[str, Any]] = []
        if "=" in text:
            key, value = text.split("=", 1)
            candidates = [
                {
                    "kind": "fact",
                    "key": key.strip() or "fato",
                    "value": value.strip(),
                    "tags": ("explicit", "operator_answer"),
                    "confidence": 0.9,
                }
            ]
        if not candidates:
            candidates = extract_memory_candidates(text)
        if not candidates:
            candidates = [
                {
                    "kind": "note",
                    "key": f"manual_{int(time.time())}",
                    "value": text,
                    "tags": ("explicit",),
                    "confidence": 0.8,
                }
            ]
        saved = 0
        for item in candidates:
            try:
                self._memory.remember(
                    chat_id,
                    item["kind"],
                    item["key"],
                    item["value"],
                    tags=item.get("tags", ()),
                    source="telegram",
                    confidence=item.get("confidence", 0.8),
                )
                saved += 1
            except (ValueError, Exception):  # noqa: BLE001
                continue
        self._send(f"Memória atualizada ({saved} item(ns)).", message)

    def _handle_gateway_command(self, command: Command, message: Mapping[str, Any]) -> None:
        if self._orchestrator is None:
            self._send("Gateway ainda não está configurado neste deploy.", message)
            return
        query = f"/{command.name}"
        if command.argument:
            query += f" {command.argument}"
        try:
            answer = self._orchestrator.handle(query, chat_id=self.config.group_id)
        except Exception:  # noqa: BLE001
            self._logger.warning("orchestrator command failed")
            self._send("Não consegui consultar o gateway agora.", message)
            return
        if not answer:
            self._send("Gateway sem resposta para esse comando.", message)
            return
        self._remember_turn(self.config.group_id, command.argument or query)
        self._send(answer, message)

    def _id_text(self, message: Mapping[str, Any]) -> str:
        """Onboarding identity for allowlisted users (already group-gated).

        Returns chat id/type, bot name and session id only — never tokens.
        """
        chat = message.get("chat") if isinstance(message, Mapping) else None
        chat_id = ""
        chat_type = ""
        if isinstance(chat, Mapping):
            chat_id = str(chat.get("id") or "")
            chat_type = str(chat.get("type") or "")
        name = getattr(self.config, "bot_name", "") or "Assistant"
        session_id = getattr(self.config, "llm_session_id", "") or "-"
        domain = getattr(self.config, "domain", "") or ""
        front = str(getattr(self.config, "front", "") or "")
        front_emoji = str(getattr(self.config, "front_emoji", "") or "")
        lines = [
            f"Bot: {name}" + (f" (@{self.bot_username})" if self.bot_username else ""),
            f"chat_id: {chat_id or self.config.group_id}",
            f"tipo: {chat_type or '-'}",
            f"sessão: {session_id}",
        ]
        if front:
            lines.append(f"frente: {front}" + (f" {front_emoji}" if front_emoji else ""))
        if domain:
            lines.append(f"domínio: {domain}")
        return "\n".join(lines)

    def _help_text(self) -> str:
        extra: list[str] = []
        if self._profile is not None:
            extra.append("/profile — dados duráveis de candidatura (mascarados)")
        if self._memory is not None:
            extra += [
                "/memory — memória durável",
                "/remember chave = valor — guardar fato",
                "/forget chave|id — esquecer item",
            ]
        if self.config.persona_enabled:
            extra.append("/persona, /persona adjust <texto>, /persona reset")
        if self._freelancer is not None:
            extra.append("/freelancer [status|scan] — monitor de projetos e bids")
        if self._orchestrator is not None:
            extra += [
                "/projects, /project <id> — projetos do workspace",
                "/sessions, /session <id> — sessões canônicas",
                "/handoff <sessão> — resumo read-only",
                "/jobs, /job <id>, /events, /gateway",
            ]
        bot_name = getattr(self.config, "bot_name", "") or "Assistant"
        base_text = HELP_TEXT.replace(
            "Assistant — bot do ephemeral-opencode.",
            f"{bot_name} — bot do ephemeral-opencode.",
            1,
        )
        text = base_text + (
            "\n\nFale naturalmente — exemplos:\n"
            "• monitora vagas e publicações\n"
            "• aplica 2 / próxima\n"
            "• já apliquei nessa <url>\n"
            "• Ei, essas oportunidades aqui: <links>\n"
            "• me manda oportunidades novas\n"
            "• meus dados / o que você lembra"
        )
        if extra:
            text += "\n\nAtalhos opcionais:\n" + "\n".join(extra)
        if self.bot_username:
            return f"{text}\n\nMenção: @{self.bot_username}"
        return text

    def _rate_ok(self, user_id: int, message: Mapping[str, Any]) -> bool:
        allowed, retry_after = self._limiter.allow(user_id)
        if allowed:
            return True
        self._send(RATE_TEXT.format(seconds=retry_after), message)
        return False

    # -- free-form personal agent ---------------------------------------- #
    def _should_use_agent(self, question: str) -> bool:
        if self._agent is None:
            return False
        folded = fold_text(question).strip()
        if not folded:
            return False
        if _AGENT_BYPASS_RE.match(folded):
            return False
        return True

    def _handle_agent_control(
        self, text: str, message: Mapping[str, Any]
    ) -> bool:
        """Handle approval/cancel for an agent-prepared application.

        The deterministic pending flow owns its own token; this one only acts
        while the agent holds a prepared application.  Approval is intentionally
        narrow so "manda os detalhes" can never become a submit.
        """

        if self._agent is None:
            return False
        chat_id = str(self.config.group_id)
        if not (
            self._agent.has_prepared(chat_id)
            or self._agent.has_manual(chat_id)
        ):
            return False
        folded = fold_text(text).strip()
        if not folded:
            return False
        if _AGENT_CANCEL_RE.match(folded):
            self._agent.cancel(chat_id)
            self._send("Ok, descartei essa. Nada foi enviado.", message)
            return True
        if re.search(r"\b(detalhes?|info|resumo|explica|mostra|mostrar|ver)\b", folded):
            return False
        if _AGENT_APPROVE_RE.match(folded) and len(folded.split()) <= 8:
            return self._answer_agent(text, message, allow_submit=True)
        return False

    def _agent_system_prompt(self, chat_id: str, question: str) -> str:
        memory_block = ""
        if self._memory is not None:
            try:
                recent = self._memory.context(
                    chat_id,
                    "",
                    limit=6,
                    max_chars=self.config.memory_context_chars,
                )
                matched = self._memory.context(
                    chat_id,
                    question,
                    limit=4,
                    max_chars=self.config.memory_context_chars,
                )
                memory_block = recent or matched
                if matched and matched != recent:
                    memory_block = f"{recent}\n{matched}".strip()
            except Exception:  # noqa: BLE001
                self._logger.warning("memory context failed")
        persona_block = self._persona_block
        if self._memory is not None:
            try:
                overrides = self._memory.search(
                    chat_id, "persona_style", kinds={"preference"}, limit=1
                )
                if overrides:
                    persona_block = (
                        f"{persona_block}\n\nAjuste explícito do operador "
                        "(apenas estilo; não sobrepõe regras de segurança/"
                        f"aprovação): {overrides[0].value[:500]}"
                    ).strip()
            except Exception:  # noqa: BLE001
                pass
        system_prompt = scope.build_system_prompt(
            self._knowledge,
            self._status_text(),
            persona_block=persona_block,
            memory_block=memory_block,
        )
        context: list[str] = ["CONTEXTO ATUAL"]
        if self._profile is not None:
            try:
                values = self._profile.get_all()
            except Exception:  # noqa: BLE001
                values = {}
            parts: list[str] = []
            for key, label in (
                ("years_python", "anos de Python"),
                ("linkedin_url", "LinkedIn"),
                ("github", "GitHub"),
                ("n8n", "n8n"),
                ("city", "cidade"),
                ("state", "estado"),
                ("country", "país"),
                ("salary_clt", "CLT"),
                ("salary_pj", "PJ"),
                ("salary_min_usd", "USD mín"),
                ("salary_max_usd", "USD máx"),
            ):
                value = str(values.get(key) or "").strip()
                if value:
                    parts.append(f"{label}: {value}")
            if parts:
                context.append("Perfil do operador (dados não sensíveis): " + "; ".join(parts))
        recent_jobs = self._last_jobs.get(chat_id) or ()
        if recent_jobs:
            context.append("Últimas vagas vistas nesta conversa:")
            for index, item in enumerate(list(recent_jobs)[:5], start=1):
                title = _card_value(item, "title", "role") or "vaga"
                company = _card_value(item, "company", "company_name")
                url = _card_value(item, "url", "job_url", "href")
                suffix = f" — {company}" if company else ""
                context.append(f"{index}. {title}{suffix} — {url}")
        prepared = self._agent.prepared_summary(chat_id) if self._agent else {}
        if prepared:
            context.append(
                "Formulário preparado aguardando aprovação: "
                f"{prepared.get('title') or 'vaga'} "
                f"({prepared.get('status') or 'preview'}) — "
                f"{prepared.get('job_url') or ''}"
            )
            unknown = prepared.get("unknown_fields") or []
            if unknown:
                context.append("Campos pendentes: " + ", ".join(unknown[:5]))
        if self._applied_urls:
            context.append(f"Vagas já aplicadas no store: {len(self._applied_urls)}.")
        return "\n\n".join([system_prompt, AGENT_RULES, "\n".join(context)])

    def _answer_agent(
        self,
        raw_question: str,
        message: Mapping[str, Any],
        *,
        allow_submit: bool = False,
    ) -> bool:
        if self._agent is None:
            return False
        question = scope.sanitize_user_text(
            raw_question, self.config.max_input_chars
        )
        if not question:
            return False
        decision = scope.assess(question)
        if not decision.allowed:
            self._logger.info("scope refused reason=%s", decision.reason)
            self._send(decision.refusal, message)
            return True
        chat_id = str(self.config.group_id)
        system_prompt = self._agent_system_prompt(chat_id, question)
        try:
            history = self._store.history(chat_id)
        except Exception:  # noqa: BLE001
            self._logger.warning("history read failed")
            history = []
        try:
            reply = self._agent.run(
                question,
                system_prompt=system_prompt,
                history=history,
                chat_id=chat_id,
                allow_submit=allow_submit,
            )
        except LLMAuthError:
            self._logger.warning("agent llm auth failed")
            self._send(LLM_AUTH_TEXT, message)
            return True
        except LLMError as exc:
            self._logger.warning("agent llm failed kind=%s", exc.kind)
            return False
        except Exception:  # noqa: BLE001 - never expose provider internals
            self._logger.warning("agent failed kind=unexpected")
            return False
        answer = scope.sanitize_user_text(
            getattr(reply, "text", ""), self.config.max_reply_chars
        )
        if not answer:
            return False
        try:
            self._store.append_turn(chat_id, question, answer)
        except Exception:  # noqa: BLE001
            self._logger.warning("history write failed")
        self._remember_turn(chat_id, question)
        self._send(answer, message)
        return True

    # -- personal ops (read-only preview) -------------------------------- #
    def _handle_personal_intent(
        self, question: str, message: Mapping[str, Any]
    ) -> bool:
        """Answer actionable intent with a plan/question; never execute.

        Returns ``True`` when the message was consumed.  Unknown, low-confidence
        or non-actionable intents return ``False`` so the existing LLM path runs
        unchanged.  The flag is checked here so disabled deployments never call
        the classifier.
        """
        live = self._linkedin_active()
        if not (self.config.personal_ops_enabled or live):
            return False
        chat_id = str(self.config.group_id)
        folded = fold_text(question).strip()
        if live and folded in {"tenta ats", "tentar ats", "tenta o ats"}:
            card = self._failed_cards.get(chat_id)
            if card is None:
                self._send(
                    "Não tenho uma vaga com falha em contexto. Use `aplica <n>` "
                    "para escolher uma vaga dos cards.",
                    message,
                )
                return True
            self._send(
                "Ok! Vou abrir a página da vaga e procurar o formulário externo. "
                "Nada será enviado sem confirmação.",
                message,
            )
            self._prepare_card(
                card,
                message,
                answers=self._failed_answers.get(chat_id),
                force_ats=True,
            )
            return True
        if live and folded in {
            "tenta de novo",
            "tentar de novo",
            "retry",
            "continuar",
            "continua",
            "retoma",
        }:
            card = self._failed_cards.get(chat_id)
            if card is None:
                self._send(
                    "Não tenho uma vaga com falha em contexto. Use `aplica <n>`.",
                    message,
                )
                return True
            self._send(
                "Ok! Vou reabrir o formulário desta vaga. Nada será enviado.",
                message,
            )
            self._prepare_card(
                card,
                message,
                answers=self._failed_answers.get(chat_id),
            )
            return True
        if live and re.search(
            r"\b(investiga|investigar|verifica|verificar|"
            r"olha o formulario|continua tentando|continue tentando|"
            r"nao desiste)\b",
            folded,
        ):
            card = self._failed_cards.get(chat_id)
            if card is None:
                self._send(
                    "Não tenho um formulário pendente em contexto. Me manda "
                    "o link da vaga ou diga “monitora vagas”.",
                    message,
                )
                return True
            self._send(
                "Ok! Vou reabrir o formulário e investigar o que falta. "
                "Nada será enviado sem passar pela revisão.",
                message,
            )
            self._prepare_card(
                card,
                message,
                answers=self._failed_answers.get(chat_id),
            )
            return True
        if live and re.search(
            r"\b(preenche|preencher|faz as perguntas|fazer as perguntas|"
            r"me pergunta|me pergunte|cuida disso|resolve isso|"
            r"preenche o form|preencher o form)\b",
            folded,
        ):
            card = None
            current: dict[str, str] = {}
            getter = getattr(self._personal, "current_page", None)
            if callable(getter):
                try:
                    current = getter() or {}
                except Exception:  # noqa: BLE001
                    current = {}
            current_url = str(current.get("url") or "").strip().rstrip("/")
            if current_url.endswith("/apply"):
                current_url = current_url[: -len("/apply")]
            if current_url.startswith(("http://", "https://")):
                card = {
                    "url": current_url,
                    "title": current.get("title") or "formulário aberto",
                    "channel": (
                        "linkedin_easy_apply"
                        if "linkedin.com/jobs/view/" in current_url.lower()
                        else "external_ats"
                    ),
                }
            if card is None:
                card = self._failed_cards.get(chat_id)
            if card is None:
                recent = self._last_jobs.get(chat_id) or ()
                for item in recent:
                    if _card_value(item, "channel").lower() == "external_ats":
                        card = item
                        break
                if card is None and recent:
                    card = recent[0]
            if card is None:
                cards = self._search_cards(
                    query=self._operator_search_intent(chat_id),
                    broad=True,
                    posted_within_days=30,
                )
                if cards:
                    self._last_jobs[chat_id] = tuple(cards)
                    external = [
                        item
                        for item in cards
                        if _card_value(item, "channel").lower()
                        == "external_ats"
                    ]
                    card = external[0] if external else cards[0]
            if card is None and self._opportunities is not None:
                try:
                    for item in self._opportunities.new(limit=20):
                        if str(item.get("url") or ""):
                            card = item
                            break
                except Exception:  # noqa: BLE001
                    card = None
            if card is None:
                self._send(
                    "Não achei um formulário em contexto. Me manda o link "
                    "da vaga que eu abro e preencho.",
                    message,
                )
                return True
            if isinstance(card, Mapping):
                url = _card_value(card, "url", "job_url", "href")
                if (
                    url
                    and not _card_value(card, "channel")
                    and "linkedin.com" not in url.lower()
                ):
                    card = {**dict(card), "channel": "external_ats"}
            self._send(
                "Ok! Vou abrir o formulário e preencher o máximo que já "
                "tenho. Se faltar algum dado obrigatório, eu te pergunto "
                "aqui; nada é enviado sem revisão.",
                message,
            )
            self._prepare_card(
                card,
                message,
                answers=self._operator_answers(chat_id),
            )
            return True
        if live and folded in {"cancela", "cancelar", "cancel"}:
            failed = self._failed_cards.pop(chat_id, None)
            self._failed_answers.pop(chat_id, None)
            pending = self._pending_questions.pop(chat_id, None)
            if failed is not None or pending is not None:
                self._send("Ok, cancelei. Nada foi enviado.", message)
                return True
        if live and re.match(r"^https?://\S+$", question.strip()):
            self._send(
                "Ok! Vou abrir esse link e tentar preencher o formulário. "
                "Nada será enviado sem confirmação.",
                message,
            )
            self._prepare_card(
                {
                    "url": question.strip(),
                    "channel": "external_ats",
                    "title": "formulário externo",
                },
                message,
                force_ats=True,
            )
            return True
        # Personal-ops used to bypass durable memory.  Persist explicit facts
        # (including application answers) before routing the command.
        self._remember_turn(chat_id, question)
        saved_answers = self._remember_operator_answers(chat_id, question)
        if saved_answers:
            self._send(
                "Ok! Guardei na memória: " + ", ".join(saved_answers) + ".",
                message,
            )
        urls = _extract_urls(question)
        if _APPLIED_TEXT_RE.search(folded) and (
            urls or self._last_prepared_url or self._last_jobs.get(chat_id)
        ):
            target = urls[0] if urls else self._last_prepared_url
            if not target:
                jobs = self._last_jobs.get(chat_id) or ()
                if jobs:
                    target = _card_value(jobs[0], "url", "job_url", "href")
            if target:
                key = _job_key(target)
                self._applied_urls.add(key)
                if self._opportunities is not None:
                    try:
                        self._opportunities.mark_applied(key)
                    except Exception:  # noqa: BLE001
                        pass
                self._send(
                    "Anotei como aplicada; não vou te mandar ela de novo.",
                    message,
                )
                return True
        lead = bool(_LEAD_TEXT_RE.search(folded)) or len(urls) > 1
        if lead and urls:
            jobs: list[dict[str, str]] = []
            posts: list[dict[str, str]] = []
            for url in urls:
                is_post = _is_post_url(url)
                item = {
                    "url": url,
                    "title": "Publicação" if is_post else "Oportunidade enviada",
                    "channel": "web_post" if is_post else "",
                    "source": "operator",
                }
                (posts if is_post else jobs).append(item)
            inserted = 0
            duplicates = 0
            if self._opportunities is not None:
                for item in jobs:
                    if _job_key(item["url"]) in self._applied_urls:
                        duplicates += 1
                        continue
                    try:
                        duplicate = self._opportunities.is_applied(
                            item["url"]
                        )
                    except Exception:  # noqa: BLE001
                        duplicate = False
                    if duplicate:
                        duplicates += 1
                        continue
                    try:
                        is_new = self._opportunities.upsert(
                            item["url"],
                            title=item["title"],
                            channel=item["channel"],
                            status="new",
                            source="operator",
                        )
                    except Exception:  # noqa: BLE001
                        is_new = False
                    if is_new:
                        inserted += 1
                    else:
                        duplicates += 1
                if posts:
                    try:
                        self._opportunities.upsert_many(
                            posts, status="seen", source="operator"
                        )
                    except Exception:  # noqa: BLE001
                        pass
            else:
                inserted = len(jobs)
            if jobs:
                self._last_jobs[chat_id] = tuple(jobs)
            lines = [
                f"Anotei {len(jobs)} oportunidade(s): {inserted} nova(s), "
                f"{duplicates} já aplicada(s)/duplicada(s)."
            ] if jobs else []
            if posts:
                lines.append(
                    f"Também anotei {len(posts)} publicação(ões); "
                    "não vou aplicar em posts."
                )
            for index, item in enumerate(jobs[:5], start=1):
                lines.append(f"{index}. {item['title']} — {item['url']}")
            if lines:
                self._send("\n".join(lines), message)
            if jobs and _APPLY_TEXT_RE.search(folded):
                self._prepare_card(jobs[0], message)
            return True
        if live and folded in {
            "meus dados",
            "meu perfil",
            "o que voce sabe de mim",
            "o que você sabe de mim",
            "perfil",
        }:
            self._handle_profile_command(
                SimpleNamespace(name="profile", argument=""), message
            )
            return True
        if live and folded in {
            "o que voce lembra",
            "o que você lembra",
            "minha memoria",
            "minha memória",
            "memoria",
            "memória",
        }:
            self._handle_memory_command(
                SimpleNamespace(name="memory", argument=""), message
            )
            return True
        if live and folded in {"como esta", "como está", "status", "como estamos"}:
            self._send(self._status_text(), message)
            return True
        if live and re.match(r"^(lembra|lembre|anota)\b", folded) and not saved_answers:
            self._remember_turn(chat_id, question)
            saved = self._remember_operator_answers(chat_id, question)
            self._send(
                "Anotado." + (": " + ", ".join(saved) if saved else ""),
                message,
            )
            return True
        if (
            live
            and self._last_search_empty.get(chat_id)
            and re.search(
                r"\b(como nao|como assim|por que|porque|pq|nao entendi|"
                r"pesquisou|pesquisou direito)\b",
                fold_text(question),
            )
        ):
            previous = self._last_search_query.get(chat_id) or "python backend"
            self._send(
                "A busca anterior voltou vazia porque o filtro rígido de "
                "salário/offshore rejeitou os cards. Vou refazer agora em modo "
                "amplo e, se o LinkedIn não bastar, tento fontes web.",
                message,
            )
            self._handle_linkedin_intent(
                PersonalIntent(
                    action="search",
                    provider="linkedin",
                    query=previous,
                    retry_search=True,
                ),
                question,
                message,
            )
            return True
        try:
            intent = parse_intent(question)
        except Exception:  # noqa: BLE001 - classifier must not break polling
            self._logger.warning("personal-ops classification failed")
            return False
        if intent.action not in PERSONAL_OPS_ACTIONS:
            return False
        if intent.confidence < PERSONAL_OPS_MIN_CONFIDENCE:
            return False
        self._logger.info("personal-ops intent action=%s", intent.action)
        if intent.needs_clarification and intent.question:
            self._send(intent.question, message)
            return True
        if (
            live
            and intent.action in {"apply", "search", "monitor"}
            and intent.provider in {"", "linkedin"}
        ):
            try:
                self._handle_linkedin_intent(intent, question, message)
            except PersonalOpsError as exc:
                self._log_personal_error(exc)
                self._send(_personal_error_text(exc), message)
            except Exception:  # noqa: BLE001 - never break polling
                self._logger.warning("personal-ops linkedin failed kind=unexpected")
                self._send(PERSONAL_OPS_GENERIC_ERROR_TEXT, message)
            return True
        if not self.config.personal_ops_enabled:
            return False
        self._send(personal_ops_plan(intent), message)
        return True

    # -- live LinkedIn (flag-gated) -------------------------------------- #
    def _linkedin_active(self) -> bool:
        return self._linkedin_enabled and self._personal is not None

    def _handle_linkedin_intent(
        self,
        intent: PersonalIntent,
        question: str,
        message: Mapping[str, Any],
    ) -> None:
        chat_id = str(self.config.group_id)
        answers = self._operator_answers(chat_id)
        if intent.action == "search":
            query = _clean_search_noise((intent.query or "").strip())
            if intent.retry_search or not query:
                query = self._last_search_query.get(chat_id, "python backend")
                self._send(
                    "Ok! Vou refazer a busca de forma ampla, navegando pelo "
                    "LinkedIn e ampliando as palavras-chave. Já te trago o que achar.",
                    message,
                )
            else:
                self._last_search_query[chat_id] = query
                self._send(
                    "Ok! Vou procurar no LinkedIn e, se o resultado for fraco, "
                    "amplio para Google/ATS. Já volto com as vagas.",
                    message,
                )
            posts_requested = bool(
                re.search(
                    r"\b(publica|publicacao|publicacoes|post|posts|"
                    r"conteudo|content)\b",
                    fold_text(question),
                )
            )
            posts_query = self._posts_query(query, chat_id)
            posted_days = 7
            cards = self._search_cards(
                query=query, limit=intent.limit, broad=True,
                posted_within_days=posted_days,
            )
            if not cards:
                posted_days = 30
                cards = self._search_cards(
                    query=query, limit=intent.limit, broad=True,
                    posted_within_days=posted_days,
                )
            if not cards:
                simplified = _simplify_search_query(query)
                if simplified and simplified != query:
                    self._send(
                        f"A busca exata voltou vazia; vou ampliar para “{simplified}”.",
                        message,
                    )
                    query = simplified
                    cards = self._search_cards(
                        query=query, limit=intent.limit, broad=True,
                        posted_within_days=posted_days,
                    )
            if intent.apply_requested:
                # A normal LinkedIn search mixes ATS and Easy Apply; ask once
                # more with the Easy Apply filter so the apply attempt has
                # real candidates, then put those cards first.
                easy_cards = self._search_cards(
                    query=query,
                    limit=intent.limit,
                    broad=True,
                    easy_apply=True,
                    posted_within_days=posted_days,
                )
                cards = _merge_cards(easy_cards, cards)
            self._last_jobs[chat_id] = tuple(cards)
            self._last_search_empty[chat_id] = not bool(cards)
            if not cards:
                self._send(
                    "Tentei o LinkedIn em modo amplo e ainda não veio nada. "
                    "Posso tentar Google/ATS e publicações no próximo passo.",
                    message,
                )
                if posts_requested:
                    self._send(
                        self._render_posts(posts_query, self._search_posts(posts_query)),
                        message,
                    )
                return
            self._send(self._render_cards(cards), message)
            if posts_requested:
                self._send(
                    self._render_posts(posts_query, self._search_posts(posts_query)),
                    message,
                )
            if intent.apply_requested:
                candidates = [
                    card for card in cards if _is_easy_apply_card(card)
                ][:5]
                if not candidates:
                    external = [
                        card
                        for card in cards
                        if _card_value(card, "channel")
                        in {"external_ats", "gupy"}
                    ][:3]
                    if external:
                        self._send(
                            "Encontrei vagas, mas nenhuma com Easy Apply. Vou "
                            "tentar preencher o formulário externo da primeira; "
                            "nada será enviado sem confirmação.",
                            message,
                        )
                        self._prepare_card(
                            external[0],
                            message,
                            answers=answers,
                            force_ats=True,
                        )
                        return
                    self._send(
                        "Encontrei vagas, mas nenhuma com Easy Apply nem link "
                        "externo. Posso fazer uma nova busca.",
                        message,
                    )
                    return
                self._send(
                    f"Vou tentar preparar até {len(candidates)} vaga(s) Easy "
                    "Apply; paro no formulário e nada é enviado sem confirmação.",
                    message,
                )
                for index, target in enumerate(candidates, start=1):
                    if index > 1:
                        self._send(
                            f"Tentando a próxima Easy Apply ({index}/{len(candidates)})...",
                            message,
                        )
                    if self._prepare_card(target, message, notify_failure=True, answers=answers):
                        return
                    if self._last_prepare_reason in {
                        "unknown_required_question",
                        "captcha",
                        "login",
                        "checkpoint",
                    }:
                        if not self._pending_questions.get(chat_id):
                            self._send(
                                "Parei aqui porque essa vaga exige uma resposta "
                                "sua. A pergunta está acima; não vou chutar nem "
                                "enviar.",
                                message,
                            )
                        return
                self._send(
                    "Tentei as vagas Easy Apply encontradas, mas nenhuma abriu "
                    "formulário. Os cards acima continuam disponíveis.",
                    message,
                )
            return
        if intent.action == "monitor":
            self._send(
                "Ok! Vou verificar as vagas recentes e te trago os cards.",
                message,
            )
            query = self._operator_search_intent(chat_id)
            posts_requested = bool(
                re.search(
                    r"\b(publica|publicacao|publicacoes|post|posts|"
                    r"conteudo|content)\b",
                    fold_text(question),
                )
            )
            cards = self._search_cards(
                query=query,
                broad=True,
                posted_within_days=7,
            )
            if not cards:
                self._send(
                    "Nada nos últimos 7 dias; ampliando a janela para 30 dias.",
                    message,
                )
                cards = self._search_cards(
                    query=query,
                    broad=True,
                    posted_within_days=30,
                )
            posts_query = self._posts_query(query, chat_id)
            self._last_jobs[chat_id] = tuple(cards)
            self._last_search_empty[chat_id] = not bool(cards)
            self._send(self._render_cards(cards), message)
            if posts_requested:
                self._send(
                    self._render_posts(posts_query, self._search_posts(posts_query)),
                    message,
                )
            return
        cards = self._last_jobs.get(chat_id) or ()
        if not cards:
            self._send("Ok! Vou buscar e preparar a candidatura; aguarde.", message)
            cards = self._search_cards(
                query=self._operator_search_intent(chat_id),
                broad=True,
                posted_within_days=7,
            )
            if not cards:
                self._send(
                    "Nada nos últimos 7 dias; ampliando a busca para 30 dias.",
                    message,
                )
                cards = self._search_cards(
                    query=self._operator_search_intent(chat_id),
                    broad=True,
                    posted_within_days=30,
                )
            self._last_jobs[chat_id] = tuple(cards)
        selected = self._select_jobs(intent.targets, cards)
        if not selected:
            wants_next = any(
                str(target).strip().lower()
                in {"next", "proxima", "próxima", "seguinte"}
                for target in intent.targets
            )
            if wants_next:
                self._send(
                    "Todas as vagas deste lote já foram enviadas ou estão "
                    "aguardando você. Quer que eu busque novas? Use "
                    "`monitora vagas`.",
                    message,
                )
            else:
                self._send(PERSONAL_OPS_NO_MATCH_TEXT, message)
            return
        queue = list(selected)
        try:
            start_index = list(cards).index(queue[0])
        except ValueError:
            start_index = 0
        for card in list(cards)[start_index + 1:]:
            if card not in queue:
                queue.append(card)
            if len(queue) >= 3:
                break

        targets = tuple(str(item).strip().lower() for item in intent.targets)
        batch_mode = "all" in targets
        auto_submit = bool(
            getattr(self.config, "personal_ops_auto_submit", False)
        )
        blocked: list[tuple[Any, str]] = []
        sent_count = 0
        previous_failed = False

        for position, card in enumerate(queue, start=1):
            if position > 1 and previous_failed:
                self._send(
                    f"Essa não abriu; tentando a próxima ({position}/{len(queue)}).",
                    message,
                )
            previous_failed = False
            if self._prepare_card(
                card,
                message,
                notify_failure=False,
                answers=answers,
                skip_dead=True,
            ):
                sent_count += 1
                if batch_mode and auto_submit:
                    continue
                return
            reason = self._last_prepare_reason
            if reason in {
                "unknown_required_question",
                "missing_profile_value",
            }:
                # Stop the batch and ask; after the answers the retry resumes
                # and can reach the next card.  The page stays open in the
                # shared browser so the operator can see the form.
                self._start_pending_questions(
                    card,
                    _card_value(card, "url", "job_url", "href"),
                    _card_value(card, "title"),
                    self._last_unknown_fields,
                    message,
                    answers,
                )
                return
            if reason in _HUMAN_ACTION_REASONS:
                if batch_mode and reason in {
                    "login",
                    "password",
                    "password_required",
                    "two_factor",
                }:
                    self._ask_password(card, reason, message, answers)
                    blocked.append((card, reason))
                    previous_failed = True
                    continue
                if reason == "captcha":
                    self._ask_captcha(card, message, answers)
                else:
                    self._ask_password(card, reason, message, answers)
                return
            if reason in _DEAD_APPLY_REASONS:
                if position < len(queue):
                    title = _card_value(card, "title") or "a vaga"
                    self._send(
                        f"{title}: não abriu formulário; seguindo para a "
                        "próxima.",
                        message,
                    )
                previous_failed = True
                continue
            if self._last_prepare_error_text:
                self._send(self._last_prepare_error_text, message)
                return
            self._ask_prepare_decision(
                card, reason or "unexpected", message, answers
            )
            return
        if blocked:
            # Keep the last blocked card retryable with a natural "tenta de
            # novo" even if a later card succeeded and cleared _failed_cards.
            self._failed_cards[chat_id] = blocked[-1][0]
            self._failed_answers[chat_id] = dict(answers or {})
            titles = [
                _card_value(item, "title") or "a vaga"
                for item, _reason in blocked[:3]
            ]
            more = len(blocked) - len(titles)
            lines = [
                "Parei em "
                + str(len(blocked))
                + " vaga(s) que precisam de login/senha:"
            ]
            lines.extend(f"• {title}" for title in titles)
            if more > 0:
                lines.append(f"• e mais {more}")
            lines.append(
                "Elas ficaram salvas; use “tenta de novo” para retomar."
            )
            self._send("\n".join(lines), message)
        if sent_count and batch_mode:
            self._send(
                f"Lote concluído: {sent_count} candidatura(s) "
                "preparada(s)/enviada(s).",
                message,
            )
            return
        if sent_count:
            return
        suffix = (
            " Se quiser insistir em alguma, diga `tenta ats`."
            if self._failed_cards.get(chat_id)
            else ""
        )
        self._send(
            "Tentei as vagas deste lote e nenhuma abriu formulário. "
            "Quer que eu busque novas? Use `monitora vagas`." + suffix,
            message,
        )

    def _call_prepare(
        self,
        job_url: str,
        answers: Optional[Mapping[str, str]],
        profile: Optional[Mapping[str, str]] = None,
    ) -> Any:
        kwargs: dict[str, Any] = {}
        if profile:
            kwargs["profile"] = profile
        if answers:
            kwargs["answers"] = answers
        try:
            return self._personal.prepare(job_url, **kwargs)
        except TypeError:
            # Injected adapters/older clients may accept only answers or only
            # the bare URL.  Degrade without losing the explicit answers.
            if answers:
                try:
                    return self._personal.prepare(job_url, answers=answers)
                except TypeError:
                    pass
            return self._personal.prepare(job_url)

    def _prepare_card(
        self,
        card: Any,
        message: Mapping[str, Any],
        *,
        notify_failure: bool = True,
        answers: Optional[Mapping[str, str]] = None,
        force_ats: bool = False,
        skip_dead: bool = False,
        quiet: bool = False,
    ) -> bool:
        chat_id = str(self.config.group_id)
        self._last_prepare_reason = ""
        self._last_prepare_error_text = ""
        self._last_unknown_fields = ()
        self._failed_cards.pop(chat_id, None)
        self._failed_answers.pop(chat_id, None)
        job_url = _card_value(card, "url", "job_url", "href")
        if not job_url:
            if notify_failure:
                self._send(PERSONAL_OPS_NO_MATCH_TEXT, message)
            return False
        key = _job_key(job_url)
        durable_applied = False
        if self._opportunities is not None:
            try:
                durable_applied = bool(self._opportunities.is_applied(key))
            except Exception:  # noqa: BLE001
                durable_applied = False
        if durable_applied:
            self._applied_urls.add(key)
        if key in self._applied_urls:
            if notify_failure:
                self._send(
                    "Essa já foi aplicada; não vou enviar de novo. "
                    "Diga “próxima” para seguir.",
                    message,
                )
            return False
        self._last_prepared_url = key
        channel = _card_value(card, "channel").lower()
        is_ats = force_ats or channel in {"external_ats", "gupy"}
        effective: dict[str, str] = self._profile_values()
        if answers:
            # Durable profile values win over older chat answers (e.g. 9 years
            # of Python and English cover letter instead of a stale 6y/PT-BR).
            for key, value in answers.items():
                if not effective.get(key):
                    effective[key] = value
        try:
            prepared = self._prepare_via(
                card, job_url, channel, is_ats, effective
            )
        except PersonalOpsError as exc:
            self._log_personal_error(exc)
            reason = str(getattr(exc, "reason", "") or "")
            self._last_prepare_reason = reason or str(
                getattr(exc, "kind", "") or ""
            )
            unknown = tuple(getattr(exc, "unknown_fields", ()) or ())
            self._last_unknown_fields = unknown
            if reason in {
                "unknown_required_question",
                "missing_profile_value",
            }:
                # Long forms are fine: fill everything known, then ask the
                # operator only for the required fields we cannot derive.
                if notify_failure or quiet:
                    self._start_pending_questions(
                        card,
                        job_url,
                        _card_value(card, "title"),
                        unknown,
                        message,
                        effective,
                    )
                return False
            if reason == "captcha":
                if notify_failure or quiet:
                    self._ask_captcha(card, message, effective)
                return False
            if not is_ats and reason in {"no_easy_apply", "ambiguous_state"}:
                if notify_failure:
                    label = _REASON_LABELS.get(reason, "formulário não abriu")
                    self._send(
                        f"O Easy Apply não abriu ({label}); vou tentar o "
                        "formulário externo desta vaga.",
                        message,
                    )
                return self._prepare_card(
                    card,
                    message,
                    notify_failure=notify_failure,
                    answers=effective,
                    force_ats=True,
                    skip_dead=skip_dead,
                )
            if reason in {
                "login",
                "two_factor",
                "password",
                "password_required",
            }:
                if notify_failure or quiet:
                    self._ask_password(card, reason, message, effective)
                return False
            if exc.kind in {
                "not_configured",
                "unauthorized",
                "forbidden",
                "timeout",
                "network",
                "unavailable",
                "server",
                "rate_limit",
                "expired",
                "not_found",
                "invalid_request",
                "invalid_response",
                "too_large",
                "redirect",
            }:
                self._last_prepare_error_text = _personal_error_text(exc)
                if notify_failure:
                    self._send(self._last_prepare_error_text, message)
                return False
            if is_ats or reason in {
                "external_apply_not_found",
                "external_apply_url_invalid",
                "channels_disabled",
            }:
                # Keep the last dead card so a natural "tenta ats" can still
                # insist on it, even when the queue auto-skips to the next.
                self._failed_cards[chat_id] = card
                self._failed_answers[chat_id] = dict(effective)
                if self._opportunities is not None:
                    try:
                        self._opportunities.mark_skipped(
                            _job_key(job_url)
                        )
                    except Exception:  # noqa: BLE001
                        pass
                if notify_failure and not skip_dead:
                    if bool(
                        getattr(
                            self.config,
                            "personal_ops_auto_submit",
                            False,
                        )
                    ):
                        self._send(
                            f"{_card_value(card, 'title') or 'Essa vaga'}: "
                            "não encontrei formulário; pulei sem enviar.",
                            message,
                        )
                    else:
                        self._ask_prepare_decision(
                            card, reason, message, effective
                        )
                return False
            if notify_failure and not skip_dead:
                if bool(
                    getattr(
                        self.config, "personal_ops_auto_submit", False
                    )
                ):
                    self._send(
                        self._last_prepare_error_text
                        or PERSONAL_OPS_GENERIC_ERROR_TEXT,
                        message,
                    )
                else:
                    self._ask_prepare_decision(
                        card, reason or exc.kind, message, effective
                    )
            return False
        except Exception:  # noqa: BLE001 - adapters must not break polling
            self._logger.warning("personal-ops linkedin failed kind=unexpected")
            self._last_prepare_error_text = PERSONAL_OPS_GENERIC_ERROR_TEXT
            if notify_failure and not skip_dead:
                if bool(
                    getattr(self.config, "personal_ops_auto_submit", False)
                ):
                    self._send(PERSONAL_OPS_GENERIC_ERROR_TEXT, message)
                else:
                    self._ask_prepare_decision(
                        card,
                        self._last_prepare_reason or "unexpected",
                        message,
                        effective,
                    )
            return False

        token = str(getattr(prepared, "confirmation_token", "") or "").strip()
        if token:
            self._failed_cards.pop(chat_id, None)
            self._failed_answers.pop(chat_id, None)
            title = _card_value(card, "title") or _card_value(prepared, "title")
            self._set_pending(
                chat_id,
                token,
                job_url=job_url,
                title=title,
                kind="ats" if is_ats else "linkedin",
            )
            if not quiet:
                self._send(self._render_review(card, prepared), message)
            if bool(
                getattr(self.config, "personal_ops_auto_submit", False)
            ):
                # "Manda bala": the operator opted out of /confirmar + token.
                # CAPTCHA/password already stopped the flow before a token.
                if not quiet:
                    self._send(
                        "Formulário pronto. Enviando automaticamente; só paro "
                        "em CAPTCHA ou senha.",
                        message,
                    )
                self._handle_confirm(token, message, quiet=quiet)
                return True
            if not quiet:
                self._send(self._render_preview(card, prepared), message)
            return True
        if bool(getattr(prepared, "preview_ready", False)):
            if notify_failure:
                self._send(PERSONAL_OPS_NO_TOKEN_TEXT, message)
            return False
        reason = str(getattr(prepared, "reason", "") or "preview_missing")
        self._last_prepare_reason = reason
        if notify_failure:
            if reason == "captcha":
                self._ask_captcha(card, message, effective)
            elif reason in _HUMAN_ACTION_REASONS:
                self._ask_password(card, reason, message, effective)
            else:
                self._ask_prepare_decision(card, reason, message, effective)
        return False

    def _prepare_via(
        self,
        card: Any,
        job_url: str,
        channel: str,
        is_ats: bool,
        answers: Optional[Mapping[str, str]],
        profile: Optional[Mapping[str, str]] = None,
    ) -> Any:
        if not is_ats:
            return self._call_prepare(job_url, answers, profile)
        prepare_ats = getattr(self._personal, "prepare_ats", None)
        if not callable(prepare_ats):
            raise PersonalOpsError(
                "conflict", 409, reason="external_apply_not_found"
            )
        merged = dict(profile or {})
        merged.update(answers or {})
        return prepare_ats(
            job_url,
            channel=channel or "external_ats",
            profile=merged,
        )

    def _ask_captcha(
        self,
        card: Any,
        message: Mapping[str, Any],
        answers: Optional[Mapping[str, str]] = None,
    ) -> None:
        chat_id = str(self.config.group_id)
        self._failed_cards[chat_id] = card
        self._failed_answers[chat_id] = dict(answers or {})
        review = self._render_review(card)
        self._send(
            review
            + "\n\nCAPTCHA detectado: preciso que você resolva o "
            "“Verify you are human” no browser para eu prosseguir. "
            "Não é token do Telegram. O formulário ficou aberto; depois de "
            "resolver, mande `continuar` uma vez.",
            message,
        )

    def _ask_password(
        self,
        card: Any,
        reason: str,
        message: Mapping[str, Any],
        answers: Optional[Mapping[str, str]] = None,
    ) -> None:
        chat_id = str(self.config.group_id)
        self._failed_cards[chat_id] = card
        self._failed_answers[chat_id] = dict(answers or {})
        title = _card_value(card, "title") or "a vaga"
        self._send(
            self._render_review(card)
            + f"\n\nA página pediu login/senha ({title}); a sessão pode ter "
            "expirado. A aba ficou aberta no browser compartilhado. Resolva "
            "nela ou me envie a senha; não vou adivinhar. Nada foi enviado.",
            message,
        )

    def _ask_prepare_decision(
        self,
        card: Any,
        reason: str,
        message: Mapping[str, Any],
        answers: Optional[Mapping[str, str]] = None,
    ) -> None:
        chat_id = str(self.config.group_id)
        self._failed_cards[chat_id] = card
        self._failed_answers[chat_id] = dict(answers or {})
        title = _card_value(card, "title") or "a vaga"
        label = _REASON_LABELS.get(reason, reason or "formulário não abriu")
        lines = [
            f"Não consegui concluir {title} ({label}). Nada foi enviado.",
            "O que você quer fazer?",
        ]
        if reason in {"external_apply_not_found", "external_apply_url_invalid"}:
            lines.append(
                "1) `tenta ats` — abrir a página da empresa e procurar o formulário"
            )
            lines.append(
                "2) me mande o link direto do formulário (Gupy/Greenhouse/Lever)"
            )
        else:
            lines.append("1) `tenta ats` — tentar o formulário externo")
            lines.append("2) `tenta de novo` — reabrir o formulário")
            lines.append("3) `aplica <n>` — escolher outra vaga")
        if reason == "navigation_failed":
            lines.append(
                "Se a página tiver CAPTCHA ou verificação humana, conclua no "
                "browser e use `continuar`."
            )
        lines.append("4) `cancela` — descartar esta vaga")
        self._send("\n".join(lines), message)

    # -- pending application questions ----------------------------------- #
    def _handle_pending_answer(
        self, text: str, message: Mapping[str, Any], user_id: int
    ) -> bool:
        """Consume one operator answer for the active pending question flow.

        Returns ``True`` when the message belongs to the flow (including an
        invalid answer that was rejected with a prompt).  An expired flow is
        forgotten and the message falls back to normal routing.
        """

        chat_id = str(self.config.group_id)
        flow = self._pending_questions.get(chat_id)
        if flow is None:
            return False
        if self._clock() - flow.created_at > PENDING_QUESTION_TTL_SECONDS:
            self._pending_questions.pop(chat_id, None)
            return False

        folded = fold_text(text).strip()
        if folded in {
            "cancela",
            "cancelar",
            "cancel",
            "para",
            "parar",
            "stop",
            "deixa pra depois",
            "depois",
        }:
            self._pending_questions.pop(chat_id, None)
            self._send(
                "Ok, cancelei as perguntas pendentes. Nada foi enviado.",
                message,
            )
            return True
        if not self._rate_ok(user_id, message):
            return True
        if flow.index >= len(flow.questions):
            self._pending_questions.pop(chat_id, None)
            return False

        question = flow.questions[flow.index]
        value = _interpret_question_answer(question, text)
        if value is None:
            self._send(self._question_prompt(flow, invalid=True), message)
            return True

        key = _question_answer_key(question.label)
        flow.answers[key] = value
        self._remember_pending_answer(chat_id, key, value)
        for canonical in _canonical_answer_keys(question.label):
            flow.answers[canonical] = value
            # Persist the operator's own contact data in the dedicated
            # profile store (the PII-free memory rejects e-mail/phone by
            # design).  Future forms then fill without asking again.
            self._profile_set(canonical, value)
            self._remember_pending_answer(chat_id, canonical, value)
        flow.index += 1
        flow.created_at = self._clock()
        if flow.index < len(flow.questions):
            self._send(self._question_prompt(flow), message)
            return True

        self._pending_questions.pop(chat_id, None)
        answers = self._operator_answers(chat_id)
        answers.update(flow.answers)
        card = flow.card or {"url": flow.job_url, "title": flow.title}
        self._send(
            "Respostas guardadas. Vou reenviar ao mesmo formulário; nada será "
            "enviado sem confirmação.",
            message,
        )
        self._prepare_card(card, message, answers=answers)
        return True

    def _question_prompt(
        self, flow: PendingQuestionFlow, *, invalid: bool = False
    ) -> str:
        question = flow.questions[flow.index]
        total = len(flow.questions)
        lines: list[str] = []
        if invalid:
            lines.append("Não entendi essa resposta.")
        lines.append(f"Pergunta {flow.index + 1}/{total}: {question.label}")
        if question.options:
            options = " / ".join(question.options)
            if question.options == ("Yes", "No"):
                options += " (Sim / Não)"
            lines.append("Responda: " + options)
        else:
            lines.append("Responda com o texto da sua resposta.")
        lines.append(
            "Nada foi enviado; responda para eu continuar o mesmo formulário."
        )
        return "\n".join(lines)

    def _profile_values(self) -> dict[str, str]:
        if self._profile is None:
            return {}
        try:
            return dict(self._profile.get_all())
        except Exception:  # noqa: BLE001 - profile is best-effort
            return {}

    def _profile_set(self, key: str, value: str) -> bool:
        if self._profile is None:
            return False
        try:
            self._profile.set(key, value)
            return True
        except Exception:  # noqa: BLE001 - never log the value
            return False

    def _remember_pending_answer(
        self, chat_id: str, key: str, value: str
    ) -> None:
        if self._memory is None:
            return
        try:
            self._memory.remember(
                chat_id,
                "fact",
                key,
                value,
                tags=("operator_answer", "linkedin", "pending_question"),
                source="telegram",
                confidence=0.95,
            )
        except Exception:  # noqa: BLE001 - memory is best-effort and PII-safe
            self._logger.debug("pending answer memory write skipped")

    def _start_pending_questions(
        self,
        card: Any,
        job_url: str,
        title: str,
        unknown_fields: Sequence[str],
        message: Mapping[str, Any],
        answers: Optional[Mapping[str, str]] = None,
    ) -> None:
        chat_id = str(self.config.group_id)
        questions: list[PendingQuestion] = []
        seen: set[str] = set()
        for raw in unknown_fields:
            label = str(raw or "").strip()
            if not label:
                continue
            key = _question_answer_key(label)
            if not key or key in seen:
                continue
            seen.add(key)
            questions.append(
                PendingQuestion(label=label, options=_question_options(label))
            )
        if not questions:
            self._send(
                "A vaga pediu uma resposta obrigatória, mas não consegui "
                "identificar a pergunta. Nada foi enviado.",
                message,
            )
            return
        flow = PendingQuestionFlow(
            job_url=str(job_url or ""),
            title=str(title or ""),
            card=card,
            questions=questions,
            answers=dict(answers or {}),
            index=0,
            created_at=self._clock(),
        )
        self._pending_questions[chat_id] = flow
        name = str(title or "").strip() or "A vaga"
        self._send(
            f"{name}: preciso de {len(questions)} resposta(s) sua(s). "
            "Vou perguntar uma por vez e nada será enviado sem confirmação.",
            message,
        )
        self._send(self._question_prompt(flow), message)

    def _search_cards(
        self,
        query: str = "",
        limit: Optional[int] = None,
        *,
        broad: bool = False,
        easy_apply: bool = False,
        posted_within_days: int = 0,
    ) -> list[Any]:
        kwargs: dict[str, Any] = {}
        if query:
            kwargs["query"] = query
        if limit is not None:
            kwargs["limit"] = int(limit)
        if broad:
            kwargs["broad"] = True
        if easy_apply:
            kwargs["easy_apply"] = True
        if posted_within_days and posted_within_days > 0:
            kwargs["posted_within_days"] = int(posted_within_days)
        if kwargs:
            cards = self._personal.search(**kwargs)
        else:
            cards = self._personal.search()
        if cards is None:
            return []
        if not isinstance(cards, (list, tuple)):
            try:
                cards = list(cards)
            except TypeError:
                raise PersonalOpsError("invalid_response") from None
        return list(cards)[:PERSONAL_OPS_CARDS]

    def _posts_query(self, query: str, chat_id: str) -> str:
        """Prefer the durable role intent when the chat text has command noise."""

        durable = self._operator_search_intent(chat_id)
        folded = fold_text(query)
        noisy = len(str(query or "").split()) > 7 or bool(
            re.search(
                r"\b(continue|continuar|procurando|aba|filtrar|pelas|mais|"
                r"mes|publicacoes|publicacao|posts?)\b",
                folded,
            )
        )
        if durable and noisy:
            return durable
        return query

    def _search_posts(
        self, query: str, *, limit: int = 5
    ) -> list[Any]:
        finder = getattr(self._personal, "search_posts", None)
        if not callable(finder):
            return []
        try:
            posts = finder(query, limit=limit, posted_within_days=30)
        except PersonalOpsError as exc:
            self._log_personal_error(exc)
            return []
        except Exception:  # noqa: BLE001 - posts are evidence, never fatal
            self._logger.warning("personal-ops posts search failed")
            return []
        if posts is None:
            return []
        try:
            return list(posts)[:limit]
        except TypeError:
            return []

    def maybe_run_freelancer(self) -> bool:
        """Proactively send new Freelancer projects and bid updates."""

        monitor = self._freelancer
        if monitor is None:
            return False
        try:
            return bool(monitor.maybe_run())
        except Exception:  # noqa: BLE001 - polling must survive
            self._logger.warning("freelancer monitor failed")
            return False

    def maybe_run_digest(self) -> bool:
        """Proactively send new opportunities on the configured clock."""

        if (
            not bool(getattr(self.config, "personal_ops_digest_enabled", False))
            or self._personal is None
        ):
            return False
        now = time.time()
        interval = max(
            1800,
            int(
                getattr(
                    self.config,
                    "personal_ops_digest_interval_seconds",
                    7200,
                )
            ),
        )
        if self._last_digest_at and now - self._last_digest_at < interval:
            return False
        chat_id = str(self.config.group_id)
        query = self._operator_search_intent(chat_id) or "python backend ai remote latam"
        try:
            cards = self._search_cards(
                query=query, broad=True, posted_within_days=30
            )
        except Exception:  # noqa: BLE001 - digest must never break polling
            # Retry sooner than the full interval after a transient failure.
            self._last_digest_at = now - interval + 300
            return False
        self._last_digest_at = now
        limit = max(
            1,
            min(
                10,
                int(
                    getattr(
                        self.config, "personal_ops_digest_limit", 5
                    )
                ),
            ),
        )
        fresh: list[Any] = []
        for card in cards:
            url = _card_value(card, "url", "job_url", "href")
            if not url or _is_post_url(url):
                continue
            if _job_key(url) in self._applied_urls:
                continue
            if self._opportunities is not None:
                try:
                    status = self._opportunities.status(url)
                except Exception:  # noqa: BLE001
                    status = ""
                if status in {"applied", "seen", "skipped", "failed"}:
                    continue
            fresh.append(card)
            if len(fresh) >= limit:
                break
        if not fresh:
            return False
        # Let the operator answer "aplica 1" without resending the links.
        self._last_jobs[chat_id] = tuple(fresh)
        lines = ["Ei, separei estas oportunidades novas:"]
        for index, card in enumerate(fresh, start=1):
            title = _card_value(card, "title", "role") or "Oportunidade"
            company = _card_value(card, "company", "company_name")
            suffix = f" — {company}" if company else ""
            lines.append(f"{index}. {title}{suffix}")
            url = _card_value(card, "url", "job_url", "href")
            if url:
                lines.append(f"   {url}")
        lines.append("Se quiser, diga “aplica 1” ou me mande outras oportunidades.")
        text = "\n".join(lines)[:3500]
        try:
            self._telegram.send_text(self.config.group_id, text)
        except Exception:  # noqa: BLE001 - retry on the next clock
            return False
        if self._opportunities is not None:
            try:
                self._opportunities.upsert_many(
                    fresh, status="seen", source="digest"
                )
            except Exception:  # noqa: BLE001
                pass
        return True

    def maybe_run_autopilot(self) -> bool:
        """Open LinkedIn and apply quietly, without narrating the search."""

        if (
            not bool(
                getattr(self.config, "personal_ops_autopilot_enabled", False)
            )
            or self._personal is None
        ):
            return False
        if self._pending_questions or self._pending:
            return False
        now = time.time()
        interval = max(
            300,
            int(
                getattr(
                    self.config,
                    "personal_ops_autopilot_interval_seconds",
                    3600,
                )
            ),
        )
        if self._last_autopilot_at and now - self._last_autopilot_at < interval:
            return False
        self._last_autopilot_at = now
        chat_id = str(self.config.group_id)
        query = self._operator_search_intent(chat_id) or (
            "python backend ai remote latam"
        )
        try:
            cards = self._search_cards(
                query=query, broad=True, posted_within_days=30
            )
        except Exception:  # noqa: BLE001 - retry on the next clock
            self._last_autopilot_at = now - interval + 300
            return False
        limit = max(
            1,
            min(
                10,
                int(
                    getattr(
                        self.config, "personal_ops_autopilot_limit", 3
                    )
                ),
            ),
        )
        queue: list[Any] = []
        for card in cards:
            url = _card_value(card, "url", "job_url", "href")
            if not url or _is_post_url(url):
                continue
            key = _job_key(url)
            if key in self._applied_urls:
                continue
            if self._opportunities is not None:
                try:
                    status = self._opportunities.status(url)
                except Exception:  # noqa: BLE001
                    status = ""
                if status in {"applied", "skipped", "failed"}:
                    continue
            queue.append(card)
            if len(queue) >= limit:
                break
        if not queue:
            return False
        self._last_jobs[chat_id] = tuple(queue)
        message: Mapping[str, Any] = {
            "chat": {"id": self.config.group_id},
        }
        any_prepared = False
        for card in queue:
            if self._pending_questions or self._pending:
                break
            prepared = self._prepare_card(
                card,
                message,
                notify_failure=False,
                skip_dead=True,
                quiet=True,
            )
            if self._pending_questions:
                return True
            if prepared:
                any_prepared = True
            if prepared and self._pending.get(chat_id):
                pending = self._pending[chat_id]
                self._send(self._pending_details_text(pending), message)
                return True
        return any_prepared

    def _pending_details_text(self, pending: PendingApplication) -> str:
        """Human-readable opportunity summary before the operator approves."""

        chat_id = str(self.config.group_id)
        card: Any = None
        for item in self._last_jobs.get(chat_id) or ():
            if _job_key(item) == _job_key(pending.job_url):
                card = item
                break
        title = (
            _card_value(card, "title", "role")
            or pending.title
            or "Oportunidade"
        )
        company = _card_value(card, "company", "company_name")
        location = _card_value(card, "location")
        salary = _card_value(card, "salary")
        channel = _card_value(card, "channel") or pending.kind
        lines = [
            "Detalhes da oportunidade:",
            f"• Vaga: {title}",
        ]
        if company:
            lines.append(f"• Empresa: {company}")
        if location:
            lines.append(f"• Local: {location}")
        if salary:
            lines.append(f"• Salário: {salary}")
        if channel:
            lines.append(f"• Canal: {channel}")
        if pending.job_url:
            lines.append(f"• Link: {pending.job_url}")
        lines.append("")
        lines.append("Quer que eu envie? Responda “envia” ou “pula”.")
        return "\n".join(lines)[:3500]

    def _handle_pending_application_reply(
        self,
        text: str,
        message: Mapping[str, Any],
    ) -> bool:
        """Natural yes/no for a prepared application (no token command)."""

        chat_id = str(self.config.group_id)
        pending = self._pending.get(chat_id)
        if pending is None:
            return False
        folded = fold_text(text).strip()
        if not folded:
            return False
        if re.search(
            r"\b(envia|enviar|manda|manda bala|pode enviar|confirmo|"
            r"sim|vai|aplica)\b",
            folded,
        ):
            self._handle_confirm(pending.token, message)
            return True
        if re.search(
            r"\b(pula|pular|proxima|proximo|nao|nao quero|cancela|"
            r"cancelar|descarta)\b",
            folded,
        ):
            self._pending.pop(chat_id, None)
            self._send(
                "Ok, pulei essa. Diga “monitora vagas” ou me mande outra.",
                message,
            )
            return True
        if re.search(r"\b(detalhes|detalhe|mais info|explica|me fala)\b", folded):
            self._send(self._pending_details_text(pending), message)
            return True
        return False

    def _select_jobs(self, targets: Sequence[str], cards: Sequence[Any]) -> list[Any]:
        available = list(cards)[:PERSONAL_OPS_CARDS]
        if not targets:
            return available[:1]
        selected: list[Any] = []
        for target in targets:
            item = str(target or "").strip().lower()
            if item == "all":
                candidates = available
            elif item == "this":
                candidates = available[:1]
            elif item.startswith("top:"):
                try:
                    limit = int(item[4:])
                except ValueError:
                    continue
                candidates = available[: max(0, limit)]
            elif item.isdigit():
                index = int(item) - 1
                candidates = [available[index]] if 0 <= index < len(available) else []
            elif item in {"next", "proxima", "próxima", "seguinte"}:
                failed = self._failed_cards.get(str(self.config.group_id))
                failed_key = _job_key(failed) if failed is not None else ""
                candidates = [
                    card
                    for card in available
                    if _job_key(card) not in self._applied_urls
                    and (not failed_key or _job_key(card) != failed_key)
                ][:1]
            else:
                candidates = []
            for candidate in candidates:
                if candidate not in selected:
                    selected.append(candidate)
        return selected

    def _set_pending(
        self,
        chat_id: str,
        token: str,
        *,
        job_url: str,
        title: str,
        kind: str = "linkedin",
    ) -> None:
        pending = PendingApplication(
            token=token,
            job_url=str(job_url or ""),
            title=str(title or ""),
            kind=str(kind or "linkedin"),
            created_at=float(self._clock()),
        )
        with self._pending_lock:
            self._pending[chat_id] = pending

    def _handle_confirm(
        self,
        argument: str,
        message: Mapping[str, Any],
        *,
        quiet: bool = False,
    ) -> None:
        chat_id = str(self.config.group_id)
        token = str(argument or "").strip()
        if not token or any(char.isspace() for char in token):
            self._send(CONFIRM_USAGE_TEXT, message)
            return
        outcome = "none"
        pending: Optional[PendingApplication] = None
        with self._pending_lock:
            current = self._pending.get(chat_id)
            if current is None:
                outcome = "none"
            elif self._clock() - current.created_at > PERSONAL_OPS_PENDING_TTL_SECONDS:
                self._pending.pop(chat_id, None)
                outcome = "expired"
            elif not hmac.compare_digest(
                current.token.encode("utf-8"), token.encode("utf-8")
            ):
                outcome = "invalid"
            else:
                pending = current
                self._pending.pop(chat_id, None)
                outcome = "ok"
        if outcome == "none":
            self._send(NO_PENDING_TEXT, message)
            return
        if outcome == "expired":
            self._send(EXPIRED_TOKEN_TEXT, message)
            return
        if outcome == "invalid":
            self._send(INVALID_TOKEN_TEXT, message)
            return
        assert pending is not None
        try:
            if pending.kind == "ats":
                result = self._personal.submit_ats(token)
            else:
                result = self._personal.submit(token)
        except PersonalOpsError as exc:
            self._log_personal_error(exc)
            if exc.kind == "expired":
                self._send(EXPIRED_TOKEN_TEXT, message)
            elif exc.kind == "conflict":
                # Reason-aware, no retry: the pending token is already gone.
                self._send(_personal_error_text(exc), message)
            elif exc.kind in {"invalid_request", "not_found"}:
                self._send(INVALID_TOKEN_TEXT, message)
            else:
                self._send(_personal_error_text(exc), message)
            return
        except Exception:  # noqa: BLE001 - adapters must not break polling
            self._logger.warning("personal-ops linkedin submit failed kind=unexpected")
            self._send(PERSONAL_OPS_GENERIC_ERROR_TEXT, message)
            return

        title = pending.title or "vaga"
        status = str(getattr(result, "status", "") or "")
        submitted = bool(getattr(result, "submitted", False)) or status == "submitted"
        uncertain = bool(getattr(result, "uncertain", False)) or status == "uncertain"
        if submitted:
            key = _job_key(pending.job_url)
            self._applied_urls.add(key)
            if self._opportunities is not None:
                try:
                    self._opportunities.upsert(
                        key,
                        title=title,
                        channel=pending.kind,
                        status="applied",
                        source="telegram",
                    )
                except Exception:  # noqa: BLE001
                    pass
            self._failed_cards.pop(chat_id, None)
            self._failed_answers.pop(chat_id, None)
            if not quiet:
                self._send(f"Candidatura enviada: {title}.", message)
        elif uncertain:
            self._send(
                "O envio pode ter acontecido, mas não consegui verificar. "
                "Não vou tentar de novo automaticamente; confira no LinkedIn.",
                message,
            )
        else:
            reason = str(getattr(result, "reason", "") or status)
            label = _REASON_LABELS.get(reason, "envio não confirmado")
            self._send(f"Candidatura não enviada ({label}). Nada foi enviado.", message)

    def _render_cards(self, cards: Sequence[Any]) -> str:
        if not cards:
            return PERSONAL_OPS_NO_JOBS_TEXT
        lines = [f"Vagas encontradas ({len(cards[:PERSONAL_OPS_CARDS])}):"]
        for index, card in enumerate(cards[:PERSONAL_OPS_CARDS], start=1):
            title = _card_value(card, "title", "role") or "Vaga sem título"
            company = _card_value(card, "company", "company_name") or "empresa não informada"
            lines.append(f"{index}. {title} — {company}")
            channel = _card_value(card, "channel")
            channel_label = {
                "linkedin_easy_apply": "Easy Apply",
                "gupy": "Gupy",
                "external_ats": "ATS externo",
                "email": "e-mail",
                "web_post": "Publicação",
            }.get(channel, "")
            if not channel_label and _card_flag(card, "easy_apply"):
                channel_label = "Easy Apply"
            details = [
                _card_value(card, "location", "place"),
                "remoto" if _card_flag(card, "remote") else "",
                channel_label,
                _card_value(card, "salary", "salary_text"),
            ]
            details = [detail for detail in details if detail]
            if details:
                lines.append("   " + " · ".join(details))
            url = _card_value(card, "url", "job_url", "href")
            if url:
                lines.append(f"   {url}")
        lines.append("Para aplicar: `aplica 2` ou `aplica 2 e 4`.")
        return "\n".join(lines)

    def _render_posts(self, query: str, posts: Sequence[Any]) -> str:
        if not posts:
            return (
                "Não achei publicações recentes com evidência para "
                f"“{query}”. Posso tentar outra fonte."
            )
        lines = [
            f"Publicações recentes (LinkedIn, janela 7–30 dias) para “{query}”:"
        ]
        for index, card in enumerate(posts[:5], start=1):
            title = _card_value(card, "title") or "Publicação"
            company = _card_value(card, "company")
            suffix = f" — {company}" if company else ""
            lines.append(f"{index}. {title}{suffix}")
            url = _card_value(card, "url", "job_url", "href")
            if url:
                lines.append(f"   {url}")
        lines.append(
            "Abra o post para ver contato/instruções. Não envio e-mail sem "
            "endereço explícito."
        )
        return "\n".join(lines)

    def _render_review(self, card: Any, prepared: Any = None) -> str:
        """Short, masked summary of what the bot is about to submit."""

        title = _card_value(card, "title") or _card_value(
            prepared, "title"
        ) or "vaga"
        channel = _card_value(prepared, "channel") or _card_value(
            card, "channel"
        )
        channel_label = {
            "external_ats": "ATS externo",
            "gupy": "Gupy",
            "linkedin_easy_apply": "Easy Apply",
        }.get(channel, "formulário")
        hints: dict[str, str] = {}
        salary = ""
        contract = ""
        if self._profile is not None:
            try:
                hints = self._profile.masked()
                salary = str(self._profile.get("salary_expectation") or "").strip()
                contract = str(self._profile.get("contract_type") or "").strip()
            except Exception:  # noqa: BLE001
                hints = {}
        lines = [f"Review rápido — {title} ({channel_label})"]
        for key, label in (
            ("full_name", "Nome"),
            ("email", "E-mail"),
            ("phone", "Telefone"),
            ("linkedin", "LinkedIn"),
        ):
            hint = hints.get(key, "")
            if hint:
                lines.append(f"• {label}: {hint}")
        if salary:
            lines.append(
                "• Salário: " + salary + (f" ({contract})" if contract else "")
            )
        if prepared is not None:
            filled = _card_texts(prepared, "filled_fields")
            if filled:
                lines.append("• Preenchido: " + ", ".join(filled[:6]))
            resume = _card_value(prepared, "selected_resume")
            if resume:
                lines.append(f"• Currículo: {resume}")
        return "\n".join(lines)

    def _render_preview(self, card: Any, prepared: Any) -> str:
        title = _card_value(card, "title") or _card_value(prepared, "title") or "vaga"
        company = _card_value(card, "company") or _card_value(prepared, "company")
        location = _card_value(card, "location") or _card_value(prepared, "location")
        lines = ["Prévia da candidatura (nada foi enviado ainda):", f"{title}"]
        if company:
            lines.append(company)
        if location:
            lines.append(location)
        channel = _card_value(prepared, "channel") or _card_value(card, "channel")
        channel_label = {
            "external_ats": "ATS externo",
            "gupy": "Gupy",
            "linkedin_easy_apply": "Easy Apply",
        }.get(channel, "")
        if channel_label:
            lines.append(f"Canal: {channel_label}")
        resume = _card_value(prepared, "selected_resume")
        if resume:
            lines.append(f"Currículo: {resume}")
        filled = _card_texts(prepared, "filled_fields")
        if filled:
            lines.append("Campos preenchidos: " + ", ".join(filled))
        pending = _card_texts(prepared, "unknown_fields")
        if pending:
            lines.append("Revisar: " + ", ".join(pending))
        token = str(getattr(prepared, "confirmation_token", "") or "")
        minutes = PERSONAL_OPS_PENDING_TTL_SECONDS // 60
        lines.append(f"Confirme em até {minutes} min com: `/confirmar {token}`")
        lines.append("O token é de uso único.")
        return "\n".join(lines)

    def _prepared_failure_text(self, prepared: Any) -> str:
        reason = str(getattr(prepared, "reason", "") or "")
        label = _REASON_LABELS.get(reason, "precisa de revisão manual")
        unknown = _card_texts(prepared, "unknown_fields")
        details = f": {', '.join(unknown[:3])}" if unknown else ""
        return (
            f"Não consegui preparar a candidatura ({label}{details}). "
            "Nada foi enviado."
        )

    def _log_personal_error(self, exc: PersonalOpsError) -> None:
        reason = str(getattr(exc, "reason", "") or "")
        expected = reason in {
            "unknown_required_question",
            "missing_profile_value",
            "captcha",
            "login",
            "two_factor",
            "checkpoint",
            "no_easy_apply",
            "external_apply_not_found",
            "external_apply_url_invalid",
        }
        log = self._logger.info if expected else self._logger.warning
        log(
            "personal-ops linkedin failed kind=%s status=%s reason=%s",
            exc.kind,
            exc.status,
            reason or "-",
        )

    # -- media ----------------------------------------------------------- #
    def _answer_media(self, media_ref: Any, message: Mapping[str, Any]) -> None:
        """Normalize media to text and send it through the same LLM path."""
        try:
            normalized = self._media.normalize_message(
                media_ref,
                message,
                telegram=self._telegram,
            )
        except MediaError as exc:
            self._logger.info("media rejected kind=%s", exc.kind)
            self._send(exc.friendly, message)
            return
        except Exception:  # noqa: BLE001 - never expose adapter/path details
            self._logger.warning("media normalization failed")
            self._send("Não consegui processar essa mídia agora. Tente de novo.", message)
            return
        question = normalized.prompt_text()
        self._answer(
            question,
            message,
            max_chars=self.config.media_max_text_chars,
            history_text=normalized.history_text(),
        )

    # -- LLM ------------------------------------------------------------- #
    def _answer(
        self,
        raw_question: str,
        message: Mapping[str, Any],
        *,
        max_chars: Optional[int] = None,
        history_text: Optional[str] = None,
    ) -> None:
        question = scope.sanitize_user_text(
            raw_question, max_chars or self.config.max_input_chars
        )
        if not question:
            self._send(ASK_USAGE, message)
            return
        decision = scope.assess(question)
        if not decision.allowed:
            self._logger.info("scope refused reason=%s", decision.reason)
            self._send(decision.refusal, message)
            return

        chat_id = self.config.group_id
        if self._orchestrator is not None:
            try:
                handled = self._orchestrator.handle(question, chat_id=chat_id)
            except Exception:  # noqa: BLE001
                self._logger.warning("orchestrator failed")
                handled = None
            if handled:
                self._remember_turn(chat_id, history_text or question)
                try:
                    self._store.append_turn(chat_id, history_text or question, handled)
                except Exception:  # noqa: BLE001
                    self._logger.warning("history write failed")
                self._send(handled, message)
                return

        memory_block = ""
        if self._memory is not None:
            try:
                recent = self._memory.context(
                    chat_id,
                    "",
                    limit=6,
                    max_chars=self.config.memory_context_chars,
                )
                matched = self._memory.context(
                    chat_id,
                    question,
                    limit=4,
                    max_chars=self.config.memory_context_chars,
                )
                memory_block = recent or matched
                if matched and matched != recent:
                    memory_block = f"{recent}\n{matched}".strip()
            except Exception:  # noqa: BLE001
                self._logger.warning("memory context failed")
        persona_block = self._persona_block
        if self._memory is not None:
            try:
                overrides = self._memory.search(
                    chat_id, "persona_style", kinds={"preference"}, limit=1
                )
                if overrides:
                    persona_block = (
                        f"{persona_block}\n\nAjuste explícito do operador "
                        "(apenas estilo; não sobrepõe regras de segurança/"
                        f"aprovação): {overrides[0].value[:500]}"
                    ).strip()
            except Exception:  # noqa: BLE001
                pass
        system_prompt = scope.build_system_prompt(
            self._knowledge,
            self._status_text(),
            persona_block=persona_block,
            memory_block=memory_block,
        )
        try:
            history = self._store.history(chat_id)
        except Exception:  # noqa: BLE001 - history is best-effort
            self._logger.warning("history read failed")
            history = []
        messages = (
            [{"role": "system", "content": system_prompt}]
            + history
            + [{"role": "user", "content": question}]
        )
        messages = trim_messages(messages, self.config.max_context_chars)

        try:
            result = self._llm.chat(messages)
        except LLMAuthError:
            self._logger.warning("llm auth failed")
            self._send(LLM_AUTH_TEXT, message)
            return
        except LLMError as exc:
            self._logger.warning("llm failed kind=%s", exc.kind)
            if exc.kind == "rate_limit":
                self._send(LLM_RATE_TEXT, message)
            elif exc.kind in {"timeout", "network"}:
                self._send(LLM_TIMEOUT_TEXT, message)
            elif exc.kind == "empty":
                self._send(LLM_EMPTY_TEXT, message)
            else:
                self._send(LLM_ERROR_TEXT, message)
            return
        except Exception:  # noqa: BLE001 - never expose provider internals
            self._logger.warning("llm failed kind=unexpected")
            self._send(LLM_ERROR_TEXT, message)
            return

        answer = scope.sanitize_user_text(getattr(result, "text", ""), self.config.max_reply_chars)
        if not answer:
            self._send(LLM_EMPTY_TEXT, message)
            return
        try:
            self._store.append_turn(chat_id, history_text or question, answer)
        except Exception:  # noqa: BLE001 - answering is more important than history
            self._logger.warning("history write failed")
        self._remember_turn(chat_id, history_text or question)
        self._send(answer, message)

    def _remember_operator_answers(self, chat_id: str, text: str) -> list[str]:
        """Persist explicit application facts; return saved keys for feedback."""

        if self._memory is None:
            return []
        saved: list[str] = []
        for key, value in _extract_operator_answers(text).items():
            try:
                self._memory.remember(
                    chat_id,
                    "fact",
                    key,
                    value,
                    tags=("operator_answer", "linkedin"),
                    source="telegram",
                    confidence=0.95,
                )
                saved.append(key)
            except Exception:  # noqa: BLE001 - memory is best-effort
                continue
        return saved

    def _operator_answers(self, chat_id: str) -> dict[str, str]:
        """Collect explicit operator facts to fill known application fields."""

        if self._memory is None:
            return {}
        try:
            items = self._memory.list(chat_id, limit=100)
        except Exception:  # noqa: BLE001
            return {}
        wanted = {
            "years_python",
            "years_development",
            "years_experience",
            "cv_ref",
            "notice_period",
            "salary_expectation",
            "salary_min_usd",
            "salary_max_usd",
            "n8n",
        }
        answers: dict[str, str] = {}
        for item in items:
            raw_key = str(getattr(item, "key", "") or "")
            key = re.sub(r"[^a-z0-9_]+", "_", raw_key.lower()).strip("_")
            value = str(getattr(item, "value", "") or "").strip()
            if not key or not value:
                continue
            tags = getattr(item, "tags", ()) or ()
            if isinstance(tags, str):
                tags = (tags,)
            folded_tags = {str(tag).strip().lower() for tag in tags}
            explicit = bool(
                folded_tags & {"operator_answer", "pending_question"}
            )
            if key in wanted or explicit:
                answers[key] = value
        return answers

    def _operator_search_intent(self, chat_id: str) -> str:
        """Return the operator's durable job-search intention, if any."""

        if self._memory is None:
            return ""
        try:
            items = self._memory.list(chat_id, limit=100)
        except Exception:  # noqa: BLE001
            return ""
        for item in items:
            key = re.sub(r"[^a-z0-9_]+", "_", str(item.key or "").lower()).strip("_")
            if key in {"job_intent", "intencao", "intent"}:
                value = str(item.value or "").strip()
                if value:
                    # The durable intention also carries notice/salary; those
                    # are answers, not LinkedIn keywords.
                    query = re.split(
                        r"\b(?:notice|salary|compensation|expectation|usd|brl|\d+k)\b",
                        value,
                        maxsplit=1,
                        flags=re.I,
                    )[0].strip(" ,.;")
                    return query or value
        return ""

    def _remember_turn(self, chat_id: str, text: str) -> None:
        """Best-effort deterministic memory extraction; never blocks a reply."""
        if self._memory is None:
            return
        try:
            candidates = extract_memory_candidates(text)
        except Exception:  # noqa: BLE001
            return
        for item in candidates:
            try:
                self._memory.remember(
                    chat_id,
                    item["kind"],
                    item["key"],
                    item["value"],
                    tags=item.get("tags", ()),
                    source="telegram",
                    confidence=item.get("confidence", 0.8),
                )
            except Exception:  # noqa: BLE001 - memory is best-effort
                continue

    def _status_text(self) -> str:
        return (
            f"Bot online. Modelo: {self.config.model}. "
            f"Escopo: repositório ephemeral-opencode e operação da infra. "
            f"Dry-run: {'sim' if self.config.dry_run else 'não'}. "
            f"{self._last_status}"
        )

    # -- output ---------------------------------------------------------- #
    def _send(self, text: str, message: Mapping[str, Any]) -> bool:
        reply_to = message.get("message_id")
        if self.config.dry_run:
            self._logger.info("dry-run: send skipped chars=%d", len(str(text)))
            return False
        try:
            self._telegram.send_text(
                self.config.group_id,
                text,
                reply_to_message_id=int(reply_to) if reply_to else None,
            )
            return True
        except TelegramError as exc:
            self._logger.warning("send failed kind=%s", exc.kind)
        except Exception:  # noqa: BLE001
            self._logger.warning("send failed kind=unexpected")
        return False


__all__ = [
    "ASK_USAGE",
    "BotHandler",
    "Command",
    "HELP_TEXT",
    "PERSONAL_OPS_ACTIONS",
    "PERSONAL_OPS_MIN_CONFIDENCE",
    "RateLimiter",
    "parse_command",
    "personal_ops_plan",
    "trim_messages",
]
