from __future__ import annotations

import subprocess

from providers.gdrive_destination import (
    GDriveDestination,
    clear_healthcheck_cache,
)


def test_healthcheck_uses_short_timeout(monkeypatch):
    clear_healthcheck_cache()
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["timeout"] = kwargs.get("timeout")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    destination = GDriveDestination(remote="drive", root_folder="backups", rclone_binary="rclone")
    assert destination.healthcheck() is True
    assert seen["timeout"] == 5
    assert seen["cmd"][:2] == ["rclone", "lsd"]


def test_healthcheck_timeout_is_false_and_cached(monkeypatch):
    clear_healthcheck_cache()
    calls = {"n": 0}

    def timeout(cmd, **kwargs):
        calls["n"] += 1
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 5))

    monkeypatch.setattr(subprocess, "run", timeout)
    destination = GDriveDestination(remote="drive", root_folder="slow", rclone_binary="rclone")
    assert destination.healthcheck() is False
    assert destination.healthcheck() is False
    assert calls["n"] == 1  # failure cached briefly

    def ok(cmd, **kwargs):
        calls["n"] += 1
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", ok)
    assert destination.healthcheck() is False  # still within failure TTL
    assert calls["n"] == 1


def test_healthcheck_success_is_cached(monkeypatch):
    clear_healthcheck_cache()
    calls = {"n": 0}

    def ok(cmd, **kwargs):
        calls["n"] += 1
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", ok)
    destination = GDriveDestination(remote="drive", root_folder="fast", rclone_binary="rclone")
    assert destination.healthcheck() is True
    assert destination.healthcheck() is True
    assert calls["n"] == 1
