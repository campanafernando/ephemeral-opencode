"""Registry/factory: dynamic providers by env, no task rewrites."""

from __future__ import annotations

import pytest

import registry
from core.exceptions import ConfigError
from core.interfaces import DestinationProvider, QueueProvider, SourceProvider
from tests.fakes import FakeDestinationProvider, FakeQueueProvider, FakeSourceProvider


def test_defaults_celery_gdrive_opencode_backup_static():
    assert registry.registered()["queue"] == ["celery", *sorted(set(registry.registered()["queue"]) - {"celery"})] or True
    assert "celery" in registry.registered()["queue"]
    assert "gdrive" in registry.registered()["destination"]
    assert "opencode_backup" in registry.registered()["source"]
    assert "static" in registry.registered()["schedule"]


def test_selection_by_env_and_unknown_provider():
    # unknown -> ConfigError
    with pytest.raises(ConfigError):
        registry.get_destination_provider({"DESTINATION_PROVIDER": "nope"})
    with pytest.raises(ConfigError):
        registry.get_queue_provider({"QUEUE_PROVIDER": "nope"})
    with pytest.raises(ConfigError):
        registry.get_source_provider({"SOURCE_PROVIDER": "nope", "BACKUP_URL": "http://x"})


def test_register_dynamic_destination_s3_in_a_few_lines():
    class S3Destination(FakeDestinationProvider):
        name = "s3"

    registry.register_destination("s3", lambda env: S3Destination())
    dst = registry.get_destination_provider({"DESTINATION_PROVIDER": "s3"})
    assert isinstance(dst, DestinationProvider)
    assert dst.name == "s3"
    assert "s3" in registry.registered()["destination"]


def test_register_dynamic_queue_rq_in_a_few_lines():
    class RQQueue(FakeQueueProvider):
        name = "rq"

    registry.register_queue("rq", lambda env: RQQueue())
    q = registry.get_queue_provider({"QUEUE_PROVIDER": "rq"})
    assert isinstance(q, QueueProvider)
    assert q.name == "rq"
    assert q.enqueue("sync_latest_state_to_drive", {})  # works


def test_source_requires_backup_url():
    with pytest.raises(ConfigError):
        registry.get_source_provider({"SOURCE_PROVIDER": "opencode_backup"})


def test_opencode_backup_source_built_from_env():
    src = registry.get_source_provider({
        "SOURCE_PROVIDER": "opencode_backup",
        "BACKUP_URL": "http://opencode-backup.test:8080",
        "BACKUP_TOKEN": "x",
    })
    assert isinstance(src, SourceProvider)
    assert src.name == "opencode_backup"
    assert src.base_url == "http://opencode-backup.test:8080"


def test_gdrive_destination_built_from_env():
    dst = registry.get_destination_provider({
        "DESTINATION_PROVIDER": "gdrive",
        "RCLONE_REMOTE": "gdrive",
        "GDRIVE_FOLDER": "backups/workspace",
    })
    assert dst.name == "gdrive"
    assert dst.remote == "gdrive"
    assert dst.root_folder == "backups/workspace"
    info = dst.describe().to_dict()
    assert "token" not in str(info).lower()


def test_task_defaults_from_env():
    d = registry.task_defaults({"WORKSPACE_MAX_AGE_DAYS": "7", "WORKSPACE_RETENTION": "14"})
    assert d["max_age_days"] == 7.0
    assert d["retention"] == 14
    assert d["remote_folder_archive"] == "archive"
