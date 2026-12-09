"""Provider registry / factory.

Selection by env (all optional):

  QUEUE_PROVIDER=celery        (default) | fake | <registered name>
  DESTINATION_PROVIDER=gdrive  (default) | <registered name>
  SOURCE_PROVIDER=opencode_backup (default) | <registered name>
  SCHEDULE_PROVIDER=static     (default) | <registered name>

Register extra adapters at runtime - **no rewriting tasks**:

    import registry
    registry.register_destination("s3", lambda env: MyS3Destination(...))
    registry.register_queue("rq", lambda env: MyRQQueue(...))

Env-specific config:

  queue(celery):   REDIS_URL / BROKER_URL  (default redis://localhost:6379/0)
  source:          BACKUP_URL, BACKUP_TOKEN
  destination:     RCLONE_REMOTE=gdrive, GDRIVE_FOLDER="backups/workspace"
                   (+ rclone env RCLONE_CONFIG_DRIVE_*, read by rclone itself)
  schedule:        see clocks.py

Secrets are read from env and never logged.
"""

from __future__ import annotations

import os
from typing import Callable, Mapping, MutableMapping, Optional

from core.exceptions import ConfigError
from core.interfaces import DestinationProvider, QueueProvider, ScheduleProvider, SourceProvider

Env = Mapping[str, str]
Factory = Callable[[Env], object]

_QUEUE_FACTORIES: MutableMapping[str, Factory] = {}
_DESTINATION_FACTORIES: MutableMapping[str, Factory] = {}
_SOURCE_FACTORIES: MutableMapping[str, Factory] = {}
_SCHEDULE_FACTORIES: MutableMapping[str, Factory] = {}

DEFAULT_REDIS_URL = "redis://localhost:6379/0"


# --------------------------------------------------------------------------- #
# registration
# --------------------------------------------------------------------------- #
def register_queue(name: str, factory: Factory) -> None:
    _QUEUE_FACTORIES[name] = factory


def register_destination(name: str, factory: Factory) -> None:
    _DESTINATION_FACTORIES[name] = factory


def register_source(name: str, factory: Factory) -> None:
    _SOURCE_FACTORIES[name] = factory


def register_schedule(name: str, factory: Factory) -> None:
    _SCHEDULE_FACTORIES[name] = factory


# --------------------------------------------------------------------------- #
# lookup
# --------------------------------------------------------------------------- #
def _pick(table: Mapping[str, Factory], name: str, kind: str) -> Factory:
    key = (name or "").strip().lower()
    if key not in table:
        raise ConfigError(f"unknown {kind} provider {name!r}; registered: {sorted(table)}")
    return table[key]


def get_queue_provider(env: Optional[Env] = None, **kw) -> QueueProvider:
    env = env if env is not None else os.environ
    name = env.get("QUEUE_PROVIDER", "celery")
    return _pick(_QUEUE_FACTORIES, name, "queue")(env, **kw)  # type: ignore[arg-type]


def get_destination_provider(env: Optional[Env] = None, **kw) -> DestinationProvider:
    env = env if env is not None else os.environ
    name = env.get("DESTINATION_PROVIDER", "gdrive")
    return _pick(_DESTINATION_FACTORIES, name, "destination")(env, **kw)  # type: ignore[arg-type]


def get_source_provider(env: Optional[Env] = None, **kw) -> SourceProvider:
    env = env if env is not None else os.environ
    name = env.get("SOURCE_PROVIDER", "opencode_backup")
    return _pick(_SOURCE_FACTORIES, name, "source")(env, **kw)  # type: ignore[arg-type]


def get_schedule_provider(env: Optional[Env] = None, **kw) -> ScheduleProvider:
    env = env if env is not None else os.environ
    name = env.get("SCHEDULE_PROVIDER", "static")
    return _pick(_SCHEDULE_FACTORIES, name, "schedule")(env, **kw)  # type: ignore[arg-type]


def registered() -> dict[str, list[str]]:
    return {
        "queue": sorted(_QUEUE_FACTORIES),
        "destination": sorted(_DESTINATION_FACTORIES),
        "source": sorted(_SOURCE_FACTORIES),
        "schedule": sorted(_SCHEDULE_FACTORIES),
    }


# --------------------------------------------------------------------------- #
# task payload config
# --------------------------------------------------------------------------- #
def task_defaults(env: Optional[Env] = None) -> dict[str, object]:
    """Defaults applied to every task run (from env)."""
    env = env if env is not None else os.environ
    def _f(name, default):
        raw = env.get(name)
        try:
            return float(raw) if raw not in (None, "") else default
        except ValueError:
            return default

    def _i(name, default):
        raw = env.get(name)
        try:
            return int(raw) if raw not in (None, "") else default
        except ValueError:
            return default

    return {
        "max_age_days": _f("WORKSPACE_MAX_AGE_DAYS", 7.0),
        "retention": _i("WORKSPACE_RETENTION", 14),
        "remote_folder_latest": env.get("REMOTE_FOLDER_LATEST") or "latest",
        "remote_folder_archive": env.get("REMOTE_FOLDER_ARCHIVE") or "archive",
    }


# --------------------------------------------------------------------------- #
# built-in providers
# --------------------------------------------------------------------------- #
def _register_builtins() -> None:
    def celery_queue(env: Env, **kw):
        from providers.celery_queue import CeleryQueueProvider

        redis_url = env.get("REDIS_URL") or env.get("BROKER_URL") or DEFAULT_REDIS_URL
        app = kw.pop("app", None)
        if app is None:
            from celery_app import build_app

            app = build_app(redis_url=redis_url, env=env)
        return CeleryQueueProvider(app=app, **kw)

    def gdrive_destination(env: Env, **kw):
        from providers.gdrive_destination import GDriveDestination

        kw.setdefault("remote", env.get("RCLONE_REMOTE", "gdrive"))
        kw.setdefault("root_folder", env.get("GDRIVE_FOLDER", "backups/workspace"))
        return GDriveDestination(**kw)

    def opencode_backup_source(env: Env, **kw):
        from providers.opencode_backup_source import HttpOpencodeBackupSource

        base_url = kw.pop("base_url", None) or env.get("BACKUP_URL")
        if not base_url:
            raise ConfigError("BACKUP_URL is required for source provider 'opencode_backup'")
        token = kw.pop("token", None)
        if token is None:
            token = env.get("BACKUP_TOKEN", "")
        kw.setdefault("timeout_seconds", float(env.get("BACKUP_TIMEOUT_SECONDS", "60")))
        return HttpOpencodeBackupSource(base_url=base_url, token=token, **kw)

    def static_schedule(env: Env, **kw):
        from providers.static_schedule import StaticScheduleProvider

        kw.setdefault("env", env)
        return StaticScheduleProvider(**kw)

    register_queue("celery", celery_queue)
    register_destination("gdrive", gdrive_destination)
    register_source("opencode_backup", opencode_backup_source)
    register_schedule("static", static_schedule)


_register_builtins()
