"""Tests for the flag-gated, read-only personal-ops CV router.

No rclone, network, Redis or real secrets are used: the API provider and the
source runner are fakes.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402
import personal_api  # noqa: E402
from personal_cv import SCHEMA, CvProvider, UnknownCvError  # noqa: E402

TOKEN = "personal-ops-test-token-123"
PDF_PT = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
PDF_EN = b"%PDF-1.7\n2 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _document(name: str, data: bytes, *, language: str = "en", default: bool = False) -> dict:
    doc = {
        "name": name,
        "language": language,
        "mime": "application/pdf",
        "bytes": len(data),
        "sha256": _sha(data),
    }
    if default:
        doc["default"] = True
    return doc


def _manifest() -> dict:
    return {
        "schema": SCHEMA,
        "default": "cv-pt",
        "documents": [
            _document("cv-pt", PDF_PT, language="pt-BR", default=True),
            _document("cv-en", PDF_EN, language="en"),
        ],
    }


class FakeCvIO:
    def __init__(self, manifest=None, files=None) -> None:
        self.manifest = manifest if manifest is not None else _manifest()
        self.files = dict(files or {"cv-pt": PDF_PT, "cv-en": PDF_EN})
        self.json_calls = 0
        self.byte_calls: list[str] = []

    def fetch_json(self):
        self.json_calls += 1
        return copy.deepcopy(self.manifest)

    def fetch_bytes(self, name: str):
        self.byte_calls.append(name)
        return self.files[name]


@pytest.fixture
def io() -> FakeCvIO:
    return FakeCvIO()


@pytest.fixture
def client(monkeypatch, io) -> TestClient:
    monkeypatch.setenv("PERSONAL_OPS_ENABLED", "1")
    monkeypatch.setenv("PERSONAL_OPS_CV_ENABLED", "1")
    monkeypatch.setenv("PERSONAL_OPS_TOKEN", TOKEN)
    monkeypatch.setenv("CV_DRIVE_REMOTE", "gdrive")
    monkeypatch.setenv("CV_DRIVE_FOLDER", "backups/workspace/CV")
    monkeypatch.setattr(
        personal_api,
        "build_provider",
        lambda *a, **k: CvProvider(io.fetch_json, io.fetch_bytes),
    )
    return TestClient(api.app)


# --------------------------------------------------------------------------- #
# Flag gating / auth
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "flag",
    ["PERSONAL_OPS_ENABLED", "PERSONAL_OPS_CV_ENABLED"],
)
def test_each_flag_off_returns_503(client, monkeypatch, flag):
    monkeypatch.delenv(flag, raising=False)

    for path in ("/api/personal/health", "/api/personal/cv", "/api/personal/cv/cv-pt"):
        response = client.get(path, headers=AUTH)
        assert response.status_code == 503, (path, response.text)
        assert response.json()["error"] == "personal_ops_disabled"
        assert TOKEN not in response.text


def test_missing_token_configuration_fails_closed(client, monkeypatch):
    monkeypatch.delenv("PERSONAL_OPS_TOKEN", raising=False)

    response = client.get("/api/personal/cv", headers=AUTH)
    assert response.status_code == 503
    assert response.json()["error"] == "not_configured"


def test_bearer_token_is_required(client):
    for path in ("/api/personal/health", "/api/personal/cv", "/api/personal/cv/cv-pt"):
        missing = client.get(path)
        assert missing.status_code == 401, path
        assert missing.headers["www-authenticate"] == "Bearer"
        wrong = client.get(path, headers={"Authorization": "Bearer wrong-token"})
        assert wrong.status_code == 401, path
        assert TOKEN not in missing.text + wrong.text


def test_health_reports_enabled_without_paths_or_token(client):
    response = client.get("/api/personal/health", headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["service"] == "personal-ops"
    assert body["cv"] == {"enabled": True, "configured": True}
    assert TOKEN not in response.text
    assert "backups/workspace" not in response.text
    assert "gdrive" not in response.text


def test_health_configured_false_without_remote(client, monkeypatch):
    monkeypatch.delenv("CV_DRIVE_REMOTE", raising=False)
    monkeypatch.delenv("RCLONE_REMOTE", raising=False)

    response = client.get("/api/personal/health", headers=AUTH)

    assert response.status_code == 200
    assert response.json()["cv"]["configured"] is False


# --------------------------------------------------------------------------- #
# Manifest listing
# --------------------------------------------------------------------------- #
def test_list_returns_manifest_metadata_without_bytes(client, io):
    response = client.get("/api/personal/cv", headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["schema"] == SCHEMA
    assert body["default"] == "cv-pt"
    assert [doc["name"] for doc in body["documents"]] == ["cv-pt", "cv-en"]
    assert body["documents"][0]["sha256"] == _sha(PDF_PT)
    assert "%PDF" not in response.text
    assert PDF_PT.decode("latin-1") not in response.text
    assert io.byte_calls == []


# --------------------------------------------------------------------------- #
# PDF download
# --------------------------------------------------------------------------- #
def test_download_returns_verified_pdf_bytes(client, io):
    response = client.get("/api/personal/cv/cv-pt", headers=AUTH)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.content == PDF_PT
    assert io.byte_calls == ["cv-pt"]


def test_unknown_name_is_404_without_fetching_bytes(client, io):
    response = client.get("/api/personal/cv/not-listed", headers=AUTH)

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"
    assert io.byte_calls == []


@pytest.mark.parametrize(
    "suffix",
    ["..", "..%5Cevil", "%2e%2e", "bad%00name", "has%20space", "-leading"],
)
def test_unsafe_names_are_rejected(client, io, suffix):
    response = client.get(f"/api/personal/cv/{suffix}", headers=AUTH)

    assert response.status_code in {400, 404}, (suffix, response.status_code, response.text)
    body = response.json()
    # ``..`` may be normalized away by the HTTP client before routing; that is
    # still a rejection, just from the framework's normal path handling.
    assert body.get("error") in {"invalid_name", "not_found"} or body.get("detail") == "Not Found"
    assert io.byte_calls == []


def test_encoded_slash_traversal_does_not_reach_provider(client, io):
    response = client.get("/api/personal/cv/%2e%2e%2fmanifest", headers=AUTH)

    assert response.status_code in {400, 404}
    assert io.byte_calls == []


# --------------------------------------------------------------------------- #
# Integrity / no leaks
# --------------------------------------------------------------------------- #
def test_hash_mismatch_is_502_and_never_returns_tampered_bytes(client, io):
    tampered = PDF_PT[:-2] + b"XX"
    io.files["cv-pt"] = tampered

    response = client.get("/api/personal/cv/cv-pt", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"] == "cv_integrity_error"
    assert response.content != tampered
    assert PDF_PT not in response.content


def test_size_mismatch_is_502(client, io):
    io.files["cv-pt"] = PDF_PT + b"extra"

    response = client.get("/api/personal/cv/cv-pt", headers=AUTH)

    assert response.status_code == 502
    assert response.json()["error"] == "cv_integrity_error"


def test_provider_errors_do_not_leak_token_or_paths(client, monkeypatch, caplog):
    secret_path = "/private/workspace/secret-cv-dir"

    def boom(*args, **kwargs):
        raise RuntimeError(f"cannot read {secret_path} with {TOKEN}")

    monkeypatch.setattr(personal_api, "build_provider", boom)

    with caplog.at_level(logging.DEBUG):
        response = client.get("/api/personal/cv/cv-pt", headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"] == "cv_unavailable"
    assert TOKEN not in response.text
    assert secret_path not in response.text
    assert TOKEN not in caplog.text
    assert secret_path not in caplog.text


def test_manifest_failure_does_not_leak_details(client, monkeypatch, caplog):
    def boom(*args, **kwargs):
        raise RuntimeError(f"boom at {TOKEN}")

    monkeypatch.setattr(personal_api, "build_provider", boom)

    with caplog.at_level(logging.DEBUG):
        response = client.get("/api/personal/cv", headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error"] == "cv_unavailable"
    assert TOKEN not in response.text
    assert TOKEN not in caplog.text


# --------------------------------------------------------------------------- #
# rclone source (fake runner; no subprocess)
# --------------------------------------------------------------------------- #
def _source_runner(calls, manifest, files):
    payload = json.dumps(manifest).encode("utf-8")
    by_filename = {f"{name}.pdf": data for name, data in files.items()}

    def runner(argv, timeout):
        calls.append((argv, timeout))
        path = argv[2]
        if path.endswith("/manifest.json"):
            return payload
        for filename, data in by_filename.items():
            if path.endswith("/" + filename):
                return data
        raise AssertionError(f"unexpected rclone path {path}")

    return runner


def test_source_uses_fixed_argv_and_never_user_controlled_folder():
    calls: list = []
    source = personal_api.RcloneCvSource(
        "gdrive",
        "backups/workspace/CV",
        binary="/usr/bin/rclone",
        timeout=7,
        runner=_source_runner(calls, _manifest(), {"cv-pt": PDF_PT, "cv-en": PDF_EN}),
    )

    assert source.fetch_json() == json.dumps(_manifest()).encode("utf-8")
    assert source.fetch_bytes("cv-pt") == PDF_PT

    assert calls[0][0] == [
        "/usr/bin/rclone",
        "cat",
        "gdrive:backups/workspace/CV/manifest.json",
    ]
    assert calls[-1][0] == [
        "/usr/bin/rclone",
        "cat",
        "gdrive:backups/workspace/CV/cv-pt.pdf",
    ]
    assert all(call[1] == 7 for call in calls)


def test_source_rejects_name_not_in_manifest_without_document_read():
    calls: list = []
    source = personal_api.RcloneCvSource(
        "gdrive",
        "backups/workspace/CV",
        binary="rclone",
        runner=_source_runner(calls, _manifest(), {"cv-pt": PDF_PT}),
    )

    with pytest.raises(UnknownCvError):
        source.fetch_bytes("../evil")

    assert [call[0][2] for call in calls] == [
        "gdrive:backups/workspace/CV/manifest.json"
    ]


def test_source_rejects_oversized_manifest():
    source = personal_api.RcloneCvSource(
        "gdrive",
        "backups/workspace/CV",
        max_bytes=8,
        runner=lambda argv, timeout: b"0123456789",
    )

    with pytest.raises(Exception) as exc:
        source.fetch_json()

    assert getattr(exc.value, "code", "") == "too_large"


def test_cv_settings_use_fixed_env_defaults(monkeypatch):
    monkeypatch.delenv("CV_DRIVE_REMOTE", raising=False)
    monkeypatch.delenv("CV_DRIVE_FOLDER", raising=False)
    monkeypatch.setenv("RCLONE_REMOTE", "gdrive")
    monkeypatch.setenv("GDRIVE_FOLDER", "backups/workspace")
    monkeypatch.setenv("PERSONAL_CV_MAX_BYTES", "10MB")
    monkeypatch.setenv("PERSONAL_CV_TIMEOUT_SECONDS", "12")

    remote, folder, timeout, max_bytes = personal_api._cv_source_settings()

    assert remote == "gdrive"
    assert folder == "backups/workspace/CV"
    assert timeout == 12
    assert max_bytes == 10_000_000


def test_cv_settings_explicit_env_overrides_defaults(monkeypatch):
    monkeypatch.setenv("RCLONE_REMOTE", "other")
    monkeypatch.setenv("GDRIVE_FOLDER", "ignored")
    monkeypatch.setenv("CV_DRIVE_REMOTE", "gdrive")
    monkeypatch.setenv("CV_DRIVE_FOLDER", "personal/cv")

    remote, folder, _timeout, _max_bytes = personal_api._cv_source_settings()

    assert remote == "gdrive"
    assert folder == "personal/cv"


def test_cv_settings_reject_traversal_folder(monkeypatch):
    monkeypatch.setenv("CV_DRIVE_REMOTE", "gdrive")
    monkeypatch.setenv("CV_DRIVE_FOLDER", "backups/../../etc")

    with pytest.raises(Exception) as exc:
        personal_api._cv_source_settings()

    assert getattr(exc.value, "code", "") == "unavailable"


def test_source_falls_back_when_manifest_filename_has_duplicate_extension():
    manifest = _manifest()
    manifest["documents"][0]["filename"] = "cv-pt.pdf.pdf"
    payload = json.dumps(manifest).encode("utf-8")

    def runner(argv, timeout):
        path = argv[2]
        if path.endswith("/manifest.json"):
            return payload
        if path.endswith("/cv-pt.pdf"):
            return PDF_PT
        raise personal_api.UnavailableError("missing file")

    source = personal_api.RcloneCvSource(
        "gdrive",
        "backups/workspace/CV",
        binary="rclone",
        runner=runner,
    )

    assert source.fetch_bytes("cv-pt") == PDF_PT
