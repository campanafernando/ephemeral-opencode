"""Offline LinkedIn job-source provider.

This module is a **pure adapter**: it never opens a browser, performs network
I/O, reads credentials or touches the filesystem.  A
:class:`LinkedInBrowserRunner` (injected at construction time) is responsible
for actually driving LinkedIn; this module only

* builds a :class:`LinkedInSearchQuery` from a
  :class:`personal_monitor.SearchQuery`,
* normalizes the runner's raw dictionaries into :class:`LinkedInJob` records,
* filters for the operator's role focus (Python/backend plus
  Django/FastAPI/AI/LLM/automation),
* drops clearly Brazil-only / Portuguese-only listings ("gringa" filter),
* normalizes salary to a monthly USD estimate (hourly × 160, annual ÷ 12) and
  keeps listings whose salary is unknown but flags them,
* scores and sorts the survivors, then returns
  :class:`personal_monitor.JobPosting` records through the
  :class:`personal_monitor.SourceProvider` protocol.

The runner is a :class:`typing.Protocol` so tests can inject an in-memory fake.
No live browser, API wiring or deployment lives here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol, Sequence, runtime_checkable

import personal_monitor as pm

__all__ = [
    # configuration
    "DEFAULT_KEYWORDS",
    "DEFAULT_LIMIT",
    "SALARY_MIN_USD_MONTH",
    "SALARY_MAX_USD_MONTH",
    "ROLE_PRIMARY_KEYWORDS",
    "ROLE_SECONDARY_KEYWORDS",
    "BRAZIL_ONLY_MARKERS",
    # status
    "PROVIDER_NAME",
    # models
    "LinkedInJob",
    "LinkedInSearchQuery",
    "LinkedInBrowserRunner",
    "LinkedInSourceProvider",
    # errors
    "LinkedInRunnerError",
    # helpers
    "normalize_salary_usd_month",
    "is_role_match",
    "is_brazil_only",
    "is_portuguese_only",
    "is_offshore_friendly",
    "is_gringa",
    "score_job",
]

PROVIDER_NAME = "linkedin"

#: Default search keywords when the caller does not supply any.
DEFAULT_KEYWORDS = "python backend django fastapi llm offshore nearshore"

#: Default page/result cap.
DEFAULT_LIMIT = 25

#: Default monthly USD salary band used for filtering and scoring.
SALARY_MIN_USD_MONTH = 4000.0
SALARY_MAX_USD_MONTH = 7000.0

#: Role focus: at least one *primary* and one *secondary* keyword must match.
ROLE_PRIMARY_KEYWORDS: tuple[str, ...] = (
    "python",
    "backend",
    "back-end",
    "back end",
    "fullstack",
    "full-stack",
    "full stack",
)
ROLE_SECONDARY_KEYWORDS: tuple[str, ...] = (
    "django",
    "fastapi",
    "flask",
    "ai",
    "llm",
    "automation",
)

#: Lowercase location fragments that mark a listing as Brazil-only.
BRAZIL_ONLY_MARKERS: tuple[str, ...] = (
    "brazil",
    "brasil",
    "sao paulo",
    "são paulo",
    "rio de janeiro",
    "belo horizonte",
    "brasilia",
    "brasília",
    "porto alegre",
    "curitiba",
    "recife",
    "fortaleza",
    "salvador",
    "campinas",
    "florianopolis",
    "florianópolis",
    "goiania",
    "goiânia",
    "sorocaba",
    "ribeirao preto",
    "ribeirão preto",
)

#: Offshore/nearshore consultancies connect LATAM talent to foreign clients.
#: These listings may say "Brasil (Remoto)" and still be exactly the target.
OFFSHORE_MARKERS: tuple[str, ...] = (
    "offshore",
    "nearshore",
    "staff augmentation",
    "staffing",
    "consultancy",
    "consultoria",
    "consulting",
    "outsourcing",
    "latam",
    "latin america",
    "us client",
    "u.s. client",
    "client in the us",
    "global client",
    "international client",
    "remote latam",
    "alocação",
    "alocacao",
)

#: Known offshore/nearshore consultancies (score boost / gringa allow).
OFFSHORE_COMPANIES: tuple[str, ...] = (
    "ballastlane",
    "velozient",
    "oowlish",
    "ci&t",
    "ciandt",
    "globant",
    "bairesdev",
    "encora",
    "thoughtworks",
    "softserve",
    "epam",
    "jobsity",
    "nearshore",
)

#: Maximum characters kept in ``description_excerpt``.
_EXCERPT_CHARS = 500

# Non-USD currency markers.  Salary from these is left unknown instead of being
# mis-reported as USD.
_NON_USD_RE = re.compile(
    r"(?:r\$|\bbrl\b|€|\beur\b|£|\bgbp\b|\bcad\b|\baud\b|\binr\b|₹|\bjpy\b|¥)",
    re.IGNORECASE,
)

# Period detection; the earliest match in the text wins.
_PERIOD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "hour",
        re.compile(
            r"(?:\bhours?\b|\bhourly\b|\bhrs?\b|\bhoras?\b|/\s*h\b|\bper\s+hour\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "year",
        re.compile(
            r"(?:\byears?\b|\byearly\b|\bannual(?:ly)?\b|\bannum\b|\banos?\b"
            r"|/\s*(?:yr|year)\b|\bper\s+year\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "month",
        re.compile(
            r"(?:\bmonths?\b|\bmonthly\b|\bmeses?\b|\bm[eê]s\b|\bmo\b"
            r"|/\s*mo(?:nth)?\b|\bper\s+month\b)",
            re.IGNORECASE,
        ),
    ),
)

_NUMBER_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([kK])?")

# Portuguese / English language markers used by :func:`is_portuguese_only`.
_PT_MARKERS = frozenset(
    {
        "vaga",
        "vagas",
        "empresa",
        "requisitos",
        "requisito",
        "experiencia",
        "experiência",
        "conhecimento",
        "conhecimentos",
        "desenvolvimento",
        "desenvolvedor",
        "desenvolvedora",
        "responsabilidades",
        "atividades",
        "beneficios",
        "benefícios",
        "salario",
        "salário",
        "trabalho",
        "remoto",
        "remota",
        "candidatura",
        "candidatar",
        "oportunidade",
        "imprescindivel",
        "imprescindível",
        "diferencial",
        "fluente",
        "ingles",
        "inglês",
        "hibrido",
        "híbrido",
        "presencial",
        "jornada",
        "contratacao",
        "contratação",
    }
)
_EN_MARKERS = frozenset(
    {
        "the",
        "and",
        "with",
        "you",
        "your",
        "we",
        "our",
        "experience",
        "requirements",
        "responsibilities",
        "developer",
        "engineer",
        "team",
        "work",
        "remote",
        "job",
        "about",
        "role",
        "skills",
        "knowledge",
        "build",
        "develop",
        "salary",
        "benefits",
        "apply",
        "opportunity",
        "company",
    }
)
_WORD_RE = re.compile(r"[a-zà-ÿ]+", re.IGNORECASE)

# Characters around a keyword that must not be alphanumeric; lets "ai" match
# as a standalone token without matching "email".
_KEYWORD_EDGE_LEFT = r"(?<![a-z0-9])"
_KEYWORD_EDGE_RIGHT = r"(?![a-z0-9])"


class LinkedInRunnerError(RuntimeError):
    """Typed, secret-free error raised when the injected runner fails.

    The original exception is chained (``raise ... from exc``) but only its
    type name is copied into the message so tokens from a browser/network
    error never leak into logs or API responses.
    """

    def __init__(self, operation: str, *, cause: Optional[BaseException] = None) -> None:
        self.operation = str(operation)
        self.cause_type = type(cause).__name__ if cause is not None else ""
        detail = f" ({self.cause_type})" if self.cause_type else ""
        super().__init__(f"linkedin {self.operation} failed{detail}")


# --------------------------------------------------------------------------- #
# salary normalization
# --------------------------------------------------------------------------- #
def _parse_amount(raw: str, suffix: str) -> Optional[float]:
    token = raw.replace(",", "")
    try:
        value = float(token)
    except ValueError:  # pragma: no cover - regex guarantees numeric
        return None
    if suffix and suffix.lower() == "k":
        value *= 1000.0
    return value


def normalize_salary_usd_month(salary_text: object) -> Optional[float]:
    """Return a monthly USD estimate parsed from ``salary_text``.

    Supported shapes::

        "$30/hour"          -> 4800.0   (hourly × 160)
        "$25-35/hr"         -> 4800.0   (midpoint of the range × 160)
        "$60,000/year"      -> 5000.0   (annual ÷ 12)
        "$72k/year"         -> 6000.0
        "$5,000/month"      -> 5000.0
        "$4,000 - $6,000 / month" -> 5000.0

    Non-USD amounts (``R$``, ``€``, ``£`` …) and text without an explicit
    period return ``None`` so the caller can keep the listing but flag it as
    "salary unknown" instead of inventing a number.
    """

    text = str(salary_text or "").strip()
    if not text:
        return None
    if _NON_USD_RE.search(text):
        return None

    # Find the earliest period marker so "5000/month (60k/year)" means monthly.
    period: Optional[str] = None
    best_pos: Optional[int] = None
    for name, pattern in _PERIOD_PATTERNS:
        match = pattern.search(text)
        if match is None:
            continue
        if best_pos is None or match.start() < best_pos:
            best_pos = match.start()
            period = name
    if period is None:
        return None

    amounts = [
        amount
        for raw, suffix in _NUMBER_RE.findall(text)
        if (amount := _parse_amount(raw, suffix)) is not None
    ]
    if not amounts:
        return None

    value = sum(amounts) / len(amounts)
    if period == "hour":
        value *= 160.0
    elif period == "year":
        value /= 12.0
    return round(value, 2)


# --------------------------------------------------------------------------- #
# models
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class LinkedInJob:
    """Normalized, secret-free LinkedIn listing."""

    url: str
    title: str = ""
    company: str = ""
    location: str = ""
    remote: Optional[bool] = None
    salary_text: str = ""
    salary_usd_month: Optional[float] = None
    easy_apply: bool = False
    description_excerpt: str = ""
    source: str = PROVIDER_NAME

    @property
    def salary_known(self) -> bool:
        """True when a monthly USD salary could be derived."""

        return self.salary_usd_month is not None

    def to_posting(self) -> pm.JobPosting:
        """Convert to the monitor's transport record.

        ``source_job_id`` is the URL so :meth:`LinkedInSourceProvider.fetch_detail`
        can resolve the listing with ``runner.detail(url)``.  Unknown salary is
        kept but flagged with the ``salary_unknown`` tag (and ``salary`` left
        as the raw text).
        """

        tags: list[str] = []
        if self.remote is True:
            tags.append("remote")
        if self.easy_apply:
            tags.append("easy_apply")
        if not self.salary_known:
            tags.append("salary_unknown")

        salary = self.salary_text.strip() or None
        if salary is None and self.salary_usd_month is not None:
            salary = f"USD {self.salary_usd_month:.0f}/month"

        return pm.JobPosting(
            source=self.source or PROVIDER_NAME,
            source_job_id=self.url,
            title=self.title,
            company=self.company,
            location=self.location,
            url=self.url,
            description=self.description_excerpt,
            salary=salary,
            remote=self.remote,
            tags=tuple(tags),
        )


@dataclass(frozen=True)
class LinkedInSearchQuery:
    """Input handed to :class:`LinkedInBrowserRunner.search`."""

    keywords: str = DEFAULT_KEYWORDS
    geo: str = ""
    easy_apply: bool = False
    remote: bool = False
    salary_min_usd_month: float = SALARY_MIN_USD_MONTH
    salary_max_usd_month: float = SALARY_MAX_USD_MONTH
    limit: int = DEFAULT_LIMIT
    # Explicit operator searches should not be silently emptied by the
    # offshore/salary/role heuristics.  Broad mode keeps the LinkedIn query
    # and only applies the user's explicit remote/easy-apply constraints.
    broad: bool = False
    # LinkedIn ``f_TPR`` recency filter in days (7 = past week, 30 = month).
    posted_within_days: int = 0


@runtime_checkable
class LinkedInBrowserRunner(Protocol):
    """Browser adapter injected into :class:`LinkedInSourceProvider`.

    Implementations own the actual page driving (and any auth/session state).
    This module only calls these two methods and treats their return values as
    untrusted plain data.
    """

    def search(self, query: LinkedInSearchQuery) -> list[dict[str, Any]]:
        """Return raw listing dictionaries for ``query``."""

    def detail(self, url: str) -> dict[str, Any]:
        """Return one raw listing dictionary for ``url``."""


# --------------------------------------------------------------------------- #
# parsing helpers
# --------------------------------------------------------------------------- #
def _first(raw: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in raw:
            value = raw.get(key)
            if value is not None:
                return value
    return None


def _text(value: object) -> str:
    return str(value or "").strip()


def _collapse(value: object) -> str:
    return " ".join(str(value or "").split())


def _as_bool(value: object) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "remote", "easy apply", "easy_apply"}:
        return True
    if text in {"0", "false", "no", "n", "onsite", "on-site", "office"}:
        return False
    return None


def _parse_remote(raw: Mapping[str, Any], location: str) -> Optional[bool]:
    explicit = _as_bool(_first(raw, "remote", "is_remote", "isRemote"))
    if explicit is not None:
        return explicit
    lowered = location.lower()
    if any(
        marker in lowered
        for marker in ("remote", "remoto", "remota", "anywhere", "worldwide")
    ):
        return True
    if lowered:
        return False
    return None


def _keyword_present(text: str, keyword: str) -> bool:
    pattern = (
        _KEYWORD_EDGE_LEFT + re.escape(keyword.lower()) + _KEYWORD_EDGE_RIGHT
    )
    return re.search(pattern, text) is not None


def _matches_any(text: str, keywords: Sequence[str]) -> bool:
    return any(_keyword_present(text, keyword) for keyword in keywords)


def _role_text(job: LinkedInJob) -> str:
    return f"{job.title}\n{job.description_excerpt}".lower()


def is_role_match(job: LinkedInJob) -> bool:
    """True when the listing hits the Python/backend + framework focus.

    Requires at least one primary keyword (python/backend) **and** at least one
    secondary keyword (django/fastapi/ai/llm/automation).
    """

    text = _role_text(job)
    return _matches_any(text, ROLE_PRIMARY_KEYWORDS) and _matches_any(
        text, ROLE_SECONDARY_KEYWORDS
    )


def is_brazil_only(job: LinkedInJob) -> bool:
    """True when the location clearly restricts the role to Brazil.

    ``Remote - LATAM`` / ``Worldwide`` / empty locations are **not** excluded;
    only explicit Brazil/Brazilian-city locations are.
    """

    location = job.location.lower()
    if not location:
        return False
    return any(marker in location for marker in BRAZIL_ONLY_MARKERS)


def is_portuguese_only(text: object) -> bool:
    """Heuristic: True when ``text`` looks Portuguese and not English.

    Requires several Portuguese markers and almost no English markers, so
    English listings that mention Portuguese or mixed tech terms are kept.
    """

    words = [word.lower() for word in _WORD_RE.findall(str(text or ""))]
    if not words:
        return False
    pt = sum(1 for word in words if word in _PT_MARKERS)
    en = sum(1 for word in words if word in _EN_MARKERS)
    return pt >= 3 and pt >= 2 * max(en, 1)


def is_offshore_friendly(job: LinkedInJob) -> bool:
    """True for offshore/nearshore consultancies serving foreign clients.

    These are the target even when the location says ``Brasil (Remoto)``:
    LATAM talent allocated to a US/global client, no visa required.
    """

    text = " ".join(
        (
            job.title,
            job.company,
            job.location,
            job.description_excerpt,
        )
    ).lower()
    if any(marker in text for marker in OFFSHORE_COMPANIES):
        return True
    return any(marker in text for marker in OFFSHORE_MARKERS)


def is_gringa(job: LinkedInJob) -> bool:
    """True for offshore/nearshore or non-Brazil-only international roles."""

    if is_offshore_friendly(job):
        return True
    text = f"{job.title}\n{job.description_excerpt}"
    # Brazil-remote is acceptable when the listing is English-facing
    # (foreign client/product); reject only Portuguese-only local roles.
    if is_brazil_only(job):
        return not is_portuguese_only(text)
    return not is_portuguese_only(text)


def score_job(
    job: LinkedInJob,
    *,
    salary_min_usd_month: float = SALARY_MIN_USD_MONTH,
    salary_max_usd_month: float = SALARY_MAX_USD_MONTH,
) -> float:
    """Deterministic relevance score used to order results."""

    text = _role_text(job)
    score = 0.0
    score += 2.0 * sum(
        1 for keyword in ROLE_PRIMARY_KEYWORDS if _keyword_present(text, keyword)
    )
    score += 1.5 * sum(
        1 for keyword in ROLE_SECONDARY_KEYWORDS if _keyword_present(text, keyword)
    )
    if job.remote is True:
        score += 1.0
    if job.easy_apply:
        score += 1.0
    if is_offshore_friendly(job):
        score += 2.0
    if job.salary_usd_month is None:
        score -= 0.5
    elif salary_min_usd_month <= job.salary_usd_month <= salary_max_usd_month:
        score += 2.0
    return round(score, 4)


def _parse_job(raw: Mapping[str, Any], *, fallback_url: str = "") -> LinkedInJob:
    url = _text(_first(raw, "url", "job_url", "link")) or fallback_url
    title = _text(_first(raw, "title", "job_title", "role"))
    company = _text(_first(raw, "company", "company_name", "employer"))
    location = _text(_first(raw, "location", "geo", "place"))
    salary_text = _text(
        _first(raw, "salary_text", "salary", "compensation", "pay")
    )
    description = _collapse(
        _first(raw, "description_excerpt", "description", "summary", "snippet")
    )
    remote = _parse_remote(raw, location)
    easy_apply = bool(
        _as_bool(_first(raw, "easy_apply", "easyApply", "is_easy_apply"))
    )
    source = _text(_first(raw, "source")) or PROVIDER_NAME
    return LinkedInJob(
        url=url,
        title=title,
        company=company,
        location=location,
        remote=remote,
        salary_text=salary_text,
        salary_usd_month=normalize_salary_usd_month(salary_text),
        easy_apply=easy_apply,
        description_excerpt=description[:_EXCERPT_CHARS],
        source=source,
    )


# --------------------------------------------------------------------------- #
# provider
# --------------------------------------------------------------------------- #
class LinkedInSourceProvider:
    """Read-only :class:`personal_monitor.SourceProvider` over a browser runner."""

    name = PROVIDER_NAME

    def __init__(
        self,
        runner: LinkedInBrowserRunner,
        *,
        name: str = PROVIDER_NAME,
        default_keywords: str = DEFAULT_KEYWORDS,
        salary_min_usd_month: float = SALARY_MIN_USD_MONTH,
        salary_max_usd_month: float = SALARY_MAX_USD_MONTH,
        limit: int = DEFAULT_LIMIT,
    ) -> None:
        self.name = _text(name) or PROVIDER_NAME
        self._runner = runner
        self.default_keywords = _text(default_keywords) or DEFAULT_KEYWORDS
        self.salary_min_usd_month = float(salary_min_usd_month)
        self.salary_max_usd_month = float(salary_max_usd_month)
        self.limit = max(0, int(limit))

    # -- SourceProvider --------------------------------------------------- #
    def capabilities(self) -> pm.ProviderCapabilities:
        return pm.ProviderCapabilities(
            supports_search=True,
            supports_detail=True,
            supports_pagination=False,
            supports_remote_filter=True,
            max_page_size=max(1, self.limit),
            requires_auth=False,
            notes=("linkedin", "browser-runner-injected", "offline-safe"),
        )

    def search(self, query: pm.SearchQuery) -> Sequence[pm.JobPosting]:
        if not isinstance(query, pm.SearchQuery):
            raise TypeError("query must be a personal_monitor.SearchQuery")

        li_query = self.build_query(query)
        if li_query.limit <= 0:
            return ()

        try:
            raw_items = self._runner.search(li_query)
        except Exception as exc:  # noqa: BLE001 - normalize into a typed error
            raise LinkedInRunnerError("search", cause=exc) from exc

        postings: list[tuple[float, pm.JobPosting]] = []
        for raw in raw_items or ():
            if not isinstance(raw, Mapping):
                continue
            job = _parse_job(raw)
            if not self._accept(job, li_query):
                continue
            postings.append((score_job(job), job.to_posting()))

        postings.sort(key=lambda item: (-item[0], item[1].url))
        return tuple(posting for _, posting in postings[: li_query.limit])

    def fetch_detail(self, source_job_id: str) -> Optional[pm.JobPosting]:
        url = _text(source_job_id)
        if not url:
            return None
        try:
            raw = self._runner.detail(url)
        except Exception as exc:  # noqa: BLE001 - normalize into a typed error
            raise LinkedInRunnerError("detail", cause=exc) from exc
        if not isinstance(raw, Mapping) or not raw:
            return None
        return _parse_job(raw, fallback_url=url).to_posting()

    def healthcheck(self) -> bool:
        """Return runner reachability without calling ``search``/``detail``."""

        probe = getattr(self._runner, "healthcheck", None)
        if callable(probe):
            try:
                return bool(probe())
            except Exception:  # noqa: BLE001 - healthchecks must never raise
                return False
        return True

    # -- query / filtering ------------------------------------------------ #
    def build_query(self, query: pm.SearchQuery) -> LinkedInSearchQuery:
        """Translate a monitor query into a LinkedIn runner query."""

        extra = dict(query.extra or {})
        keywords = _text(query.keywords) or self.default_keywords
        easy_apply = bool(
            extra.get("easy_apply", extra.get("easyApply", False))
        )
        remote = bool(extra.get("remote", False)) or bool(query.remote_only)
        salary_min = float(
            extra.get("salary_min_usd_month", self.salary_min_usd_month)
        )
        salary_max = float(
            extra.get("salary_max_usd_month", self.salary_max_usd_month)
        )
        limit = query.limit if query.limit is not None else self.limit
        limit = max(0, min(int(limit), self.limit))
        return LinkedInSearchQuery(
            keywords=keywords,
            geo=_text(query.location),
            easy_apply=easy_apply,
            remote=remote,
            salary_min_usd_month=salary_min,
            salary_max_usd_month=salary_max,
            limit=limit,
            broad=bool(extra.get("broad", False)),
            posted_within_days=max(
                0, min(365, int(extra.get("posted_within_days", 0) or 0))
            ),
        )

    def _accept(self, job: LinkedInJob, query: LinkedInSearchQuery) -> bool:
        if not job.url:
            return False
        if query.easy_apply and not job.easy_apply:
            return False
        if query.remote and job.remote is not True:
            return False
        if query.broad:
            # Explicit user search: keep the cards LinkedIn returned; the
            # strict role/offshore/salary heuristics are for the daily monitor.
            return True
        if not is_role_match(job):
            return False
        if not is_gringa(job):
            return False
        if job.salary_usd_month is not None:
            if (
                query.salary_min_usd_month > 0
                and job.salary_usd_month < query.salary_min_usd_month
            ):
                return False
            if (
                query.salary_max_usd_month > 0
                and job.salary_usd_month > query.salary_max_usd_month
            ):
                return False
        return True
