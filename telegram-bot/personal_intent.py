"""Deterministic PT-BR/EN intent router for Assistant personal ops.

This module is intentionally offline: no LLM, no network and no file I/O.  It
turns a short operator message into a :class:`PersonalIntent` that a handler
can later use to request approval or hand off to the gateway.

The router never invents identifiers.  ``targets`` only contains selectors
that were explicit in the message:

* ``("this",)``      -- a deictic reference such as "essa", "só nessa";
* ``("2", "4")``     -- explicit positional references;
* ``("top:3",)``     -- "as 3 melhores" / "the 3 best";
* ``("all",)``       -- "todas", "tudo", "o que fizer sentido";
* ``()``             -- no target stated.

A single clarification question is produced only when the message cannot be
safely routed without one.  The router does not keep state, so it cannot bind a
deictic target to a concrete job; it reports the reference instead.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Optional

MAX_INPUT_CHARS = 4000

ACTIONS = (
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
    "unknown",
)
BUDGET_MODES = ("one", "few", "many", "operator/day", "unlimited_requested")
BUDGET_NONE = "none"
PROVIDERS = ("linkedin", "generic")

UNKNOWN_QUESTION = "Você quer aplicar, monitorar, pausar, retomar ou ver o status?"
APPLY_SCOPE_QUESTION = (
    "Em quais vagas devo aplicar: todas as que fizerem sentido, uma específica "
    "ou uma lista (ex.: 2 e 4)?"
)
UNLIMITED_QUESTION = (
    "Confirma aplicar sem limite? Se sim, diga quais vagas ou quantas por dia."
)
APPROVE_QUESTION = (
    "Qual aprovação devo confirmar? Preciso do id ou nonce exibido no pedido."
)
DENY_QUESTION = "Qual pedido devo negar? Preciso do id ou nonce exibido no pedido."
BROWSER_MESSAGE_QUESTION = (
    "Qual recrutador e qual mensagem? Não vou inventar contato nem texto."
)

# --------------------------------------------------------------------------- #
# Patterns are applied to folded text: lower-case, no accents, collapsed
# whitespace.  That keeps PT-BR and EN variants cheap to express.
# --------------------------------------------------------------------------- #
# One-shot job search ("busca 5 vagas python django offshore").  Checked
# first so a search phrase is never misrouted to ``apply`` by the number in
# "5 vagas"; it never matches monitor verbs ("monitora", "checa", "acompanha")
# or apply verbs.  No ``easy_apply`` filter is implied.
_SEARCH_VERBS = (
    r"busca|buscar|busque|procura|procurar|procure|pesquisa|pesquisar|"
    r"pesquise|pesquisou|procurou|acha|achar|encontra|encontrar|"
    r"find|search|look for"
)
SEARCH_TRIGGER_RE = re.compile(r"\b(?:" + _SEARCH_VERBS + r")\b")
_SEARCH_COUNT_NOUN_RE = r"(?:vagas?|jobs?|empregos?|oportunidades?)"
_SEARCH_TRIGGER_COUNT_RE = re.compile(
    r"\b(?:" + _SEARCH_VERBS + r"|top)\s+(\d{1,2})\b"
)
_SEARCH_TRIGGER_STOP_RE = re.compile(
    r"\b(?:" + _SEARCH_VERBS + r"|" + _SEARCH_COUNT_NOUN_RE +
    r"|no|na|nos|nas|em|de|do|da|dos|das|o|a|os|as|um|uma|me|mim|quero|"
    r"queria|por|favor|pfv|linkedin|top)\b"
)
_ACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "search",
        SEARCH_TRIGGER_RE,
    ),
    (
        "deny",
        re.compile(
            r"\b(nega|negar|negado|deny|denied|recusa|recusar|rejeita|rejeitar|"
            r"reprov[ae]r?|reprovad[oa]|nao aprovo|nao autorizo|nao confirmo|"
            r"cancela a aprovacao|cancelar a aprovacao)\b"
        ),
    ),
    (
        "stop",
        re.compile(
            r"\b(para tudo|pare tudo|pare|stop|stoped|stopped|cancela|cancelar|"
            r"aborta|abortar|encerra|encerrar|desliga|desligar|kill)\b"
        ),
    ),
    (
        "pause",
        re.compile(
            r"\b(pausa|pausar|pausado|pause|paused|segura|segurar|suspende|"
            r"suspender|hold)\b"
        ),
    ),
    (
        "resume",
        re.compile(
            r"\b(retoma|retomar|resume|continua|continuar|volta|voltar|reativa|"
            r"reativar|unpause|go on)\b"
        ),
    ),
    (
        "approve",
        re.compile(
            r"\b(aprova|aprovar|aprovado|approve|approved|autoriza|autorizar|"
            r"autorizo|confirmo|confirmar|confirmado)\b"
        ),
    ),
    (
        "apply",
        re.compile(
            r"\b(aplica|aplicar|aplique|aplicacao|aplicacoes|apply|applying|"
            r"candidata|candidatar|candidatura|candidaturas|candidate|candidates|"
            r"inscreve|inscrever|me inscreve|manda candidatura|mandar candidatura|"
            r"envia candidatura|enviar candidatura|submete candidatura|"
            r"submeter candidatura)\b"
        ),
    ),
    (
        "status",
        re.compile(
            r"\b(status|state|situacao|andamento|progresso|progress|situation|"
            r"update|como esta|como estao|como esta indo|how is it going|"
            r"how's it going|whats up|what's up|o que esta rolando|"
            r"o que esta acontecendo)\b"
        ),
    ),
    (
        "monitor",
        re.compile(
            r"\b(monitora|monitorar|monitoramento|monitor|acompanha|acompanhar|"
            r"checa|checar|verifica|verificar|vigia|vigiar|watch|track|check|"
            r"busca vagas|buscar vagas|procura vagas|procurar vagas|pesquisa vagas|"
            r"pesquisar vagas|find jobs|search jobs|fica de olho|ver as vagas|"
            r"olha as vagas|olhar as vagas)\b"
        ),
    ),
    (
        "browser",
        re.compile(
            r"\b(abre|abrir|open|navega|navegar|navegador|browser|tela|screenshot|"
            r"print|manda mensagem|mandar mensagem|envia mensagem|enviar mensagem|"
            r"send message|send a message|message the recruiter|"
            r"mensagem pro recruiter|mensagem para o recruiter|vai pro linkedin|"
            r"go to linkedin)\b"
        ),
    ),
)

_TOP_RE = re.compile(
    r"\b(?:as?\s+|the\s+)?(\d{1,2})\s+"
    r"(?:melhores?|melhor|primeiras?|primeiros?|best|top)\b"
    r"|\btop\s*(\d{1,2})\b"
    r"|\b(?:melhores?|primeiras?)\s+(\d{1,2})\b"
)
_ALL_RE = re.compile(
    r"\b(todas|todos|tudo|all|qualquer uma|qualquer vaga|qualquer|"
    r"o que fizer sentido|o que faz sentido|o que fizerem sentido|"
    r"o que fazem sentido|que fizer sentido|que faz sentido|"
    r"que fizerem sentido|que fazem sentido|what makes sense|what make sense|"
    r"as que fizerem sentido|as que fazem sentido|melhores|best)\b"
)
_SINGLE_RE = re.compile(
    r"\b(essa|esta|nessa|nesta|aquela|essa mesma|esta mesma|this|this one|"
    r"this job|only this|just this|essa ai|essa aqui|essa vaga|esse|isso|"
    r"nessa|nesse|pra essa ai|para essa ai)\b"
)
_NUM_RE = re.compile(r"\b(\d{1,2})\b")

_NEXT_TARGET_RE = re.compile(
    r"\b(proxima|proximo|seguinte|next|parta pra proxima|parta para a proxima|"
    r"vai pra proxima|vai para a proxima|pode ir pra proxima|segue)\b"
)
_DAY_RE = re.compile(
    r"\b(hoje|today|o dia todo|all day|dia inteiro|durante o dia|no dia|"
    r"resto do dia|por hoje)\b"
)
_UNLIMITED_RE = re.compile(
    r"\b(sem limites?|ilimitad[oa]s?|unlimited|sem parar|ate acabar|"
    r"o quanto quiser|quanto quiser|quanto puder|infinit[oa]s?)\b"
)
_ONE_VAGA_RE = re.compile(
    r"\b(uma vaga|one job|one vaga|apenas uma|so uma|somente uma)\b"
)
_FEW_RE = re.compile(r"\b(algumas?|alguns|poucas?|poucos|a few|few|some)\b")
_MANY_RE = re.compile(r"\b(muitas?|muitos|varias?|varios|many|um monte)\b")

_GENERIC_HINTS = re.compile(
    r"\b(generic|generico|generica|outro provider|other provider|"
    r"provider generico)\b"
)
_LINKEDIN_HINTS = re.compile(
    r"\b(linkedin|linked in|vaga|vagas|job|jobs|emprego|empregos|recrutador|"
    r"recrutadora|recruiter|recruiters|candidatura|candidaturas|"
    r"processo seletivo|hiring)\b"
)
_MESSAGE_RE = re.compile(r"\b(mensagem|message)\b")


@dataclass(frozen=True)
class PersonalIntent:
    """A routed personal-ops request.

    ``budget_mode`` is one of :data:`BUDGET_MODES` for work actions and the
    sentinel ``"none"`` when the action does not carry a budget.
    """

    action: str = "unknown"
    provider: str = ""
    targets: tuple[str, ...] = ()
    budget_mode: str = BUDGET_NONE
    confidence: float = 0.0
    needs_clarification: bool = False
    question: str = ""
    # ``search`` action: query text preserved verbatim (folded), explicit
    # count limit; ``easy_apply`` is never forced.  Empty for other actions.
    query: str = ""
    limit: Optional[int] = None
    # The operator also asked to apply/fill forms ("e aplique", "use meu cv").
    # The search intent is preserved; the handler may prepare the first
    # suitable card after showing results, but never submits automatically.
    apply_requested: bool = False
    # The operator is correcting/retrying a previous search ("pesquisou
    # direito?", "abre o browser e navega") rather than naming a new query.
    retry_search: bool = False

    @property
    def target_scope(self) -> str:
        """Return ``single``/``list``/``all``/``none`` for the target set."""
        if not self.targets:
            return "none"
        if self.targets == ("all",):
            return "all"
        if self.targets == ("this",):
            return "single"
        return "list"

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "provider": self.provider,
            "targets": list(self.targets),
            "budget_mode": self.budget_mode,
            "confidence": self.confidence,
            "needs_clarification": self.needs_clarification,
            "question": self.question,
            "query": self.query,
            "limit": self.limit,
            "apply_requested": self.apply_requested,
            "retry_search": self.retry_search,
        }


def fold_text(text: object, max_chars: int = MAX_INPUT_CHARS) -> str:
    """Normalize PT-BR/EN text for deterministic matching."""
    value = str(text or "")[: max(0, int(max_chars))]
    value = unicodedata.normalize("NFKD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = value.lower().replace("’", "'").replace("`", "'")
    value = re.sub(r"[^a-z0-9#:/'.\s-]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def detect_action(text: object) -> str:
    """Return the first matching action, or ``unknown``."""
    folded = fold_text(text)
    for action, pattern in _ACTION_PATTERNS:
        if pattern.search(folded):
            return action
    return "unknown"


def _is_factual_years_number(folded: str, start: int, end: int) -> bool:
    """True when a digit is experience/years, not a job/card selector."""

    before = folded[max(0, start - 50):start]
    after = folded[end:end + 50]
    context = before + after
    if re.search(r"\b(anos?|years?|ano)\b", context):
        return True
    if re.search(
        r"\b(week|weeks|semana|semanas|month|months|mes|meses|day|days|"
        r"dias|hora|horas|hour|hours|notice|period|periodo|salary|salario|"
        r"compensation|expectation|expectativa|usd|brl)\b",
        context,
    ):
        return True
    if re.search(r"\d\s*k\b|\b\d+k\b|usd|brl", context):
        return True
    return bool(
        re.search(
            r"\b(python|software|development|desenvolvimento|experiencia|"
            r"experience|programming|programacao)\b",
            context,
        )
    )


def detect_targets(text: object) -> tuple[str, ...]:
    """Extract only explicit target selectors; never synthesize identifiers."""
    folded = fold_text(text)

    top = _TOP_RE.search(folded)
    if top:
        raw = next((group for group in top.groups() if group), "")
        try:
            limit = int(raw)
        except (TypeError, ValueError):
            limit = 0
        if 1 <= limit <= 20:
            return (f"top:{limit}",)

    numbers: list[str] = []
    for match in _NUM_RE.finditer(folded):
        raw = match.group(1)
        try:
            value = int(raw)
        except ValueError:
            continue
        if not 1 <= value <= 99:
            continue
        if _is_factual_years_number(folded, match.start(), match.end()):
            # "9 anos de Python e 6 de software" is a profile fact, not
            # "apply to jobs 9 and 6".  Don't steal context into targets.
            continue
        item = str(value)
        if item not in numbers:
            numbers.append(item)
    if numbers:
        return tuple(numbers)

    if _ALL_RE.search(folded):
        return ("all",)
    if _SINGLE_RE.search(folded):
        return ("this",)
    return ()


def detect_budget_mode(
    text: object,
    targets: tuple[str, ...] | None = None,
    action: str = "apply",
) -> str:
    """Infer a budget mode from explicit wording and target shape."""
    folded = fold_text(text)
    resolved = detect_targets(folded) if targets is None else tuple(targets)

    if _UNLIMITED_RE.search(folded):
        return "unlimited_requested"
    if _DAY_RE.search(folded):
        return "operator/day"
    if _ONE_VAGA_RE.search(folded):
        return "one"
    if _FEW_RE.search(folded):
        return "few"
    if _MANY_RE.search(folded):
        return "many"

    if action not in {"apply", "monitor"}:
        return BUDGET_NONE
    if resolved == ("this",):
        return "one"
    if resolved == ("all",):
        return "many"
    if resolved and all(item.startswith("top:") for item in resolved):
        return "few"
    numbers = [item for item in resolved if item.isdigit()]
    if len(numbers) == 1:
        return "one"
    if len(numbers) > 1:
        return "few"
    return BUDGET_NONE


def detect_provider(text: object, action: str | None = None) -> str:
    """Detect the provider, defaulting work actions to the live LinkedIn bot."""
    folded = fold_text(text)
    if _GENERIC_HINTS.search(folded):
        return "generic"
    if _LINKEDIN_HINTS.search(folded):
        return "linkedin"
    if action in {"apply", "monitor"}:
        return "linkedin"
    return ""


def _clarification(
    action: str,
    targets: tuple[str, ...],
    budget_mode: str,
    folded: str,
) -> str:
    if action == "unknown":
        return UNKNOWN_QUESTION
    if action == "apply":
        if budget_mode == "unlimited_requested":
            return UNLIMITED_QUESTION
        if not targets:
            return APPLY_SCOPE_QUESTION
    if action == "approve" and not targets:
        return APPROVE_QUESTION
    if action == "deny" and not targets:
        return DENY_QUESTION
    if action == "browser" and _MESSAGE_RE.search(folded):
        return BROWSER_MESSAGE_QUESTION
    return ""


def _confidence(
    action: str,
    provider: str,
    targets: tuple[str, ...],
    budget_mode: str,
    inferred: bool,
    needs_clarification: bool,
) -> float:
    if action == "unknown":
        return 0.05
    score = 0.5 if inferred else 0.6
    if provider == "linkedin":
        score += 0.15
    elif provider == "generic":
        score += 0.05
    if targets:
        score += 0.12
    if budget_mode != BUDGET_NONE:
        score += 0.10
    score = min(0.97, score)
    if needs_clarification:
        score = min(score, 0.70)
    return round(max(0.05, score), 2)


def extract_search_query(text: object) -> tuple[str, Optional[int]]:
    """Split a one-shot search message into ``(query, limit)``.

    The trigger verb, count phrase ("5 vagas"/"vagas 5"/"busca 5"), generic
    nouns ("vagas", "jobs", ...), articles, provider name and filler words
    are removed; the remaining query text is preserved in folded form
    (lower-case, no accents, collapsed whitespace).  ``limit`` is an explicit
    1..50 count or ``None``.  Never forces ``easy_apply`` and never invents
    query text.
    """
    work = fold_text(text)
    limit: Optional[int] = None

    count_first = re.search(r"\b(\d{1,2})\s+" + _SEARCH_COUNT_NOUN_RE + r"\b", work)
    count_last = re.search(r"\b" + _SEARCH_COUNT_NOUN_RE + r"\s+(\d{1,2})\b", work)
    trigger_count = _SEARCH_TRIGGER_COUNT_RE.search(work)
    match = count_first or count_last or trigger_count
    if match:
        try:
            value = int(match.group(1))
        except (TypeError, ValueError):
            value = 0
        if 1 <= value <= 99:
            limit = min(value, 50)
        work = (work[: match.start()] + " " + work[match.end():]).strip()

    work = SEARCH_TRIGGER_RE.sub(" ", work)
    # The operator often appends an action/instruction to the search phrase
    # ("... e aplique os formulários e use meu cv").  It is an intent flag,
    # not a keyword; cut it before extracting the query.
    work = re.sub(
        r"\b(?:e\s+)?(?:aplique|aplicar|aplica|candidate|candidatar|"
        r"preencha|preencher)\b.*$",
        " ",
        work,
    )
    work = re.sub(r"\b(?:use|usar|com)\s+(?:meu|o)\s+cv\b.*$", " ", work)
    work = re.sub(
        r"\b(?:no|na|em)\s+linkedin\b|\blinks?\s+relacionados?\b|"
        r"\bgoogle\b|\bpublicac(?:oes|ao)\b",
        " ",
        work,
    )
    work = re.sub(
        r"\b(?:pra|para)\s+mim\b|\bpor\s+favor\b|\bpfv\b|\bvc\b|\bvoce\b|"
        r"\bdireito\b|\bconforme\s+necessario\b|\bse\s+necessario\b|"
        r"\bformularios?\b|\bcandidaturas?\b",
        " ",
        work,
    )
    work = _SEARCH_TRIGGER_STOP_RE.sub(" ", work)
    query = re.sub(r"\s+", " ", work).strip(" \t,.;:!?-'\"")
    # Drop dangling connectives left by instruction cleanup ("... offshore ou").
    query = re.sub(r"\b(?:ou|e|de|do|da|no|na|em|com|para|pra)\s*$", "", query).strip()
    return query, limit


def parse_intent(text: object) -> PersonalIntent:
    """Route a PT-BR/EN message into a :class:`PersonalIntent`."""
    folded = fold_text(text)
    targets = detect_targets(folded)
    action = detect_action(folded)

    inferred = False
    if action == "unknown" and _NEXT_TARGET_RE.search(folded):
        # "deu certo, parta pra próxima" / "próxima" / "segue" means apply to
        # the next card in the cached batch, never a new search.
        action = "apply"
        targets = ("next",)
        inferred = True
    elif action == "unknown" and targets:
        # A bare target such as "só nessa" or "as 3 melhores" is an apply
        # confirmation in the personal-ops flow, not a standalone command.
        action = "apply"
        inferred = True
    if action == "apply" and not targets and _NEXT_TARGET_RE.search(folded):
        targets = ("next",)

    # "hoje"/"o dia todo" and "sem limite" imply a continuous run over the
    # available set when the operator did not name a narrower target.
    if action in {"apply", "monitor"} and not targets and _DAY_RE.search(folded):
        targets = ("all",)
    if action == "apply" and not targets and _UNLIMITED_RE.search(folded):
        targets = ("all",)

    provider = detect_provider(folded, action)
    budget_mode = detect_budget_mode(folded, targets=targets, action=action)
    question = _clarification(action, targets, budget_mode, folded)
    needs_clarification = bool(question)
    confidence = _confidence(
        action,
        provider,
        targets,
        budget_mode,
        inferred,
        needs_clarification,
    )
    retry_search = action == "search" and bool(
        re.search(
            r"\b(pesquisou|pesquisando|navegar|navega|browser|resultados|"
            r"como nao|por que|porque)\b",
            folded,
        )
    )
    query = ""
    limit: Optional[int] = None
    if action == "search" and not retry_search:
        query, limit = extract_search_query(folded)
    apply_requested = bool(
        re.search(
            r"\b(aplique|aplicar|aplica|candidate|candidatar|preencha|"
            r"preencher|formularios?)\b|\buse\s+(?:meu|o)\s+cv\b",
            folded,
        )
    )

    return PersonalIntent(
        action=action,
        provider=provider,
        targets=targets,
        budget_mode=budget_mode,
        confidence=confidence,
        needs_clarification=needs_clarification,
        question=question,
        query=query,
        limit=limit,
        apply_requested=apply_requested,
        retry_search=retry_search,
    )


# Friendly aliases for handlers and tests that prefer a different verb.
parse_personal_intent = parse_intent
route_intent = parse_intent
classify = parse_intent
route = parse_intent

__all__ = [
    "ACTIONS",
    "APPLY_SCOPE_QUESTION",
    "APPROVE_QUESTION",
    "BROWSER_MESSAGE_QUESTION",
    "BUDGET_MODES",
    "BUDGET_NONE",
    "DENY_QUESTION",
    "MAX_INPUT_CHARS",
    "PROVIDERS",
    "PersonalIntent",
    "UNKNOWN_QUESTION",
    "UNLIMITED_QUESTION",
    "classify",
    "detect_action",
    "detect_budget_mode",
    "detect_provider",
    "detect_targets",
    "fold_text",
    "parse_intent",
    "parse_personal_intent",
    "route",
    "route_intent",
]
