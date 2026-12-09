"""Read-only operational checks used by /status and /backup.

Only health/status endpoints are called.  No shell, no write, no restart.
Response bodies are parsed for a few known fields and never echoed wholesale.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional

DEFAULT_STATUS_TIMEOUT = 4.0
DEFAULT_BACKUP_TIMEOUT = 5.0
MAX_BODY_BYTES = 64 * 1024
_URL_RE = re.compile(r"^https?://[^\s/]+", re.IGNORECASE)


def _valid_url(value: str) -> bool:
    if not value or not _URL_RE.match(value):
        return False
    return "@" not in value.split("://", 1)[1].split("/", 1)[0]


def _safe_label(value: str, limit: int = 40) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", str(value or "")).strip()
    return cleaned[:limit] or "alvo"


@dataclass(frozen=True)
class StatusTarget:
    name: str
    url: str


@dataclass
class StatusReport:
    lines: list[str] = field(default_factory=list)
    ok_count: int = 0
    total: int = 0
    config_errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.total > 0 and self.ok_count == self.total and not self.config_errors

    def text(self) -> str:
        header = f"Status da infra ({self.ok_count}/{self.total} ok):"
        body = "\n".join(f"- {line}" for line in self.lines) if self.lines else "- nenhum alvo configurado"
        if self.config_errors:
            body += "\n- configuração inválida: " + ", ".join(self.config_errors)
        return f"{header}\n{body}"


@dataclass
class BackupReport:
    summary: list[str] = field(default_factory=list)
    ok: bool = False
    error: str = ""

    def text(self) -> str:
        if self.error:
            return f"Backup: {self.error}"
        return "Backup (opencode-backup):\n" + "\n".join(f"- {line}" for line in self.summary)


def parse_status_targets(raw: str) -> tuple[list[StatusTarget], list[str]]:
    """Parse ``name=url`` comma/semicolon/newline separated entries."""
    targets: list[StatusTarget] = []
    errors: list[str] = []
    seen: set[str] = set()
    for index, chunk in enumerate(re.split(r"[,;\n]+", raw or "")):
        item = chunk.strip()
        if not item:
            continue
        if "=" in item:
            name, url = item.split("=", 1)
            name, url = name.strip(), url.strip()
        else:
            url = item
            name = f"alvo-{index + 1}"
        if not _valid_url(url):
            errors.append(f"entrada {index + 1}")
            continue
        label = _safe_label(name)
        key = label.lower()
        if key in seen:
            label = f"{label}-{index + 1}"
            key = label.lower()
        seen.add(key)
        targets.append(StatusTarget(label, url))
    return targets[:8], errors


def _json_body(response: Any) -> Optional[Mapping[str, Any]]:
    try:
        content = response.content
        if len(content) > MAX_BODY_BYTES:
            return None
        data = json.loads(content)
    except Exception:  # noqa: BLE001 - health bodies are optional
        return None
    return data if isinstance(data, Mapping) else None


def _state_from_body(body: Optional[Mapping[str, Any]]) -> str:
    if body is None:
        return "ok"
    if body.get("ok") is False:
        return "degradado (ok=false)"
    if body.get("ready") is False:
        return "não pronto"
    return "ok"


def _int(value: Any) -> str:
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return "?"


def human_size(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "?"
    if number < 0:
        return "?"
    units = ("B", "KB", "MB", "GB", "TB")
    index = 0
    while number >= 1024 and index < len(units) - 1:
        number /= 1024
        index += 1
    if index == 0:
        return f"{int(number)} B"
    return f"{number:.1f} {units[index]}"


def format_timestamp(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "?"
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return "?"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%d/%m %H:%M UTC")


class OpsClient:
    def __init__(
        self,
        *,
        status_urls: str,
        backup_url: str,
        status_timeout: float = DEFAULT_STATUS_TIMEOUT,
        backup_timeout: float = DEFAULT_BACKUP_TIMEOUT,
        client: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.targets, self.config_errors = parse_status_targets(status_urls)
        self._backup_url = (backup_url or "").rstrip("/")
        self._status_timeout = max(1.0, float(status_timeout))
        self._backup_timeout = max(1.0, float(backup_timeout))
        self._client = client
        self._owns_client = client is None
        self._clock = clock

    def __repr__(self) -> str:  # noqa: D105 - URLs are internal, not secrets
        return f"OpsClient(targets={len(self.targets)!r}, backup_configured={bool(self._backup_url)!r})"

    __str__ = __repr__

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=httpx.Timeout(self._status_timeout, connect=min(3.0, self._status_timeout)),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def check_status(self) -> StatusReport:
        report = StatusReport(total=len(self.targets), config_errors=list(self.config_errors))
        client = self._get_client()
        for target in self.targets:
            started = self._clock()
            try:
                response = client.get(target.url, headers={"Accept": "application/json"}, timeout=self._status_timeout)
                elapsed_ms = int((self._clock() - started) * 1000)
                status = int(getattr(response, "status_code", 0) or 0)
                if 200 <= status < 300:
                    state = _state_from_body(_json_body(response))
                    if state == "ok":
                        report.ok_count += 1
                    report.lines.append(f"{target.name}: {state} ({elapsed_ms} ms)")
                else:
                    report.lines.append(f"{target.name}: HTTP {status} ({elapsed_ms} ms)")
            except Exception as exc:  # noqa: BLE001 - never leak the URL
                elapsed_ms = int((self._clock() - started) * 1000)
                kind = "timeout" if _is_timeout(exc) else "erro de rede"
                report.lines.append(f"{target.name}: {kind} ({elapsed_ms} ms)")
        return report

    def check_backup(self) -> BackupReport:
        if not _valid_url(self._backup_url):
            return BackupReport(error="BACKUP_URL inválida ou ausente.")
        url = f"{self._backup_url}/health"
        try:
            response = self._get_client().get(
                url,
                headers={"Accept": "application/json"},
                timeout=self._backup_timeout,
            )
        except Exception as exc:  # noqa: BLE001
            return BackupReport(error="timeout" if _is_timeout(exc) else "erro de rede")
        status = int(getattr(response, "status_code", 0) or 0)
        if not (200 <= status < 300):
            return BackupReport(error=f"HTTP {status}")
        body = _json_body(response)
        if body is None:
            return BackupReport(error="resposta inválida")
        if body.get("ok") is False:
            return BackupReport(error="API reportou ok=false")

        summary: list[str] = []
        snapshots = body.get("snapshots", "?")
        latest = body.get("latest")
        if isinstance(latest, Mapping):
            summary.append(
                "Snapshots: "
                f"{_int(snapshots)} | último #{_int(latest.get('id'))} em "
                f"{format_timestamp(latest.get('created_at'))} "
                f"({human_size(latest.get('size'))})"
            )
        else:
            summary.append(f"Snapshots: {_int(snapshots)} | nenhum snapshot registrado")

        workspace = body.get("workspace")
        if isinstance(workspace, Mapping):
            ws_latest = workspace.get("latest")
            if isinstance(ws_latest, Mapping):
                summary.append(
                    "Workspace: "
                    f"{_int(workspace.get('snapshots'))} | último #{_int(ws_latest.get('id'))} em "
                    f"{format_timestamp(ws_latest.get('created_at'))} "
                    f"({human_size(ws_latest.get('size'))})"
                )
            else:
                summary.append(
                    f"Workspace: {_int(workspace.get('snapshots'))} | nenhum snapshot registrado"
                )
        else:
            summary.append("Workspace: dados indisponíveis")
        return BackupReport(summary=summary, ok=True)


def _is_timeout(exc: BaseException) -> bool:
    try:
        import httpx

        return isinstance(exc, httpx.TimeoutException)
    except Exception:  # noqa: BLE001
        return "timeout" in type(exc).__name__.lower()


__all__ = [
    "BackupReport",
    "OpsClient",
    "StatusReport",
    "StatusTarget",
    "format_timestamp",
    "human_size",
    "parse_status_targets",
]
