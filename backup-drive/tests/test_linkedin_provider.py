"""Offline tests for the LinkedIn job-source provider.

No browser, network, credentials or filesystem access: a fake
:class:`linkedin_provider.LinkedInBrowserRunner` is injected everywhere.
"""

from __future__ import annotations

import pytest

import linkedin_provider as lp
import personal_monitor as pm


# --------------------------------------------------------------------------- #
# fakes + fixtures
# --------------------------------------------------------------------------- #
class FakeRunner:
    """In-memory stand-in for the real browser adapter."""

    def __init__(
        self,
        results=None,
        *,
        detail_map=None,
        search_error: Exception | None = None,
        detail_error: Exception | None = None,
        healthcheck_value: bool | None = None,
    ) -> None:
        self.results = list(results or [])
        self.detail_map = dict(detail_map or {})
        self.search_error = search_error
        self.detail_error = detail_error
        self.healthcheck_value = healthcheck_value
        self.search_calls: list[lp.LinkedInSearchQuery] = []
        self.detail_calls: list[str] = []

    def search(self, query: lp.LinkedInSearchQuery):
        self.search_calls.append(query)
        if self.search_error is not None:
            raise self.search_error
        return list(self.results)

    def detail(self, url: str):
        self.detail_calls.append(url)
        if self.detail_error is not None:
            raise self.detail_error
        return self.detail_map.get(url, {})

    def healthcheck(self) -> bool:  # only used when explicitly configured
        if self.healthcheck_value is None:
            raise AssertionError("healthcheck should not be called")
        return self.healthcheck_value


def make_raw(**overrides):
    data = {
        "url": "https://www.linkedin.com/jobs/view/1",
        "title": "Python Backend Engineer",
        "company": "Acme",
        "location": "Remote - LATAM",
        "remote": True,
        "salary": "$5,000/month",
        "easy_apply": True,
        "description": "Python FastAPI backend microservices",
    }
    data.update(overrides)
    return data


def make_job(**overrides) -> lp.LinkedInJob:
    data = {
        "url": "https://www.linkedin.com/jobs/view/1",
        "title": "Python Backend Engineer",
        "company": "Acme",
        "location": "Remote - LATAM",
        "remote": True,
        "salary_text": "$5,000/month",
        "salary_usd_month": 5000.0,
        "easy_apply": True,
        "description_excerpt": "Python FastAPI backend microservices",
    }
    data.update(overrides)
    return lp.LinkedInJob(**data)


# --------------------------------------------------------------------------- #
# salary normalization
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "text, expected",
    [
        ("$30/hour", 4800.0),
        ("$25-35/hr", 4800.0),
        ("$60,000/year", 5000.0),
        ("$72k/year", 6000.0),
        ("$5,000/month", 5000.0),
        ("$4,000 - $6,000 / month", 5000.0),
        ("30 USD per hour", 4800.0),
        ("60000 USD annually", 5000.0),
    ],
)
def test_salary_normalization(text, expected):
    assert lp.normalize_salary_usd_month(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "competitive",
        "R$ 10.000/mês",
        "€4.000/month",
        "$5,000",  # no period -> unknown, not invented
        "salary negotiable",
    ],
)
def test_salary_unknown_cases(text):
    assert lp.normalize_salary_usd_month(text) is None


def test_salary_known_flag():
    known = make_job(salary_usd_month=5000.0)
    unknown = make_job(salary_text="Competitive", salary_usd_month=None)
    assert known.salary_known is True
    assert unknown.salary_known is False


