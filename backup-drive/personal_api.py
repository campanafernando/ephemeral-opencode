"""Read-only personal-ops CV router mounted in the backup-drive FastAPI app.

Everything is additive and flag-gated:

* ``PERSONAL_OPS_ENABLED`` and ``PERSONAL_OPS_CV_ENABLED`` must both be truthy
  or every route returns ``503 personal_ops_disabled``.
* ``PERSONAL_OPS_TOKEN`` is the only accepted Bearer token.  When it is not
  configured the routes return ``503 not_configured`` (fail closed).
* ``GET /api/personal/health`` and ``GET /api/personal/cv`` return metadata
  only; ``GET /api/personal/cv/{name}`` streams verified PDF bytes.
* ``PERSONAL_OPS_LINKEDIN_ENABLED`` additionally gates the LinkedIn routes:
  ``POST /api/personal/linkedin/search``, ``.../apply/prepare`` and
  ``.../apply/submit``.  They share ``PERSONAL_OPS_TOKEN`` auth.
* The LinkedIn orchestration object is built lazily through
  :func:`build_linkedin_ops`; no browser driver is imported at module import
  time and tests inject an in-memory fake.

The CV source is a fixed rclone location derived exclusively from the
environment: ``CV_DRIVE_REMOTE`` (default ``RCLONE_REMOTE``) and
``CV_DRIVE_FOLDER`` (default ``<GDRIVE_FOLDER>/CV``).  Request names never
become part of a remote path; a name must already be listed in the manifest,
which is schema-validated by :mod:`personal_cv`.

No token, remote path, filename, document bytes or rclone stderr is ever put
in a response or a log line.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import shutil
import subprocess
import threading
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from personal_cv import (
    CvError,
    CvManifest,
    CvProvider,
    HashMismatchError,
    InvalidManifestError,
    TooLargeError,
    UnavailableError,
    UnknownCvError,
)
from personal_linkedin import (
    LinkedInOps,
    LinkedInOpsUnavailable,
    LinkedInRunnerError,
)
from personal_web_search import search_recent_publications

log = logging.getLogger("backup_drive.personal_api")

router = APIRouter(prefix="/api/personal", tags=["personal"])

MANIFEST_FILENAME = "manifest.json"
DEFAULT_CV_SUBFOLDER = "CV"
DEFAULT_MAX_BYTES = 10 * 1024 * 1024  # PERSONAL_CV_MAX_BYTES default
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_MANIFEST_BYTES = 1024 * 1024

# rclone remote names are simple identifiers; CV folder components allow
# spaces (``backups/workspace/CV``) but never traversal or separators.
_SAFE_REMOTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_CV_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SIZE_RE = re.compile(r"^\s*(\d+)\s*(B|KB|KIB|MB|MIB|GB|GIB)?\s*$", re.IGNORECASE)
_SIZE_MULTIPLIERS = {
    "B": 1,
    "KB": 1000,
    "KIB": 1024,
    "MB": 1000**2,
    "MIB": 1024**2,
    "GB": 1000**3,
    "GIB": 1024**3,
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _env(env: Optional[Mapping[str, str]] = None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _posts_browser_fallback_enabled(
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    source = os.environ if env is None else env
    return _truthy(source.get("PERSONAL_POSTS_BROWSER_FALLBACK_ENABLED", "1"))


def _truthy(value: object) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y", "t"}


def _enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    source = _env(env)
    return _truthy(source.get("PERSONAL_OPS_ENABLED")) and _truthy(
        source.get("PERSONAL_OPS_CV_ENABLED")
    )


def _linkedin_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    source = _env(env)
    return _truthy(source.get("PERSONAL_OPS_ENABLED")) and _truthy(
        source.get("PERSONAL_OPS_LINKEDIN_ENABLED")
    )


def _token(env: Optional[Mapping[str, str]] = None) -> str:
    return (_env(env).get("PERSONAL_OPS_TOKEN") or "").strip()


def _token_matches(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _parse_bytes(value: object, default: int) -> int:
    if value is None or str(value).strip() == "":
        return default
    match = _SIZE_RE.match(str(value))
    if match is None:
        return default
    amount = int(match.group(1))
    suffix = (match.group(2) or "B").upper()
    return max(1, amount * _SIZE_MULTIPLIERS[suffix])


def _parse_timeout(value: object, default: float = DEFAULT_TIMEOUT_SECONDS) -> float:
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(0.1, parsed)


def _has_remote(env: Optional[Mapping[str, str]] = None) -> bool:
    source = _env(env)
    remote = (source.get("CV_DRIVE_REMOTE") or source.get("RCLONE_REMOTE") or "").strip()
    remote = remote.rstrip(":")
    return bool(remote) and _SAFE_REMOTE.fullmatch(remote) is not None


def _safe_folder(folder: str) -> str:
    """Validate an environment folder; never accepts ``.``/``..`` components."""

    parts: list[str] = []
    for raw_part in folder.replace("\\", "/").split("/"):
        part = raw_part.strip()
        if not part:
            continue
        if part in {".", ".."} or "\x00" in part:
            raise UnavailableError("unavailable: CV folder is not configured safely")
        parts.append(part)
    if not parts:
        raise UnavailableError("unavailable: CV folder is not configured")
    return "/".join(parts)


def _cv_source_settings(
    env: Optional[Mapping[str, str]] = None,
) -> tuple[str, str, float, int]:
    source = _env(env)
    remote = (source.get("CV_DRIVE_REMOTE") or source.get("RCLONE_REMOTE") or "").strip()
    remote = remote.rstrip(":")
    if not remote or _SAFE_REMOTE.fullmatch(remote) is None:
        raise UnavailableError("unavailable: CV remote is not configured")

    folder = (source.get("CV_DRIVE_FOLDER") or "").strip()
    if not folder:
        base = (source.get("GDRIVE_FOLDER") or "").strip().strip("/")
        folder = f"{base}/{DEFAULT_CV_SUBFOLDER}" if base else DEFAULT_CV_SUBFOLDER

    timeout = _parse_timeout(source.get("PERSONAL_CV_TIMEOUT_SECONDS"))
    max_bytes = _parse_bytes(source.get("PERSONAL_CV_MAX_BYTES"), DEFAULT_MAX_BYTES)
    return remote, _safe_folder(folder), timeout, max_bytes


# --------------------------------------------------------------------------- #
# rclone source (injectable runner; tests never execute rclone)
# --------------------------------------------------------------------------- #
Runner = Callable[[list[str], float], bytes]


class RcloneCvSource:
    """Fetch a fixed manifest + PDFs from one environment-configured folder.

    ``runner`` receives the exact argv and a timeout.  The real runner uses
    ``subprocess.run`` with a fixed command shape; tests inject a fake.
    """

    def __init__(
        self,
        remote: str,
        folder: str,
        *,
        binary: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        runner: Optional[Runner] = None,
    ) -> None:
        remote = remote.strip().rstrip(":")
        if not remote or _SAFE_REMOTE.fullmatch(remote) is None:
            raise UnavailableError("unavailable: CV remote is not configured")
        self.remote = remote
        self.folder = _safe_folder(folder)
        self.binary = binary or shutil.which("rclone") or "rclone"
        self.timeout = max(0.1, float(timeout))
        self.max_bytes = max(1, int(max_bytes))
        self._runner = runner or self._run_subprocess

    def _run_subprocess(self, argv: list[str], timeout: float) -> bytes:
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise UnavailableError("unavailable: rclone binary not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise UnavailableError("unavailable: rclone timed out") from exc
        except Exception as exc:  # noqa: BLE001 - subprocess boundary
            raise UnavailableError("unavailable: rclone could not run") from exc
        if proc.returncode != 0:
            # Never surface stderr: it can contain remote paths/filenames.
            raise UnavailableError("unavailable: rclone failed")
        return proc.stdout or b""

    def _remote_path(self, child: Optional[str] = None) -> str:
        parts = [self.folder]
        if child is not None:
            if child in {"", ".", ".."} or "/" in child or "\\" in child or "\x00" in child:
                raise UnavailableError("unavailable: CV name is not safe")
            parts.append(child)
        return f"{self.remote}:" + "/".join(parts)

    def _read(self, path: str, *, limit: int) -> bytes:
        try:
            raw = self._runner([self.binary, "cat", path], self.timeout)
        except CvError:
            raise
        except Exception as exc:  # noqa: BLE001 - injected runner boundary
            raise UnavailableError("unavailable: could not read from CV source") from exc

        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise UnavailableError("unavailable: CV source did not return bytes")
        data = bytes(raw)
        if len(data) > limit:
            raise TooLargeError("too_large: CV source exceeded the configured limit")
        return data

    def fetch_json(self) -> bytes:
        limit = min(self.max_bytes, MAX_MANIFEST_BYTES)
        return self._read(self._remote_path(MANIFEST_FILENAME), limit=limit)

    def fetch_bytes(self, name: str) -> bytes:
        # Defense in depth: re-validate against the manifest so only a listed
        # document (and its validated filename) can be fetched.  Older
        # manifests may have ``filename`` with a duplicated extension while the
        # Drive file keeps a single one; try the safe candidates in order.
        manifest = CvManifest.from_dict(self.fetch_json())
        document = manifest.get(name)
        candidates = (
            document.resolved_filename,
            document.name,
            f"{document.name}.pdf",
        )
        last_error: Optional[CvError] = None
        seen: set[str] = set()
        for candidate in candidates:
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            try:
                return self._read(
                    self._remote_path(candidate), limit=self.max_bytes
                )
            except CvError as exc:
                last_error = exc
                continue
        if last_error is not None:
            raise last_error
        raise UnavailableError("unavailable: no CV filename candidate")


def build_provider(env: Optional[Mapping[str, str]] = None) -> CvProvider:
    """Build a provider from fixed env settings; no request data is involved."""

    remote, folder, timeout, max_bytes = _cv_source_settings(env)
    source = RcloneCvSource(remote, folder, timeout=timeout, max_bytes=max_bytes)
    return CvProvider(source.fetch_json, source.fetch_bytes)


# --------------------------------------------------------------------------- #
# HTTP helpers
# --------------------------------------------------------------------------- #
def _error(
    status_code: int,
    code: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
) -> JSONResponse:
    merged = {"Cache-Control": "no-store"}
    if headers:
        merged.update(headers)
    return JSONResponse(status_code=status_code, content={"error": code}, headers=merged)


def _guard(request: Request) -> Optional[Response]:
    return _flag_guard(request, _enabled())


def _linkedin_guard(request: Request) -> Optional[Response]:
    return _flag_guard(request, _linkedin_enabled())


def _flag_guard(request: Request, enabled: bool) -> Optional[Response]:
    if not enabled:
        return _error(503, "personal_ops_disabled")

    expected = _token()
    if not expected:
        return _error(503, "not_configured")

    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        return _error(
            401,
            "unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    provided = header.split(None, 1)[1].strip()
    if not _token_matches(provided, expected):
        return _error(
            401,
            "unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return None


def _cv_failure(exc: CvError) -> JSONResponse:
    if isinstance(exc, UnknownCvError):
        return _error(404, "not_found")
    if isinstance(exc, (HashMismatchError, TooLargeError)):
        return _error(502, "cv_integrity_error")
    if isinstance(exc, (InvalidManifestError, UnavailableError)):
        return _error(503, "cv_unavailable")
    return _error(502, "cv_error")


# --------------------------------------------------------------------------- #
# LinkedIn orchestration + response shaping
# --------------------------------------------------------------------------- #
MAX_BODY_BYTES = 1_000_000

_linkedin_ops: Optional[LinkedInOps] = None
_linkedin_ops_lock = threading.Lock()

#: Result fields that are safe to return.  Tokens and arbitrary provider text
#: are never copied through.
_APPLY_FIELDS = (
    "status",
    "state",
    "reason",
    "job_url",
    "modal_step",
    "modal_pages",
    "selected_resume",
    "filled_fields",
    "unknown_fields",
    "steps",
    "confirmation_required",
    "submitted",
)


def build_linkedin_ops(
    env: Optional[Mapping[str, str]] = None,
) -> LinkedInOps:
    """Build the orchestration object; the browser adapter is imported lazily."""

    from personal_linkedin import build_ops_from_env

    return build_ops_from_env(env)


def get_linkedin_ops() -> LinkedInOps:
    """Return the process-wide orchestration singleton.

    The singleton is required because ``prepare`` and ``submit`` must share the
    same in-memory Easy Apply attempt and its one-time token.
    """

    global _linkedin_ops
    if _linkedin_ops is None:
        with _linkedin_ops_lock:
            if _linkedin_ops is None:
                _linkedin_ops = build_linkedin_ops()
    return _linkedin_ops


def reset_linkedin_ops() -> None:
    """Drop the singleton (tests and config reloads only)."""

    global _linkedin_ops
    with _linkedin_ops_lock:
        _linkedin_ops = None


async def _read_json(
    request: Request,
    *,
    allow_empty: bool = False,
) -> Optional[Mapping[str, Any]]:
    try:
        raw = await request.body()
    except Exception:  # noqa: BLE001 - request boundary
        return None
    if len(raw) > MAX_BODY_BYTES:
        return None
    if not raw.strip():
        return {} if allow_empty else None
    try:
        parsed = json.loads(raw)
    except Exception:  # noqa: BLE001 - malformed JSON is a client error
        return None
    if not isinstance(parsed, Mapping):
        return None
    return parsed


def _basename(value: object) -> str:
    text = str(value or "").replace("\\", "/").strip()
    return text.rsplit("/", 1)[-1] if text else ""


def _apply_payload(
    result: object,
    *,
    include_confirmation_token: bool,
) -> Optional[dict[str, Any]]:
    if not isinstance(result, Mapping):
        return None

    payload: dict[str, Any] = {}
    for key in _APPLY_FIELDS:
        if key not in result:
            continue
        value = result[key]
        if key == "selected_resume" and value:
            value = _basename(value)
        elif key in {"filled_fields", "unknown_fields"}:
            value = [str(item) for item in (value or [])][:50]
        payload[key] = value

    if include_confirmation_token:
        token = result.get("confirmation_token")
        if isinstance(token, str) and token:
            payload["confirmation_token"] = token
    return payload


def _apply_response(
    result: object,
    *,
    include_confirmation_token: bool,
) -> Response:
    payload = _apply_payload(
        result,
        include_confirmation_token=include_confirmation_token,
    )
    if not payload or "status" not in payload:
        return _error(502, "linkedin_error")

    status = str(payload.get("status") or "")
    if status in {"preview_ready", "submitted"}:
        return JSONResponse(
            status_code=200,
            content=payload,
            headers={"Cache-Control": "no-store"},
        )
    if status == "needs_human":
        payload["error"] = "needs_human"
        return JSONResponse(
            status_code=409,
            content=payload,
            headers={"Cache-Control": "no-store"},
        )
    # ``uncertain`` and unknown states must never look like success.
    payload["error"] = "linkedin_error"
    return JSONResponse(
        status_code=502,
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


def _linkedin_failure(prefix: str = "linkedin") -> JSONResponse:
    # Only a fixed code; runner/browser exception text may contain URLs or
    # tokens and is never surfaced.
    return _error(503, f"{prefix}_unavailable")


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.get("/health", tags=["personal"])
def personal_health(request: Request) -> Response:
    guard = _guard(request)
    if guard is not None:
        return guard
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "service": "personal-ops",
            "cv": {"enabled": True, "configured": _has_remote()},
        },
        headers={"Cache-Control": "no-store"},
    )


def _choose_current_page(
    pages: list[Mapping[str, Any]],
) -> dict[str, str]:
    """Pick a LinkedIn job tab first, otherwise the last ATS/form tab."""

    linkedin_jobs: list[dict[str, str]] = []
    other_pages: list[dict[str, str]] = []
    for page in pages:
        raw_url = str(page.get("url") or "")
        if not raw_url.lower().startswith(("http://", "https://")):
            continue
        try:
            parts = urlsplit(raw_url)
        except ValueError:
            continue
        host = (parts.hostname or "").lower()
        path = (parts.path or "").lower()
        if not host or "telegram" in host:
            continue
        if host.endswith("linkedin.com") and not path.startswith("/jobs/view/"):
            continue
        title = str(page.get("title") or "")[:200]
        clean = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))[:2000]
        item = {"url": clean, "title": title}
        if host.endswith("linkedin.com"):
            linkedin_jobs.append(item)
        else:
            other_pages.append(item)
    chosen = (
        linkedin_jobs[-1]
        if linkedin_jobs
        else (other_pages[-1] if other_pages else None)
    )
    if chosen is None:
        return {"ok": True, "url": "", "title": ""}
    return {"ok": True, "url": chosen["url"], "title": chosen["title"]}


def _current_ats_page_http() -> dict[str, str]:
    """Read ``/json/list`` directly; works even when Playwright is stuck."""

    try:
        from browser_runner import BrowserRunnerConfig
        import httpx

        cfg = BrowserRunnerConfig.from_env()
        headers = {"X-CDP-Token": cfg.cdp_token} if cfg.cdp_token else {}
        with httpx.Client(
            timeout=10.0, follow_redirects=False, trust_env=False
        ) as client:
            response = client.get(f"{cfg.cdp_url}/json/list", headers=headers)
        if response.status_code != 200:
            return {"ok": False, "url": "", "title": ""}
        data = response.json()
    except Exception:  # noqa: BLE001 - browser unavailable is not fatal
        return {"ok": False, "url": "", "title": ""}
    if not isinstance(data, list):
        return {"ok": False, "url": "", "title": ""}
    pages = [
        item
        for item in data
        if isinstance(item, Mapping) and item.get("type") == "page"
    ]
    return _choose_current_page(pages)


def _current_ats_page(session: Any) -> dict[str, str]:
    """Return the last job/ATS tab, excluding Telegram and LinkedIn feeds."""

    try:
        pages = list(session.list_pages())
    except Exception:  # noqa: BLE001 - browser unavailable is not fatal
        return {"ok": False, "url": "", "title": ""}
    mapped = []
    for page in pages:
        try:
            mapped.append(
                {
                    "url": str(getattr(page, "url", "") or ""),
                    "title": str(page.title() or ""),
                }
            )
        except Exception:  # noqa: BLE001
            continue
    return _choose_current_page(mapped)


@router.get("/ats/current", tags=["personal"])
def ats_current_page(request: Request) -> Response:
    """Tell the bot which job/form tab is open in the shared browser."""

    guard = _guard(request)
    if guard is not None:
        return guard
    data = _current_ats_page_http()
    if not data.get("ok"):
        try:
            from browser_runner import CdpBrowserSession

            session = CdpBrowserSession()
        except Exception:  # noqa: BLE001 - feature is best-effort
            return JSONResponse(
                status_code=200,
                content={"ok": False, "url": "", "title": ""},
                headers={"Cache-Control": "no-store"},
            )
        try:
            data = _current_ats_page(session)
        finally:
            try:
                session.disconnect()
            except Exception:  # noqa: BLE001
                pass
    return JSONResponse(
        status_code=200,
        content=data,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/cv", tags=["personal"])
def list_cvs(request: Request) -> Response:
    guard = _guard(request)
    if guard is not None:
        return guard

    try:
        manifest = build_provider().manifest()
    except CvError as exc:
        return _cv_failure(exc)
    except Exception:  # noqa: BLE001 - never leak a traceback or config
        log.warning("personal cv manifest request failed")
        return _error(503, "cv_unavailable")

    return JSONResponse(
        status_code=200,
        content=manifest.to_dict(),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/cv/{name}", tags=["personal"])
def get_cv(name: str, request: Request) -> Response:
    guard = _guard(request)
    if guard is not None:
        return guard

    # Reject traversal/odd names before touching rclone.  Manifest names are
    # stricter still, but this keeps the error deterministic and cheap.
    if _SAFE_CV_NAME.fullmatch(name) is None or ".." in name:
        return _error(400, "invalid_name")

    try:
        provider = build_provider()
        document = provider.manifest().get(name)
        data = provider.fetch(name)
    except CvError as exc:
        return _cv_failure(exc)
    except Exception:  # noqa: BLE001 - never leak a traceback or config
        log.warning("personal cv download failed")
        return _error(503, "cv_unavailable")

    headers = {
        "Cache-Control": "no-store",
        "Content-Disposition": f'inline; filename="{document.resolved_filename}"',
        "X-Content-Type-Options": "nosniff",
    }
    return Response(content=data, media_type="application/pdf", headers=headers)


# --------------------------------------------------------------------------- #
# LinkedIn routes
# --------------------------------------------------------------------------- #
@router.post("/linkedin/search", tags=["personal"])
async def linkedin_search(request: Request) -> Response:
    guard = _linkedin_guard(request)
    if guard is not None:
        return guard

    body = await _read_json(request, allow_empty=True)
    if body is None:
        return _error(400, "invalid_body")

    # Accept either a nested query object or top-level search fields.
    nested = body.get("query")
    query: object = nested if isinstance(nested, Mapping) else dict(body)

    try:
        results = await run_in_threadpool(get_linkedin_ops().search, query)
    except LinkedInOpsUnavailable:
        return _linkedin_failure()
    except LinkedInRunnerError:
        log.warning("personal linkedin search failed")
        return _linkedin_failure()
    except (TypeError, ValueError):
        return _error(400, "invalid_query")
    except Exception:  # noqa: BLE001 - never leak a traceback or config
        log.warning("personal linkedin search failed")
        return _linkedin_failure()

    return JSONResponse(
        status_code=200,
        content={"results": list(results), "count": len(results)},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/posts/search", tags=["personal"])
async def posts_search(request: Request) -> Response:
    """Recent LinkedIn posts/publications as evidence, never jobs."""

    guard = _linkedin_guard(request)
    if guard is not None:
        return guard

    body = await _read_json(request, allow_empty=True)
    if body is None:
        return _error(400, "invalid_body")

    query = body.get("keywords", body.get("query", ""))
    if not isinstance(query, str) or not query.strip():
        return _error(400, "invalid_query")
    try:
        limit = int(body.get("limit") or 5)
    except (TypeError, ValueError):
        limit = 5
    limit = max(1, min(10, limit))
    try:
        result = await run_in_threadpool(
            search_recent_publications,
            query.strip(),
            limit=limit,
        )
    except Exception:  # noqa: BLE001 - evidence search must fail soft
        log.warning("personal posts search failed")
        result = {
            "results": [],
            "reason": "search_unavailable",
            "window_days": None,
        }

    if not result.get("results") and _posts_browser_fallback_enabled():
        try:
            from personal_posts_browser import search_linkedin_posts

            fallback = await run_in_threadpool(
                search_linkedin_posts,
                query.strip(),
                limit=limit,
            )
            if fallback.get("results"):
                result = fallback
        except Exception:  # noqa: BLE001 - fallback is best effort
            log.warning("personal posts browser fallback failed")

    results = list(result.get("results") or [])[:limit]
    return JSONResponse(
        status_code=200,
        content={
            "results": results,
            "count": len(results),
            "reason": result.get("reason"),
            "window_days": result.get("window_days"),
            "source": result.get("source") or "web",
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/linkedin/apply/prepare", tags=["personal"])
async def linkedin_apply_prepare(request: Request) -> Response:
    guard = _linkedin_guard(request)
    if guard is not None:
        return guard

    body = await _read_json(request)
    if body is None:
        return _error(400, "invalid_body")

    job_url = body.get("job_url", body.get("url"))
    if not isinstance(job_url, str) or not job_url.strip():
        return _error(400, "invalid_job_url")

    profile = body.get("profile", {})
    if profile is None:
        profile = {}
    if not isinstance(profile, Mapping):
        return _error(400, "invalid_profile")
    answers = body.get("answers", {})
    if answers is None:
        answers = {}
    if not isinstance(answers, Mapping):
        return _error(400, "invalid_answers")

    try:
        result = await run_in_threadpool(
            get_linkedin_ops().prepare_apply,
            job_url.strip(),
            profile,
            answers,
        )
    except LinkedInOpsUnavailable:
        return _linkedin_failure()
    except (TypeError, ValueError):
        return _error(400, "invalid_request")
    except Exception:  # noqa: BLE001 - never leak a traceback or config
        log.warning("personal linkedin prepare failed")
        return _linkedin_failure()

    return _apply_response(result, include_confirmation_token=True)


@router.post("/linkedin/apply/submit", tags=["personal"])
async def linkedin_apply_submit(request: Request) -> Response:
    guard = _linkedin_guard(request)
    if guard is not None:
        return guard

    body = await _read_json(request)
    if body is None:
        return _error(400, "invalid_body")

    token = body.get("confirmation_token", body.get("token", ""))
    if token is None:
        token = ""
    if not isinstance(token, str):
        return _error(400, "invalid_confirmation")

    try:
        result = await run_in_threadpool(get_linkedin_ops().submit, token)
    except LinkedInOpsUnavailable:
        return _linkedin_failure()
    except (TypeError, ValueError):
        return _error(400, "invalid_confirmation")
    except Exception:  # noqa: BLE001 - never leak a traceback or config
        log.warning("personal linkedin submit failed")
        return _linkedin_failure()

    return _apply_response(result, include_confirmation_token=False)
