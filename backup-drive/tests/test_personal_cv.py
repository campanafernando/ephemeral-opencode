"""Tests for the standalone personal-CV provider (no network, no rclone)."""

from __future__ import annotations

import copy
import hashlib
import logging
import os
import stat

import pytest

import personal_cv
from personal_cv import (
    MAX_CV_BYTES,
    SCHEMA,
    CvDocument,
    CvManifest,
    CvProvider,
    HashMismatchError,
    InvalidManifestError,
    TooLargeError,
    UnavailableError,
    UnknownCvError,
)

PDF_PT = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
PDF_EN = b"%PDF-1.7\n2 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _document(
    name: str,
    data: bytes,
    *,
    language: str = "en",
    filename: str | None = None,
    default: bool = False,
    **overrides,
) -> dict:
    doc = {
        "name": name,
        "language": language,
        "mime": "application/pdf",
        "bytes": len(data),
        "sha256": _sha(data),
    }
    if filename is not None:
        doc["filename"] = filename
    if default:
        doc["default"] = True
    doc.update(overrides)
    return doc


def _manifest() -> dict:
    return {
        "schema": SCHEMA,
        "default": "cv-pt",
        "documents": [
            _document("cv-pt", PDF_PT, language="pt-BR", filename="cv-pt.pdf", default=True),
            _document("cv-en", PDF_EN, language="en"),
        ],
    }


class FakeCvIO:
    """Injected fetchers.  Records calls, can raise or return bad payloads."""

    def __init__(
        self,
        manifest=None,
        files=None,
        *,
        json_error: Exception | None = None,
        byte_error: Exception | None = None,
    ) -> None:
        self.manifest = manifest
        self.files = dict(files or {})
        self.json_error = json_error
        self.byte_error = byte_error
        self.json_calls = 0
        self.byte_calls: list[str] = []

    def fetch_json(self):
        self.json_calls += 1
        if self.json_error is not None:
            raise self.json_error
        return copy.deepcopy(self.manifest)

    def fetch_bytes(self, name: str):
        self.byte_calls.append(name)
        if self.byte_error is not None:
            raise self.byte_error
        value = self.files[name]
        if isinstance(value, Exception):
            raise value
        return value


def make_provider(io: FakeCvIO | None = None, manifest=None) -> tuple[CvProvider, FakeCvIO]:
    io = io or FakeCvIO(manifest or _manifest(), {"cv-pt": PDF_PT, "cv-en": PDF_EN})
    return CvProvider(io.fetch_json, io.fetch_bytes), io


# --------------------------------------------------------------------------- #
# Manifest validation
# --------------------------------------------------------------------------- #
def test_manifest_validates_default_language_and_metadata():
    manifest = CvManifest.from_dict(_manifest())

    assert manifest.schema == SCHEMA
    assert manifest.schema_version == SCHEMA
    assert manifest.default_name == "cv-pt"
    assert [doc.name for doc in manifest.documents] == ["cv-pt", "cv-en"]

    pt = manifest.get("cv-pt")
    assert pt.bytes == len(PDF_PT)
    assert pt.size == len(PDF_PT)
    assert pt.mime == "application/pdf"
    assert pt.content_type == "application/pdf"
    assert pt.sha256 == _sha(PDF_PT)
    assert pt.resolved_filename == "cv-pt.pdf"
    assert pt.is_default is True

    assert manifest.default_document() is pt
    assert manifest.get("cv-en").is_default is False
    assert manifest.get("cv-en").resolved_filename == "cv-en.pdf"

    assert [doc.name for doc in manifest.by_language("PT-br")] == ["cv-pt"]
    assert [doc.name for doc in manifest.by_language("en")] == ["cv-en"]
    assert manifest.by_language("de") == []

    dumped = manifest.to_dict()
    assert dumped["schema"] == SCHEMA
    assert dumped["default"] == "cv-pt"
    assert dumped["documents"][0]["default"] is True


def test_manifest_accepts_document_map_and_infers_per_document_default():
    raw = {
        "schema": SCHEMA,
        "documents": {
            "alpha": _document("alpha", PDF_PT, language="pt", default=True),
            "beta": _document("beta", PDF_EN, language="en"),
        },
    }

    manifest = CvManifest.from_dict(raw)

    assert manifest.default_name == "alpha"
    assert manifest.default_document().name == "alpha"
    assert manifest.get("alpha").is_default is True
    assert manifest.get("beta").is_default is False


def test_manifest_accepts_json_text():
    import json

    manifest = CvManifest.from_dict(json.dumps(_manifest()).encode("utf-8"))
    assert manifest.default_name == "cv-pt"


def test_manifest_requires_a_default():
    raw = _manifest()
    del raw["default"]
    for doc in raw["documents"]:
        doc.pop("default", None)

    with pytest.raises(InvalidManifestError) as exc:
        CvManifest.from_dict(raw)
    assert exc.value.code == "invalid_manifest"