# --------------------------------------------------------------------------- #
# role focus
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "title, description, expected",
    [
        ("Python Backend Engineer", "Django REST APIs", True),
        ("Backend Engineer", "FastAPI services", True),
        ("AI Engineer", "Python and LLM pipelines", True),
        ("Automation Engineer", "Python RPA", True),
        ("Senior Software Engineer", "Python, backend, Django", True),
        ("Frontend React Engineer", "TypeScript and CSS", False),
        ("Backend Engineer (Java)", "Spring, Kafka, AWS", False),
        ("Data Analyst", "Python and SQL", False),
        ("Marketing Manager", "Growth and paid ads", False),
    ],
)
def test_role_match(title, description, expected):
    job = make_job(title=title, description_excerpt=description)
    assert lp.is_role_match(job) is expected


def test_role_keyword_ai_does_not_match_email():
    job = make_job(
        title="Email Automation Engineer",
        description_excerpt="Python email automation",
    )
    # "automation" satisfies the secondary group; "email" must not count as "ai".
    assert lp.is_role_match(job) is True
    assert lp._keyword_present("email", "ai") is False
    # And an email-only backend role does not inherit a false "ai" hit.
    assert lp.is_role_match(make_job(title="Email Backend Engineer", description_excerpt="Python")) is False


# --------------------------------------------------------------------------- #
# gringa filter
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "location, expected",
    [
        ("São Paulo, Brazil", True),
        ("Brazil", True),
        ("Belo Horizonte", True),
        ("Remote - LATAM", False),
        ("Remote", False),
        ("Worldwide", False),
        ("", False),
    ],
)
def test_brazil_only(location, expected):
    assert lp.is_brazil_only(make_job(location=location)) is expected


def test_portuguese_only():
    portuguese = (
        "Vaga para desenvolvedor backend. Requisitos: experiência com Python, "
        "conhecimento em Django. Benefícios, salário e jornada."
    )
    english = (
        "We are hiring a backend engineer with experience in Python and Django. "
        "Benefits and salary are competitive."
    )
    assert lp.is_portuguese_only(portuguese) is True
    assert lp.is_portuguese_only(english) is False


def test_is_gringa_combines_filters():
    assert lp.is_gringa(make_job(location="Remote - LATAM")) is True
    assert (
        lp.is_gringa(
            make_job(
                location="São Paulo, Brazil",
                description_excerpt="Vaga para desenvolvedor. Requisitos, experiência e benefícios.",
            )
        )
        is False
    )
    assert (
        lp.is_gringa(
            make_job(
                location="Remote",
                description_excerpt=(
                    "Vaga para desenvolvedor. Requisitos: experiência, "
                    "conhecimento e benefícios."
                ),
            )
        )
        is False
    )


# --------------------------------------------------------------------------- #
# query defaults + translation
# --------------------------------------------------------------------------- #
def test_linkedin_search_query_defaults():
    query = lp.LinkedInSearchQuery()
    assert query.salary_min_usd_month == 4000
    assert query.salary_max_usd_month == 7000
    assert query.limit == lp.DEFAULT_LIMIT
    assert query.keywords == lp.DEFAULT_KEYWORDS


def test_build_query_translates_monitor_query():
    runner = FakeRunner()
    provider = lp.LinkedInSourceProvider(runner)
    built = provider.build_query(
        pm.SearchQuery(
            keywords="",
            location="LATAM",
            remote_only=True,
            limit=10,
            page=3,
            extra={"easy_apply": True, "salary_min_usd_month": 4500},
        )
    )
    assert built.keywords == lp.DEFAULT_KEYWORDS
    assert built.geo == "LATAM"
    assert built.easy_apply is True
    assert built.remote is True
    assert built.salary_min_usd_month == 4500
    assert built.salary_max_usd_month == 7000
    assert built.limit == 10


def test_build_query_caps_limit_to_provider():
    provider = lp.LinkedInSourceProvider(FakeRunner(), limit=7)
    built = provider.build_query(pm.SearchQuery(limit=50))
    assert built.limit == 7


