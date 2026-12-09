"""Freelancer.com project and bid alerts for Assistant.

The module is deliberately small and dependency-injected:

* :class:`FreelancerClient` reads the public Freelancer project API.  It never
  logs URLs, tokens or raw payloads and is constructed lazily so importing the
  bot does not open a socket.
* :class:`FreelancerStore` keeps seen projects, tracked bids and the last scan
  timestamp in the same SQLite file used by the rest of the bot.  It stores
  only public project metadata (id, title, url, budget), never account data.
* :class:`FreelancerMonitor` filters new projects, renders a short Portuguese
  digest and checks the status of the bids the operator is tracking.

The monitor is **off** unless the bot config explicitly enables it.  Delivery
uses the existing Telegram client and the configured group chat; failures are
returned as a boolean and never break telegram polling.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

__all__ = [
    "DEFAULT_API_BASE",
    "DEFAULT_QUERIES",
    "DEFAULT_KEYWORDS",
    "DEFAULT_EXCLUDE",
    "FreelancerProject",
    "FreelancerStore",
    "FreelancerClient",
    "FreelancerMonitor",
    "normalize_project",
    "project_matches",
    "rank_projects",
    "render_digest",
    "render_bid_updates",
    "parse_tracked",
]

LOGGER = logging.getLogger("telegram_bot.freelancer")

DEFAULT_API_BASE = "https://www.freelancer.com/api/projects/0.1"
DEFAULT_QUERIES = (
    "python web scraping|python automation|llm rag|fastapi django|browser automation"
)
DEFAULT_KEYWORDS = (
    "python|django|fastapi|flask|scrap|crawl|playwright|scrapy|celery|automation|"
    "automat|llm|rag|openai|gpt|api|bot|pipeline|etl|n8n|rpa|data extraction"
)
DEFAULT_EXCLUDE = (
    "commission|data entry|virtual assistant|graphic design|logo|wordpress|shopify|"
    "wix|android|flutter|solidity|blockchain|crypto|trading|game|video editor|"
    "copywriting|seo|marketing|social media|lead generation only|telemarketing|"
    "appointment setter|typing|translation|mentor|mentoring|tutor|tutoring|coach|"
    "coursework|thesis|labelling|labeling|litigation|credit bureau|legal|law firm|"
    "attorney|medical billing|insurance claim"
)

#: A project must match one of these core terms; secondary keywords alone
#: (``api``, ``automation``, ``bot``) are too noisy to qualify a project.
_CORE_KEYWORDS = re.compile(
    r"(?<![a-z0-9])(?:"
    r"python|django|fastapi|flask|scrapy|playwright|celery|llm|rag|openai|gpt|"
    r"n8n|rpa|computer vision|"
    r"scrap(?:e|er|ers|ing|ed)|crawl(?:er|ers|ing|ed)"
    r")(?![a-z0-9])",
    re.I,
)

#: On-site/local-only roles are not eligible for the remote USD search.
_LOCATION_BLOCK = re.compile(
    r"(?:work\s+from\s+office|on[-\s]?site|local\s+only|must\s+be\s+based|"
    r"relocation\s+required|only\s+from\s+(?:uk|us|usa|india|canada|australia)|"
    r"(?:us|uk|india|canada|australia)\s+only|hybrid\s+working)",
    re.I,
)
DEFAULT_MAX_BIDS = 150
DEFAULT_MIN_FIXED_USD = 150.0
DEFAULT_MIN_HOURLY_USD = 15.0
DEFAULT_MAX_AGE_DAYS = 14
DEFAULT_LIMIT = 5
DEFAULT_INTERVAL_SECONDS = 1800

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
_MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_MAX_TEXT = 300
_MAX_DESCRIPTION = 2200
_SAFE_PROJECT_ID = re.compile(r"^[0-9]{1,20}$")


class FreelancerError(Exception):
    """Safe Freelancer API failure (never includes the response body)."""


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _text(value: object, limit: int = _MAX_TEXT) -> str:
    return " ".join(str(value or "").split())[:limit]


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return number if number == number else default  # NaN guard


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _split_list(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items = re.split(r"[|,\n]+", value)
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        items = [str(item) for item in value]
    else:
        return ()
    cleaned: list[str] = []
    for item in items:
        token = _text(item, 120).lower()
        if token and token not in cleaned:
            cleaned.append(token)
    return tuple(cleaned)


def _keyword_pattern(words: Sequence[str]) -> Optional[re.Pattern[str]]:
    if not words:
        return None
    parts: list[str] = []
    for word in words:
        escaped = re.escape(word)
        # Match morphological variants for common action words.
        if len(word) >= 4:
            escaped = escaped + r"\w*"
        parts.append(escaped)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(parts) + r")(?![a-z0-9])", re.I)


def _hours_or_days(age_days: float) -> str:
    if age_days < 1.0 / 24.0:
        return "<1h"
    if age_days < 1.0:
        return f"{max(1, int(age_days * 24))}h"
    if age_days < 30:
        return f"{age_days:.1f}d".replace(".0d", "d")
    return f"{int(age_days)}d"


def _utc_stamp(timestamp: Optional[float]) -> str:
    if not timestamp:
        return "nunca"
    try:
        return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).strftime(
            "%d/%m %H:%M UTC"
        )
    except (ValueError, OSError):
        return "?"


def _ago(timestamp: Optional[float], now: float) -> str:
    if not timestamp:
        return "nunca"
    minutes = max(0, int((now - float(timestamp)) / 60))
    if minutes < 60:
        return f"há {minutes} min"
    hours = minutes // 60
    if hours < 24:
        return f"há {hours}h"
    return f"há {hours // 24}d"


# --------------------------------------------------------------------------- #
# project model + filtering
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FreelancerProject:
    id: int
    title: str
    url: str
    budget_usd: float
    budget_type: str
    bids: int
    age_days: float
    submitted_at: float
    currency: str
    skills: tuple[str, ...] = ()
    description: str = ""

    def to_row(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "budget_usd": self.budget_usd,
            "budget_type": self.budget_type,
            "bids": self.bids,
            "age_days": self.age_days,
            "submitted_at": self.submitted_at,
            "currency": self.currency,
            "skills": list(self.skills),
        }


def _project_skills(raw: Mapping[str, Any]) -> tuple[str, ...]:
    names: list[str] = []
    jobs = raw.get("jobs")
    if isinstance(jobs, Sequence) and not isinstance(jobs, (str, bytes)):
        for job in jobs:
            if isinstance(job, Mapping):
                name = _text(job.get("name"), 60)
                if name and name not in names:
                    names.append(name)
    skills = raw.get("skills")
    if isinstance(skills, Sequence) and not isinstance(skills, (str, bytes)):
        for skill in skills:
            if isinstance(skill, Mapping):
                name = _text(skill.get("name"), 60)
            else:
                name = _text(skill, 60)
            if name and name not in names:
                names.append(name)
    return tuple(names[:12])


def normalize_project(
    raw: Mapping[str, Any], *, now: Optional[float] = None
) -> Optional[FreelancerProject]:
    """Normalize one API project or return ``None`` when it is not biddable."""

    if not isinstance(raw, Mapping):
        return None
    if str(raw.get("status") or "").lower() != "active":
        return None
    if raw.get("deleted") or raw.get("nonpublic") or raw.get("hidebids"):
        return None
    frontend = str(raw.get("frontend_project_status") or "").lower()
    if frontend and frontend != "open":
        return None

    project_id = _as_int(raw.get("id"))
    if project_id <= 0:
        return None

    seo = _text(raw.get("seo_url"), 300).strip("/")
    if not seo:
        return None

    title = _text(raw.get("title"), 180) or "Projeto"
    budget = raw.get("budget") if isinstance(raw.get("budget"), Mapping) else {}
    budget_type = str(raw.get("type") or "").lower()
    if budget_type not in {"fixed", "hourly"}:
        return None
    amount = budget.get("maximum")
    if amount is None:
        amount = budget.get("minimum")
    amount = _as_float(amount)
    if amount <= 0:
        return None

    currency = raw.get("currency") if isinstance(raw.get("currency"), Mapping) else {}
    rate = _as_float(currency.get("exchange_rate"), 1.0)
    if rate <= 0:
        rate = 1.0
    currency_code = _text(currency.get("code"), 8).upper() or "USD"

    submitted = _as_float(raw.get("submitdate"))
    if submitted <= 0:
        return None
    current = time.time() if now is None else float(now)
    age_days = max(0.0, (current - submitted) / 86400.0)

    description = _text(
        raw.get("description") or raw.get("preview_description"), _MAX_DESCRIPTION
    )
    return FreelancerProject(
        id=project_id,
        title=title,
        url=f"https://www.freelancer.com/projects/{seo}",
        budget_usd=round(amount * rate, 2),
        budget_type=budget_type,
        bids=max(0, _as_int((raw.get("bid_stats") or {}).get("bid_count"))),
        age_days=age_days,
        submitted_at=submitted,
        currency=currency_code,
        skills=_project_skills(raw),
        description=description,
    )


def project_matches(
    project: FreelancerProject,
    *,
    keywords: Sequence[str],
    exclude: Sequence[str],
    max_bids: int = DEFAULT_MAX_BIDS,
    min_fixed_usd: float = DEFAULT_MIN_FIXED_USD,
    min_hourly_usd: float = DEFAULT_MIN_HOURLY_USD,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
) -> bool:
    if project.bids >= max(1, int(max_bids)):
        return False
    if project.age_days > max(1, int(max_age_days)):
        return False
    if project.budget_type == "fixed" and project.budget_usd < float(min_fixed_usd):
        return False
    if project.budget_type == "hourly" and project.budget_usd < float(min_hourly_usd):
        return False

    title_skills = " ".join((project.title, " ".join(project.skills)))
    haystack = " ".join((title_skills, project.description))
    if not _CORE_KEYWORDS.search(haystack):
        return False
    if _LOCATION_BLOCK.search(project.description):
        return False
    positive = _keyword_pattern(tuple(keywords))
    negative = _keyword_pattern(tuple(exclude))
    if positive is not None and not positive.search(haystack):
        return False
    # Negative terms apply to the title/skills only: a Python CRM project can
    # legitimately mention "marketing" in the description without being a
    # marketing job.
    if negative is not None and negative.search(title_skills):
        return False
    return True


def _project_score(project: FreelancerProject) -> float:
    text = " ".join((project.title, project.description, " ".join(project.skills))).lower()
    score = 0.0
    if re.search(r"(?:scrap|crawl|playwright|scrapy)", text):
        score += 3.0
    if re.search(r"(?:llm|rag|openai|gpt|chatbot)", text):
        score += 3.0
    if re.search(r"(?:python|django|fastapi|flask)", text):
        score += 2.0
    if re.search(r"(?:celery|pipeline|etl)", text):
        score += 1.5
    if re.search(r"(?:automation|automat|bot|n8n|rpa)", text):
        score += 1.0
    if project.budget_type == "fixed":
        score += min(4.0, project.budget_usd / 500.0)
    else:
        score += min(3.0, project.budget_usd / 15.0)
    score += max(0.0, 4.0 - project.age_days / 2.0)
    score += max(0.0, 3.0 - project.bids / 30.0)
    return score


def rank_projects(projects: Iterable[FreelancerProject]) -> list[FreelancerProject]:
    return sorted(
        projects,
        key=lambda project: (
            _project_score(project),
            project.submitted_at,
            -project.bids,
        ),
        reverse=True,
    )


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def _format_budget(project: FreelancerProject) -> str:
    if project.budget_type == "hourly":
        return f"${project.budget_usd:,.0f}/h"
    return f"${project.budget_usd:,.0f} fixo"


def render_digest(projects: Sequence[FreelancerProject], *, limit: int = DEFAULT_LIMIT) -> str:
    shown = list(projects[: max(1, int(limit))])
    if not shown:
        return ""
    header = f"[FL] 🔎 {len(shown)} projeto{'s' if len(shown) != 1 else ''} novo{'s' if len(shown) != 1 else ''} no Freelancer"
    lines = [header]
    for index, project in enumerate(shown, start=1):
        lines.append(f"{index}. {_text(project.title, 95)}")
        meta = [
            _format_budget(project),
            f"{project.bids} bids",
            _hours_or_days(project.age_days),
        ]
        if project.skills:
            meta.append(", ".join(project.skills[:3]))
        lines.append("   " + " · ".join(meta))
        lines.append(f"   {project.url}")
    hidden = len(projects) - len(shown)
    if hidden > 0:
        lines.append(f"… +{hidden} não mostrado{'s' if hidden != 1 else ''}")
    return "\n".join(lines)[:3900]


def render_bid_updates(updates: Sequence[Mapping[str, Any]]) -> str:
    if not updates:
        return ""
    lines = ["[FL] 📌 Atualização nos seus bids"]
    for update in updates:
        lines.append(f"• {_text(update.get('title'), 95) or 'Projeto'}")
        scope = _text(update.get("scope"), 20) or "status"
        lines.append(
            f"  {scope}: {_text(update.get('old'), 30) or '?'} → "
            f"{_text(update.get('new'), 30) or '?'}"
        )
        if update.get("note"):
            lines.append(f"  {_text(update.get('note'), 120)}")
        if update.get("url"):
            lines.append(f"  {_text(update.get('url'), 500)}")
    return "\n".join(lines)[:3900]


# --------------------------------------------------------------------------- #
# durable store
# --------------------------------------------------------------------------- #
_SCHEMA = """
CREATE TABLE IF NOT EXISTS freelancer_projects (
    project_id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS freelancer_bids (
    project_id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    last_state TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT '',
    last_bid_state TEXT NOT NULL DEFAULT '',
    last_bids INTEGER,
    checked_at REAL,
    alerted_at REAL
);
CREATE TABLE IF NOT EXISTS freelancer_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class FreelancerStore:
    """SQLite-backed seen list and tracked-bid state."""

    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self._clock = clock
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._open()

    def __repr__(self) -> str:  # noqa: D105 - never print rows
        return f"FreelancerStore(path={str(self.path)!r})"

    __str__ = __repr__

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(_SCHEMA)
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(freelancer_bids)").fetchall()
        }
        if "last_bid_state" not in columns:
            conn.execute(
                "ALTER TABLE freelancer_bids ADD COLUMN "
                "last_bid_state TEXT NOT NULL DEFAULT ''"
            )
        conn.commit()
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(f"{self.path}{suffix}").chmod(0o600)
            except OSError:
                pass
        self._conn = conn

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._open()
        assert self._conn is not None
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    # -- seen projects ---------------------------------------------------- #
    def is_seen(self, project_id: int) -> bool:
        with self._lock:
            row = self._connection().execute(
                "SELECT 1 FROM freelancer_projects WHERE project_id = ?",
                (int(project_id),),
            ).fetchone()
        return row is not None

    def mark_seen(self, projects: Iterable[FreelancerProject]) -> int:
        now = float(self._clock())
        count = 0
        with self._lock:
            conn = self._connection()
            with conn:
                for project in projects:
                    conn.execute(
                        "INSERT INTO freelancer_projects "
                        "(project_id, url, title, first_seen, last_seen) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(project_id) DO UPDATE SET "
                        "url = excluded.url, title = excluded.title, "
                        "last_seen = excluded.last_seen",
                        (
                            int(project.id),
                            project.url,
                            project.title,
                            now,
                            now,
                        ),
                    )
                    count += 1
        return count

    def seen_count(self) -> int:
        with self._lock:
            row = self._connection().execute(
                "SELECT COUNT(*) AS n FROM freelancer_projects"
            ).fetchone()
        return int(row["n"] if row else 0)

    # -- tracked bids ----------------------------------------------------- #
    def sync_tracked(self, items: Sequence[Mapping[str, Any]]) -> None:
        now = float(self._clock())
        with self._lock:
            conn = self._connection()
            with conn:
                for item in items:
                    project_id = _as_int(item.get("id"))
                    url = _text(item.get("url"), 500)
                    if project_id <= 0 or not url:
                        continue
                    title = _text(item.get("title"), 180) or f"Projeto {project_id}"
                    note = _text(item.get("note"), 120)
                    conn.execute(
                        "INSERT INTO freelancer_bids "
                        "(project_id, url, title, note, last_state, last_status, "
                        " last_bid_state, last_bids, checked_at, alerted_at) "
                        "VALUES (?, ?, ?, ?, '', '', '', NULL, NULL, NULL) "
                        "ON CONFLICT(project_id) DO UPDATE SET "
                        "url = excluded.url, title = excluded.title, note = excluded.note",
                        (project_id, url, title, note),
                    )
                    conn.execute(
                        "INSERT INTO freelancer_projects "
                        "(project_id, url, title, first_seen, last_seen) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(project_id) DO UPDATE SET "
                        "url = excluded.url, title = excluded.title, "
                        "last_seen = excluded.last_seen",
                        (project_id, url, title, now, now),
                    )

    def tracked(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection().execute(
                "SELECT project_id, url, title, note, last_state, last_status, "
                "last_bid_state, last_bids, checked_at, alerted_at "
                "FROM freelancer_bids ORDER BY project_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def update_bid_state(
        self,
        project_id: int,
        *,
        state: str,
        status: str,
        bids: Optional[int],
        alerted: bool,
        bid_state: str = "",
    ) -> None:
        now = float(self._clock())
        with self._lock:
            conn = self._connection()
            with conn:
                conn.execute(
                    "UPDATE freelancer_bids SET last_state = ?, last_status = ?, "
                    "last_bid_state = ?, last_bids = ?, checked_at = ?, "
                    "alerted_at = CASE WHEN ? THEN ? ELSE alerted_at END "
                    "WHERE project_id = ?",
                    (
                        _text(state, 40),
                        _text(status, 40),
                        _text(bid_state, 40),
                        bids,
                        now,
                        1 if alerted else 0,
                        now,
                        int(project_id),
                    ),
                )

    # -- metadata --------------------------------------------------------- #
    def meta_get(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._connection().execute(
                "SELECT value FROM freelancer_meta WHERE key = ?", (str(key),)
            ).fetchone()
        return str(row["value"]) if row else default

    def meta_set(self, key: str, value: str) -> None:
        with self._lock:
            conn = self._connection()
            with conn:
                conn.execute(
                    "INSERT INTO freelancer_meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(key), str(value)),
                )

    def meta_get_float(self, key: str, default: float = 0.0) -> float:
        raw = self.meta_get(key, "")
        return _as_float(raw, default)


def parse_tracked(value: object) -> list[dict[str, Any]]:
    """Parse tracked-bid config from JSON, a mapping or a sequence."""

    data: object = value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
    if isinstance(data, Mapping):
        data = data.get("items") or data.get("bids") or []
    if not isinstance(data, Sequence) or isinstance(data, (str, bytes)):
        return []
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in data:
        if not isinstance(item, Mapping):
            continue
        project_id = _as_int(item.get("id"))
        url = _text(item.get("url"), 500)
        if project_id <= 0 or not url or project_id in seen:
            continue
        if not url.startswith(("https://", "http://")):
            continue
        seen.add(project_id)
        out.append(
            {
                "id": project_id,
                "url": url,
                "title": _text(item.get("title"), 180),
                "note": _text(item.get("note"), 120),
            }
        )
    return out


# --------------------------------------------------------------------------- #
# API client
# --------------------------------------------------------------------------- #
class FreelancerClient:
    """Minimal public-API client with an injectable HTTP client."""

    def __init__(
        self,
        *,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 20.0,
        page_size: int = 50,
        client: Any = None,
    ) -> None:
        self._api_base = (api_base or DEFAULT_API_BASE).rstrip("/")
        self._timeout = max(5.0, float(timeout))
        self._page_size = max(1, min(100, int(page_size)))
        self._client = client
        self._owns_client = client is None
        self._lock = threading.Lock()

    def __repr__(self) -> str:  # noqa: D105
        return f"FreelancerClient(api_base={self._api_base!r})"

    __str__ = __repr__

    def _http(self) -> Any:
        with self._lock:
            if self._client is None:
                import httpx

                self._client = httpx.Client(
                    timeout=httpx.Timeout(self._timeout, connect=min(8.0, self._timeout)),
                    follow_redirects=True,
                    trust_env=False,
                )
                self._owns_client = True
            return self._client

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None

    def _get(self, path: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        response = self._http().get(
            f"{self._api_base}/{path.lstrip('/')}",
            params=dict(params),
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
            timeout=self._timeout,
        )
        status = int(getattr(response, "status_code", 0) or 0)
        if status != 200:
            raise FreelancerError(f"http_{status}")
        content = getattr(response, "content", b"") or b""
        if len(content) > _MAX_RESPONSE_BYTES:
            raise FreelancerError("response_too_large")
        try:
            data = response.json()
        except Exception as exc:  # noqa: BLE001 - keep the body out
            raise FreelancerError("invalid_json") from exc
        if not isinstance(data, Mapping):
            raise FreelancerError("invalid_payload")
        result = data.get("result")
        return result if isinstance(result, Mapping) else {}

    def search(self, query: str) -> list[Mapping[str, Any]]:
        result = self._get(
            "projects/active/",
            {
                "limit": self._page_size,
                "offset": 0,
                "query": query,
                "job_details": "true",
                "full_description": "true",
                "sort": "time_updated",
                "reverse_sort": "true",
            },
        )
        projects = result.get("projects")
        if not isinstance(projects, Sequence) or isinstance(projects, (str, bytes)):
            return []
        return [item for item in projects if isinstance(item, Mapping)]

    def detail(self, project_id: int) -> Optional[Mapping[str, Any]]:
        if not _SAFE_PROJECT_ID.match(str(project_id)):
            return None
        result = self._get(f"projects/{int(project_id)}/", {"job_details": "true"})
        return result if isinstance(result, Mapping) else None

    def my_bid(self, project_id: int, bidder_id: int) -> Optional[Mapping[str, Any]]:
        """Return the operator's own public bid on a project, if visible."""

        if not _SAFE_PROJECT_ID.match(str(project_id)):
            return None
        if _as_int(bidder_id) <= 0:
            return None
        result = self._get(
            f"projects/{int(project_id)}/bids/",
            {"bidders[]": int(bidder_id), "limit": 10, "offset": 0},
        )
        bids = result.get("bids")
        if not isinstance(bids, Sequence) or isinstance(bids, (str, bytes)):
            return None
        for bid in bids:
            if (
                isinstance(bid, Mapping)
                and _as_int(bid.get("bidder_id")) == int(bidder_id)
            ):
                return bid
        return None


# --------------------------------------------------------------------------- #
# monitor
# --------------------------------------------------------------------------- #
class FreelancerMonitor:
    """Scan, dedupe, render and deliver Freelancer alerts."""

    def __init__(
        self,
        *,
        telegram: Any,
        chat_id: str | int,
        db_path: str | Path,
        api_base: str = DEFAULT_API_BASE,
        queries: object = DEFAULT_QUERIES,
        keywords: object = DEFAULT_KEYWORDS,
        exclude: object = DEFAULT_EXCLUDE,
        max_bids: int = DEFAULT_MAX_BIDS,
        min_fixed_usd: float = DEFAULT_MIN_FIXED_USD,
        min_hourly_usd: float = DEFAULT_MIN_HOURLY_USD,
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
        limit: int = DEFAULT_LIMIT,
        interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
        blocked_ids: object = (),
        bidder_id: int = 0,
        tracked: object = (),
        timeout: float = 20.0,
        client: Any = None,
        clock: Callable[[], float] = time.time,
        logger: logging.Logger = LOGGER,
    ) -> None:
        self._telegram = telegram
        self._chat_id = chat_id
        self._queries = _split_list(queries) or _split_list(DEFAULT_QUERIES)
        self._keywords = _split_list(keywords) or _split_list(DEFAULT_KEYWORDS)
        self._exclude = _split_list(exclude)
        self._max_bids = max(1, int(max_bids))
        self._min_fixed_usd = max(0.0, float(min_fixed_usd))
        self._min_hourly_usd = max(0.0, float(min_hourly_usd))
        self._max_age_days = max(1, int(max_age_days))
        self._limit = max(1, min(10, int(limit)))
        self._interval = max(0, int(interval_seconds))
        self._blocked_ids = {
            project_id
            for project_id in (
                _as_int(item) for item in _split_list(blocked_ids)
            )
            if project_id > 0
        }
        self._bidder_id = max(0, _as_int(bidder_id))
        self._clock = clock
        self._logger = logger
        self._store = FreelancerStore(db_path, clock=clock)
        self._client = FreelancerClient(
            api_base=api_base,
            timeout=timeout,
            page_size=50,
            client=client,
        )
        self._tracked = parse_tracked(tracked)
        self._store.sync_tracked(self._tracked)
        self._last_scan_at = self._store.meta_get_float("last_scan_at", 0.0)

    def __repr__(self) -> str:  # noqa: D105
        return (
            f"FreelancerMonitor(queries={len(self._queries)!r}, "
            f"tracked={len(self._tracked)!r})"
        )

    __str__ = __repr__

    def close(self) -> None:
        try:
            self._client.close()
        finally:
            self._store.close()

    # -- public ----------------------------------------------------------- #
    def maybe_run(self, *, force: bool = False) -> bool:
        """Run a scan when due; return True when a message was sent."""

        now = float(self._clock())
        if (
            not force
            and self._last_scan_at
            and self._interval > 0
            and now - self._last_scan_at < self._interval
        ):
            return False

        self._last_scan_at = now
        self._store.meta_set("last_scan_at", str(now))

        sent = False
        try:
            projects = self._scan(now)
            fresh = [p for p in projects if not self._store.is_seen(p.id)]
            fresh = rank_projects(fresh)[: self._limit]
            if fresh:
                message = render_digest(fresh, limit=self._limit)
                if message:
                    self._telegram.send_text(self._chat_id, message)
                    self._store.mark_seen(fresh)
                    sent = True
        except Exception as exc:  # noqa: BLE001 - polling must survive
            self._logger.warning("freelancer scan failed: %s", type(exc).__name__)

        try:
            if self._check_bids(now):
                sent = True
        except Exception as exc:  # noqa: BLE001
            self._logger.warning("freelancer bid check failed: %s", type(exc).__name__)
        return sent

    def status_text(self) -> str:
        now = float(self._clock())
        tracked = self._store.tracked()
        lines = [
            "Freelancer: monitor ativo.",
            f"Último scan: {_ago(self._last_scan_at, now)} "
            f"({_utc_stamp(self._last_scan_at)})",
            f"Projetos vistos: {self._store.seen_count()}",
            f"Bids monitorados: {len(tracked)}",
        ]
        if tracked:
            lines.append("")
            for row in tracked[:25]:
                state = row.get("last_state") or "aguardando"
                bid_state = _text(row.get("last_bid_state"), 30)
                title = _text(row.get("title"), 70) or f"Projeto {row.get('project_id')}"
                note = _text(row.get("note"), 80)
                suffix = f" · {note}" if note else ""
                bid_suffix = f" · bid {bid_state}" if bid_state else ""
                lines.append(f"• {title} — {state}{bid_suffix}{suffix}")
        return "\n".join(lines)[:3500]

    # -- internals -------------------------------------------------------- #
    def _scan(self, now: float) -> list[FreelancerProject]:
        found: list[FreelancerProject] = []
        seen: set[int] = set()
        for query in self._queries:
            try:
                raw_projects = self._client.search(query)
            except Exception as exc:  # noqa: BLE001 - one query must not stop the scan
                self._logger.warning(
                    "freelancer query failed query=%s error=%s",
                    query,
                    type(exc).__name__,
                )
                continue
            for raw in raw_projects:
                project = normalize_project(raw, now=now)
                if project is None or project.id in seen:
                    continue
                if project.id in self._blocked_ids:
                    continue
                if not project_matches(
                    project,
                    keywords=self._keywords,
                    exclude=self._exclude,
                    max_bids=self._max_bids,
                    min_fixed_usd=self._min_fixed_usd,
                    min_hourly_usd=self._min_hourly_usd,
                    max_age_days=self._max_age_days,
                ):
                    continue
                seen.add(project.id)
                found.append(project)
        return found

    def _check_bids(self, now: float) -> bool:
        tracked = self._store.tracked()
        updates: list[dict[str, Any]] = []
        for row in tracked[:30]:
            project_id = _as_int(row.get("project_id"))
            if project_id <= 0:
                continue
            try:
                raw = self._client.detail(project_id)
            except Exception as exc:  # noqa: BLE001 - keep the last state
                self._logger.warning(
                    "freelancer bid detail failed project=%s error=%s",
                    project_id,
                    type(exc).__name__,
                )
                continue
            if not raw:
                continue
            state = _bid_state(raw)
            status = _text(raw.get("status"), 40)
            bids = _as_int((raw.get("bid_stats") or {}).get("bid_count"))
            previous = _text(row.get("last_state"), 40)
            project_changed = bool(previous and state and state != previous)
            if project_changed:
                updates.append(
                    {
                        "scope": "projeto",
                        "title": row.get("title") or f"Projeto {project_id}",
                        "old": previous,
                        "new": state,
                        "note": row.get("note") or "",
                        "url": row.get("url") or "",
                    }
                )

            bid_state = _text(row.get("last_bid_state"), 40)
            bid_changed = False
            if self._bidder_id > 0:
                try:
                    my_bid = self._client.my_bid(project_id, self._bidder_id)
                except Exception as exc:  # noqa: BLE001 - keep the last bid state
                    self._logger.warning(
                        "freelancer my-bid failed project=%s error=%s",
                        project_id,
                        type(exc).__name__,
                    )
                    my_bid = None
                if my_bid:
                    fresh_bid_state = _bid_state_from_bid(my_bid)
                    previous_bid = _text(row.get("last_bid_state"), 40)
                    bid_changed = bool(
                        previous_bid
                        and fresh_bid_state
                        and fresh_bid_state != previous_bid
                    )
                    if bid_changed:
                        updates.append(
                            {
                                "scope": "bid",
                                "title": row.get("title") or f"Projeto {project_id}",
                                "old": _bid_label(previous_bid),
                                "new": _bid_label(fresh_bid_state),
                                "note": row.get("note") or "",
                                "url": row.get("url") or "",
                            }
                        )
                    bid_state = fresh_bid_state

            self._store.update_bid_state(
                project_id,
                state=state,
                status=status,
                bids=bids,
                alerted=project_changed or bid_changed,
                bid_state=bid_state,
            )
        if not updates:
            return False
        message = render_bid_updates(updates)
        if not message:
            return False
        self._telegram.send_text(self._chat_id, message)
        return True


def _bid_state(raw: Mapping[str, Any]) -> str:
    status = str(raw.get("status") or "").lower()
    frontend = str(raw.get("frontend_project_status") or "").lower()
    if raw.get("deleted"):
        return "deleted"
    if status in {"frozen", "paused"}:
        return status
    for terminal in ("awarded", "closed", "completed", "cancelled", "deleted"):
        if status == terminal or frontend == terminal:
            return terminal
    if status == "active" or frontend == "open":
        return "active"
    return status or frontend or "unknown"


_BID_LABELS = {
    "active": "ativo",
    "awarded": "contratado",
    "shortlisted": "shortlisted",
    "lost": "não escolhido",
    "complete": "concluído",
    "completed": "concluído",
    "retracted": "retratado",
    "unknown": "?",
}


def _bid_label(state: str) -> str:
    return _BID_LABELS.get(str(state or "").lower(), _text(state, 30) or "?")


def _bid_state_from_bid(bid: Mapping[str, Any]) -> str:
    """Map the operator's public bid object to a short lifecycle state."""

    if not isinstance(bid, Mapping):
        return ""
    if bid.get("retracted"):
        return "retracted"
    award = str(bid.get("award_status") or "").lower()
    frontend = str(bid.get("frontend_bid_status") or "").lower()
    complete = str(bid.get("complete_status") or "").lower()
    paid = str(bid.get("paid_status") or "").lower()
    if bid.get("time_awarded") or award in {"awarded", "won"}:
        return "awarded"
    if complete or paid in {"paid", "complete", "completed"}:
        return "complete"
    if award in {"lost", "not_awarded", "rejected"} or frontend in {
        "lost",
        "not_awarded",
        "rejected",
    }:
        return "lost"
    if bid.get("shortlisted"):
        return "shortlisted"
    if frontend == "active" or not award:
        return "active"
    return award or frontend or "unknown"