def test_manifest_rejects_multiple_default_flags():
    raw = _manifest()
    raw["documents"][1]["default"] = True

    with pytest.raises(InvalidManifestError):
        CvManifest.from_dict(raw)


def test_manifest_rejects_conflicting_default_flag():
    raw = _manifest()
    raw["documents"][1]["default"] = True  # explicit default is cv-pt

    with pytest.raises(InvalidManifestError):
        CvManifest.from_dict(raw)


def _set_schema(raw):
    raw["schema"] = "cv/manifest/v2"


def _set_mime(raw):
    raw["documents"][0]["mime"] = "text/plain"


def _set_zero_bytes(raw):
    raw["documents"][0]["bytes"] = 0


def _set_str_bytes(raw):
    raw["documents"][0]["bytes"] = "12"


def _set_bad_hash(raw):
    raw["documents"][0]["sha256"] = "abc"


def _duplicate_name(raw):
    raw["documents"][1]["name"] = "cv-pt"


def _unknown_default(raw):
    raw["default"] = "missing"


def _empty_documents(raw):
    raw["documents"] = []


def _bad_documents_type(raw):
    raw["documents"] = "nope"


def _path_traversal(raw):
    raw["documents"][0]["name"] = "../evil"


def _bad_filename(raw):
    raw["documents"][0]["filename"] = "../evil.pdf"


@pytest.mark.parametrize(
    "mutator",
    [
        _set_schema,
        _set_mime,
        _set_zero_bytes,
        _set_str_bytes,
        _set_bad_hash,
        _duplicate_name,
        _unknown_default,
        _empty_documents,
        _bad_documents_type,
        _path_traversal,
        _bad_filename,
    ],
)
def test_manifest_rejects_invalid_documents(mutator):
    raw = _manifest()
    mutator(raw)

    with pytest.raises(InvalidManifestError) as exc:
        CvManifest.from_dict(raw)
    assert exc.value.code == "invalid_manifest"


def test_document_rejects_non_object_and_bad_default_flag():
    with pytest.raises(InvalidManifestError):
        CvDocument.from_dict(["not", "a", "mapping"])

    # ``_document(default=...)`` only records a boolean flag, so inject the
    # non-boolean value directly instead of through that helper.
    bad_default = _document("x", PDF_PT)
    bad_default["default"] = "yes"

    with pytest.raises(InvalidManifestError):
        CvDocument.from_dict(bad_default)


# --------------------------------------------------------------------------- #
# Provider listing / fetching
# --------------------------------------------------------------------------- #
def test_list_filters_by_language_and_exposes_no_url_or_bytes():
    provider, io = make_provider()

    docs = provider.list()
    assert [doc.name for doc in docs] == ["cv-pt", "cv-en"]
    assert [doc.name for doc in provider.list("EN")] == ["cv-en"]
    assert [doc.name for doc in provider.list("pt-br")] == ["cv-pt"]

    for doc in docs:
        meta = doc.to_dict()
        assert "url" not in meta
        assert "path" not in meta
        assert PDF_PT.decode("latin-1") not in repr(meta)

    # Listing must not download document bodies.
    assert io.byte_calls == []
    assert provider.default_name == "cv-pt"


def test_fetch_returns_verified_bytes_and_uses_default():
    provider, io = make_provider()

    assert provider.fetch("cv-pt") == PDF_PT
    assert provider.fetch("cv-en") == PDF_EN
    assert provider.fetch() == PDF_PT  # manifest default
    assert io.byte_calls == ["cv-pt", "cv-en", "cv-pt"]


def test_fetch_unknown_name_does_not_call_bytes_fetcher():
    provider, io = make_provider()

    with pytest.raises(UnknownCvError) as exc:
        provider.fetch("not-listed")

    assert exc.value.code == "unknown_cv"
    assert io.byte_calls == []


def test_fetch_manifest_is_reloaded_each_call():
    provider, io = make_provider()

    provider.list()
    provider.fetch("cv-pt")

    assert io.json_calls == 2


def test_fetch_hash_mismatch_same_size():
    provider, io = make_provider()
    tampered = bytearray(PDF_PT)
    tampered[-2] ^= 0xFF
    io.files["cv-pt"] = bytes(tampered)

    with pytest.raises(HashMismatchError) as exc:
        provider.fetch("cv-pt")
    assert exc.value.code == "hash_mismatch"


def test_fetch_size_mismatch_is_an_integrity_error():
    provider, io = make_provider()
    io.files["cv-pt"] = PDF_PT + b"trailing"

    with pytest.raises(HashMismatchError) as exc:
        provider.fetch("cv-pt")
    assert exc.value.code == "hash_mismatch"


def test_fetch_declared_too_large_fails_before_io():
    raw = _manifest()
    raw["documents"][0]["bytes"] = MAX_CV_BYTES + 1
    provider, io = make_provider(manifest=raw)

    with pytest.raises(TooLargeError) as exc:
        provider.fetch("cv-pt")
    assert exc.value.code == "too_large"
    assert io.byte_calls == []