# --------------------------------------------------------------------------- #
# provider search: parsing, filtering, easy apply, limit, sorting
# --------------------------------------------------------------------------- #
def test_search_returns_normalized_postings_and_calls_runner_once():
    runner = FakeRunner([make_raw()])
    provider = lp.LinkedInSourceProvider(runner)

    postings = provider.search(pm.SearchQuery(limit=10))

    assert len(postings) == 1
    posting = postings[0]
    assert isinstance(posting, pm.JobPosting)
    assert posting.source == "linkedin"
    assert posting.source_job_id == "https://www.linkedin.com/jobs/view/1"
    assert posting.title == "Python Backend Engineer"
    assert posting.remote is True
    assert "easy_apply" in posting.tags
    assert "remote" in posting.tags
    assert runner.search_calls == [runner.search_calls[0]]
    assert isinstance(runner.search_calls[0], lp.LinkedInSearchQuery)
    assert runner.detail_calls == []


def test_search_excludes_non_role_and_non_gringa():
    runner = FakeRunner(
        [
            make_raw(url="https://x/1", title="Frontend React", description="TypeScript"),
            make_raw(
                url="https://x/2",
                location="São Paulo, Brazil",
                description="Vaga com requisitos, experiência e benefícios.",
            ),
            make_raw(
                url="https://x/3",
                title="Desenvolvedor Python",
                location="Remote",
                description="Vaga com requisitos, experiência e benefícios.",
            ),
            make_raw(url="https://x/4"),
        ]
    )
    provider = lp.LinkedInSourceProvider(runner)

    postings = provider.search(pm.SearchQuery(limit=10))

    assert [p.url for p in postings] == ["https://x/4"]


def test_search_salary_band_keeps_unknown_and_flags_it():
    runner = FakeRunner(
        [
            make_raw(url="https://x/in", salary="$5,000/month"),
            make_raw(url="https://x/high", salary="$8,000/month"),
            make_raw(url="https://x/low", salary="$3,000/month"),
            make_raw(url="https://x/unknown", salary="Competitive"),
        ]
    )
    provider = lp.LinkedInSourceProvider(runner)

    postings = provider.search(pm.SearchQuery(limit=10))
    urls = {p.url for p in postings}

    assert urls == {"https://x/in", "https://x/unknown"}
    unknown = next(p for p in postings if p.url == "https://x/unknown")
    assert "salary_unknown" in unknown.tags
    assert unknown.salary == "Competitive"


def test_search_easy_apply_filter():
    runner = FakeRunner(
        [
            make_raw(url="https://x/easy", easy_apply=True),
            make_raw(url="https://x/manual", easy_apply=False),
        ]
    )
    provider = lp.LinkedInSourceProvider(runner)

    postings = provider.search(
        pm.SearchQuery(limit=10, extra={"easy_apply": True})
    )

    assert [p.url for p in postings] == ["https://x/easy"]


def test_search_remote_filter():
    runner = FakeRunner(
        [
            make_raw(url="https://x/remote", remote=True),
            make_raw(url="https://x/office", remote=False, location="New York"),
        ]
    )
    provider = lp.LinkedInSourceProvider(runner)

    postings = provider.search(
        pm.SearchQuery(limit=10, remote_only=True)
    )

    assert [p.url for p in postings] == ["https://x/remote"]


def test_search_respects_limit():
    runner = FakeRunner(
        [make_raw(url=f"https://x/{i}", title="Python Backend Engineer") for i in range(10)]
    )
    provider = lp.LinkedInSourceProvider(runner)

    postings = provider.search(pm.SearchQuery(limit=3))

    assert len(postings) == 3
    assert runner.search_calls[0].limit == 3


def test_search_zero_limit_does_not_call_runner():
    runner = FakeRunner([make_raw()])
    provider = lp.LinkedInSourceProvider(runner)

    assert provider.search(pm.SearchQuery(limit=0)) == ()
    assert runner.search_calls == []


def test_search_sorts_by_score_then_url():
    runner = FakeRunner(
        [
            make_raw(
                url="https://x/plain",
                title="Backend Engineer",
                description="Django",
                location="",
                remote=False,
                salary="Competitive",
                easy_apply=False,
            ),
            make_raw(
                url="https://x/best",
                title="Python Backend Engineer",
                description="Python FastAPI",
                remote=True,
                salary="$5,000/month",
                easy_apply=True,
            ),
        ]
    )
    provider = lp.LinkedInSourceProvider(runner)

    postings = provider.search(pm.SearchQuery(limit=10))

    assert [p.url for p in postings] == ["https://x/best", "https://x/plain"]


def test_search_skips_non_mapping_and_missing_url_entries():
    runner = FakeRunner(
        [
            "not-a-dict",
            {"title": "Python Backend Engineer", "salary": "$5,000/month"},
            make_raw(url="https://x/ok"),
        ]
    )
    provider = lp.LinkedInSourceProvider(runner)

    postings = provider.search(pm.SearchQuery(limit=10))

    assert [p.url for p in postings] == ["https://x/ok"]


def test_search_rejects_wrong_query_type():
    provider = lp.LinkedInSourceProvider(FakeRunner())

    with pytest.raises(TypeError):
        provider.search("not a query")  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# fetch_detail + healthcheck
# --------------------------------------------------------------------------- #
def test_fetch_detail_uses_runner_and_falls_back_to_url():
    url = "https://www.linkedin.com/jobs/view/9"
    runner = FakeRunner(
        detail_map={
            url: {
                "title": "Python Backend Engineer",
                "description": "Django, FastAPI",
                "salary": "$6,000/month",
            }
        }
    )
    provider = lp.LinkedInSourceProvider(runner)

    posting = provider.fetch_detail(url)

    assert posting is not None
    assert posting.source_job_id == url
    assert posting.url == url
    assert posting.company == ""
    assert runner.detail_calls == [url]


def test_fetch_detail_empty_or_missing_returns_none():
    runner = FakeRunner(detail_map={})
    provider = lp.LinkedInSourceProvider(runner)

    assert provider.fetch_detail("") is None
    assert provider.fetch_detail("https://x/missing") is None
    assert runner.detail_calls == ["https://x/missing"]


def test_healthcheck_without_runner_probe_is_true():
    class MinimalRunner:
        def search(self, query):  # pragma: no cover - not called
            return []

        def detail(self, url):  # pragma: no cover - not called
            return {}

    provider = lp.LinkedInSourceProvider(MinimalRunner())
    assert provider.healthcheck() is True


def test_healthcheck_uses_runner_probe_and_swallows_errors():
    assert (
        lp.LinkedInSourceProvider(FakeRunner(healthcheck_value=True)).healthcheck()
        is True
    )
    assert (
        lp.LinkedInSourceProvider(FakeRunner(healthcheck_value=False)).healthcheck()
        is False
    )

    class Exploding(FakeRunner):
        def healthcheck(self) -> bool:
            raise RuntimeError("boom token=supersecret")

    assert lp.LinkedInSourceProvider(Exploding()).healthcheck() is False


def test_capabilities_are_secret_free():
    caps = lp.LinkedInSourceProvider(FakeRunner()).capabilities()
    assert isinstance(caps, pm.ProviderCapabilities)
    assert caps.supports_search is True
    assert caps.supports_detail is True
    assert caps.requires_auth is False
    assert "linkedin" in caps.notes


# --------------------------------------------------------------------------- #
# runner failures are typed and secret-free
# --------------------------------------------------------------------------- #
def test_runner_search_failure_is_typed():
    runner = FakeRunner(search_error=RuntimeError("hidden token=supersecret"))
    provider = lp.LinkedInSourceProvider(runner)

    with pytest.raises(lp.LinkedInRunnerError) as info:
        provider.search(pm.SearchQuery(limit=10))

    error = info.value
    assert error.operation == "search"
    assert error.cause_type == "RuntimeError"
    assert "supersecret" not in str(error)
    assert isinstance(error.__cause__, RuntimeError)