def test_fetch_actual_too_large(monkeypatch):
    payload = b"123456789"  # 9 bytes, over the patched 8-byte limit
    raw = {
        "schema": SCHEMA,
        "default": "small",
        "documents": [_document("small", b"12345")],
    }
    io = FakeCvIO(raw, {"small": payload})
    provider = CvProvider(io.fetch_json, io.fetch_bytes)
    monkeypatch.setattr(personal_cv, "MAX_CV_BYTES", 8)

    with pytest.raises(TooLargeError) as exc:
        provider.fetch("small")
    assert exc.value.code == "too_large"
    assert io.byte_calls == ["small"]


def test_fetch_errors_are_typed_unavailable():
    provider, _ = make_provider(FakeCvIO(json_error=RuntimeError("dns boom")))
    with pytest.raises(UnavailableError) as exc:
        provider.list()
    assert exc.value.code == "unavailable"
    assert "dns boom" not in str(exc.value)

    provider, _ = make_provider(FakeCvIO(_manifest(), {}, byte_error=RuntimeError("io boom")))
    with pytest.raises(UnavailableError) as exc:
        provider.fetch("cv-pt")
    assert exc.value.code == "unavailable"
    assert "io boom" not in str(exc.value)

    provider, _ = make_provider(FakeCvIO(_manifest(), {"cv-pt": "not bytes", "cv-en": PDF_EN}))
    with pytest.raises(UnavailableError):
        provider.fetch("cv-pt")


# --------------------------------------------------------------------------- #
# Materialize
# --------------------------------------------------------------------------- #
def test_materialize_writes_private_file_and_returns_metadata(tmp_path):
    provider, _ = make_provider()
    dest = tmp_path / "out"

    result = provider.materialize("cv-pt", dest)
    path, metadata = result  # NamedTuple supports unpacking

    assert isinstance(path, type(dest))
    assert path == dest / "cv-pt.pdf"
    assert path.read_bytes() == PDF_PT
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert metadata["name"] == "cv-pt"
    assert metadata["language"] == "pt-BR"
    assert metadata["mime"] == "application/pdf"
    assert metadata["bytes"] == len(PDF_PT)
    assert metadata["sha256"] == _sha(PDF_PT)
    assert metadata["filename"] == "cv-pt.pdf"
    assert result.name == "cv-pt"
    assert result.sha256 == _sha(PDF_PT)
    assert result.filename == "cv-pt.pdf"

    # No temp files left behind.
    assert [entry.name for entry in dest.iterdir()] == ["cv-pt.pdf"]


def test_materialize_derives_filename_and_uses_default(tmp_path):
    provider, _ = make_provider()
    dest = tmp_path / "cv"

    result = provider.materialize(None, dest)

    assert result.path == dest / "cv-pt.pdf"
    assert result.path.read_bytes() == PDF_PT


def test_materialize_hash_mismatch_leaves_destination_clean(tmp_path):
    provider, io = make_provider()
    io.files["cv-pt"] = PDF_PT[:-3] + b"bad"
    dest = tmp_path / "out"

    with pytest.raises(HashMismatchError):
        provider.materialize("cv-pt", dest)

    assert not dest.exists() or list(dest.iterdir()) == []


def test_materialize_cleans_temp_file_on_move_failure(tmp_path, monkeypatch):
    provider, _ = make_provider()
    dest = tmp_path / "out"

    def boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(personal_cv.os, "replace", boom)

    with pytest.raises(OSError):
        provider.materialize("cv-pt", dest)

    assert dest.exists()
    assert list(dest.iterdir()) == []


def test_materialize_unknown_name_does_not_create_destination(tmp_path):
    provider, io = make_provider()
    dest = tmp_path / "out"

    with pytest.raises(UnknownCvError):
        provider.materialize("missing", dest)

    assert io.byte_calls == []
    assert not dest.exists()


def test_materialize_logs_name_but_not_paths_or_bytes(tmp_path, caplog):
    provider, _ = make_provider()
    dest = tmp_path / "private-cv-dir"

    with caplog.at_level(logging.DEBUG, logger="backup_drive.cv"):
        provider.materialize("cv-pt", dest)

    assert str(dest) not in caplog.text
    assert PDF_PT.decode("latin-1") not in caplog.text
    assert "cv-pt" in caplog.text


def test_materialize_overwrites_existing_file_atomically(tmp_path):
    provider, _ = make_provider()
    dest = tmp_path / "out"
    dest.mkdir()
    existing = dest / "cv-pt.pdf"
    existing.write_bytes(b"old")
    os.chmod(existing, 0o644)

    result = provider.materialize("cv-pt", dest)

    assert result.path.read_bytes() == PDF_PT
    assert stat.S_IMODE(result.path.stat().st_mode) == 0o600
    assert sorted(entry.name for entry in dest.iterdir()) == ["cv-pt.pdf"]