def test_runner_detail_failure_is_typed():
    runner = FakeRunner(detail_error=ValueError("hidden token=supersecret"))
    provider = lp.LinkedInSourceProvider(runner)

    with pytest.raises(lp.LinkedInRunnerError) as info:
        provider.fetch_detail("https://x/1")

    error = info.value
    assert error.operation == "detail"
    assert error.cause_type == "ValueError"
    assert "supersecret" not in str(error)


# --------------------------------------------------------------------------- #
# no side effects
# --------------------------------------------------------------------------- #
def test_construction_and_search_have_no_hidden_side_effects():
    raw = make_raw()
    runner = FakeRunner([raw])
    provider = lp.LinkedInSourceProvider(runner)

    # Constructing / describing the provider must not drive the runner.
    provider.capabilities()
    assert runner.search_calls == []
    assert runner.detail_calls == []

    provider.search(pm.SearchQuery(limit=10))

    # Only the read-only search lane ran; detail was never touched.
    assert len(runner.search_calls) == 1
    assert runner.detail_calls == []
    # The provider did not mutate the raw payload it was handed.
    assert raw == make_raw()


def test_module_exposes_only_the_offline_adapter():
    # Guard against accidentally importing a live client/network module.
    assert not hasattr(lp, "httpx")
    assert not hasattr(lp, "requests")
    assert lp.PROVIDER_NAME == "linkedin"


def test_offshore_consultancy_with_brazil_remote_is_gringa():
    job = make_job(
        company="Velozient",
        location="Brasil (Remoto)",
        description_excerpt="Python backend for a US client; staff augmentation",
    )
    assert lp.is_offshore_friendly(job) is True
    assert lp.is_gringa(job) is True
    assert lp.score_job(job) > 0


def test_brazil_only_without_offshore_is_not_gringa():
    job = make_job(
        company="Empresa Local",
        location="São Paulo, SP (Remoto)",
        description_excerpt="Vaga para desenvolvedor Python na empresa, requisitos e experiência",
    )
    assert lp.is_offshore_friendly(job) is False
    assert lp.is_gringa(job) is False


def test_offshore_marker_accepts_portuguese_listing():
    job = make_job(
        company="Ballastlane",
        location="Brasil (Remoto)",
        description_excerpt="Consultoria aloca desenvolvedor LATAM em cliente gringo; vaga e requisitos",
    )
    assert lp.is_gringa(job) is True


def test_brazil_remote_english_listing_is_gringa():
    job = make_job(
        company="Sofira",
        location="Brasil (Remoto)",
        title="Full Stack Developer (Python)",
        description_excerpt="About Sofira. We build AI agents and automation for a global client.",
    )
    assert lp.is_role_match(job) is True
    assert lp.is_gringa(job) is True


def test_fullstack_flask_counts_as_python_role():
    job = make_job(
        title="Senior Python/Flask+React Fullstack Engineer",
        description_excerpt="Python Flask React remote Latin America",
    )
    assert lp.is_role_match(job) is True


def test_broad_query_keeps_cards_rejected_by_strict_role_filters():
    runner = FakeRunner(
        [
            make_raw(
                title="Java Developer",
                description="Java Spring microservices",
                salary="$2,000/month",
                location="São Paulo",
                remote=False,
            )
        ]
    )
    provider = lp.LinkedInSourceProvider(runner)

    strict = provider.search(pm.SearchQuery(keywords="python", limit=10))
    broad = provider.search(
        pm.SearchQuery(keywords="python", limit=10, extra={"broad": True})
    )

    assert strict == ()
    assert len(broad) == 1
    assert broad[0].title == "Java Developer"


def test_build_query_carries_broad_flag():
    provider = lp.LinkedInSourceProvider(FakeRunner())
    built = provider.build_query(
        pm.SearchQuery(keywords="python backend", limit=3, extra={"broad": True})
    )

    assert built.broad is True
    assert built.keywords == "python backend"
