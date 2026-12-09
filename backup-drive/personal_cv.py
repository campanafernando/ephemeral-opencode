"""Personal CV provider with injected IO.

This module is intentionally standalone: it imports only the Python standard
library and never imports rclone, httpx, Celery or any network client.  The
caller supplies two fetchers:

``fetch_json()``
    Returns the manifest as a mapping (or a JSON string/bytes).

``fetch_bytes(name)``
    Returns the raw PDF bytes for a **manifest-listed** name.  This module only
    ever calls it with a name that was validated against the manifest.

Manifest schema ``cv/manifest/v1``::

    {
      "schema": "cv/manifest/v1",
      "default": "cv-pt",
      "documents": [
        {
          "name": "cv-pt",
          "language": "pt-BR",
          "mime": "application/pdf",
          "bytes": 12345,
          "sha256": "<64 hex chars>",
          "filename": "cv-pt.pdf"
        }
      ]
    }

``documents`` may also be a mapping of ``name -> document``.  ``filename`` is
optional (derived from ``name``); ``default`` may be omitted when exactly one
document sets ``"default": true``.  Documents are schema-validated: names are
safe path components, the MIME type is PDF, the declared size is a positive
integer and the SHA-256 is 64 hex characters.

Guarantees:

* only names present in the manifest can be fetched/materialized;
* fetched content is capped at :data:`MAX_CV_BYTES` (10 MiB);
* every download is checked against both the declared size and SHA-256;
* materialized files are written through a ``0600`` temp file and atomically
  moved into place;
* no public URL is exposed and no byte content or filesystem path is logged.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

__all__ = [
    "MAX_CV_BYTES",
    "CvError",
    "UnknownCvError",
    "InvalidManifestError",
    "HashMismatchError",
    "TooLargeError",
    "UnavailableError",
    "CvDocument",
    "CvManifest",
    "MaterializedCv",
    "CvProvider",
]

log = logging.getLogger("backup_drive.cv")

SCHEMA = "cv/manifest/v1"
PDF_MIME = "application/pdf"
MAX_CV_BYTES = 10 * 1024 * 1024

_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256_HEX = re.compile(r"^[0-9a-fA-F]{64}$")


# --------------------------------------------------------------------------- #
# Typed errors
# --------------------------------------------------------------------------- #
class CvError(Exception):
    """Base class for CV provider errors.  Messages never contain bytes/paths."""

    code = "cv_error"


class UnknownCvError(CvError):
    """The requested name is not listed in the manifest."""

    code = "unknown_cv"


class InvalidManifestError(CvError):
    """The manifest is malformed or fails schema validation."""

    code = "invalid_manifest"


class HashMismatchError(CvError):
    """Fetched bytes do not match the manifest size or SHA-256."""

    code = "hash_mismatch"


class TooLargeError(CvError):
    """A document is larger than :data:`MAX_CV_BYTES`."""

    code = "too_large"


class UnavailableError(CvError):
    """The injected IO callable failed or returned an unusable value."""

    code = "unavailable"


# --------------------------------------------------------------------------- #
# Data models
# --------------------------------------------------------------------------- #
def _invalid(message: str) -> InvalidManifestError:
    return InvalidManifestError(f"invalid_manifest: {message}")


def _clean_text(value: Any, field: str, *, required: bool) -> Optional[str]:
    if value is None:
        if required:
            raise _invalid(f"{field} is required")
        return None
    if not isinstance(value, str):
        raise _invalid(f"{field} must be a string")
    text = value.strip()
    if not text:
        if required:
            raise _invalid(f"{field} must not be empty")
        return None
    return text


def _safe_component(value: Any, field: str) -> str:
    text = _clean_text(value, field, required=True)
    assert text is not None  # for type checkers
    if not _SAFE_COMPONENT.fullmatch(text):
        raise _invalid(f"{field} must be a safe path component")
    return text


def _positive_int(value: Any, field: str) -> int:
    # bool is an int subclass; reject it explicitly.
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{field} must be an integer")
    if value <= 0:
        raise _invalid(f"{field} must be positive")
    return value


def _sha256_hex(value: Any) -> str:
    text = _clean_text(value, "sha256", required=True)
    assert text is not None
    if not _SHA256_HEX.fullmatch(text):
        raise _invalid("sha256 must be 64 hex characters")
    return text.lower()


def _pdf_mime(value: Any) -> str:
    text = _clean_text(value, "mime", required=True)
    assert text is not None
    # Accept parameters such as ``application/pdf; charset=binary`` but store
    # the canonical type.
    base = text.split(";", 1)[0].strip().lower()
    if base != PDF_MIME:
        raise _invalid(f"mime must be {PDF_MIME}")
    return PDF_MIME


@dataclass(frozen=True)
class CvDocument:
    """One validated CV document entry."""

    name: str
    language: Optional[str]
    mime: str
    bytes: int
    sha256: str
    filename: Optional[str] = None
    is_default: bool = False

    @property
    def size(self) -> int:
        """Alias for :attr:`bytes` (the declared size)."""

        return self.bytes

    @property
    def content_type(self) -> str:
        """Alias for :attr:`mime`."""

        return self.mime

    @property
    def resolved_filename(self) -> str:
        """Safe filename used by :meth:`CvProvider.materialize`."""

        return self.filename or f"{self.name}.pdf"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "language": self.language,
            "mime": self.mime,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "filename": self.resolved_filename,
            "default": self.is_default,
        }

    @classmethod
    def from_dict(cls, raw: Any, *, name: Optional[str] = None) -> "CvDocument":
        if not isinstance(raw, Mapping):
            raise _invalid("document must be an object")

        raw_name = raw.get("name")
        if name is not None and raw_name is not None and name != raw_name:
            raise _invalid("document name does not match its mapping key")
        resolved_name = _safe_component(name if name is not None else raw_name, "name")

        language = _clean_text(raw.get("language"), "language", required=False)

        filename = None
        if raw.get("filename") is not None:
            filename = _safe_component(raw.get("filename"), "filename")

        is_default = raw.get("default", False)
        if not isinstance(is_default, bool):
            raise _invalid("default must be a boolean")

        return cls(
            name=resolved_name,
            language=language,
            mime=_pdf_mime(raw.get("mime")),
            bytes=_positive_int(raw.get("bytes", raw.get("size")), "bytes"),
            sha256=_sha256_hex(raw.get("sha256")),
            filename=filename,
            is_default=is_default,
        )


@dataclass(frozen=True)
class CvManifest:
    """A validated ``cv/manifest/v1`` manifest."""

    schema: str
    default: str
    documents: tuple[CvDocument, ...]

    @property
    def schema_version(self) -> str:
        return self.schema

    @property
    def default_name(self) -> str:
        return self.default

    def get(self, name: str) -> CvDocument:
        """Return the document called ``name`` or raise :class:`UnknownCvError`."""

        for doc in self.documents:
            if doc.name == name:
                return doc
        raise UnknownCvError(f"unknown_cv: {name!r} is not listed in the manifest")

    def default_document(self) -> CvDocument:
        return self.get(self.default)

    def by_language(self, language: str) -> list[CvDocument]:
        """Return documents whose language matches ``language`` (case-insensitive)."""

        target = (language or "").strip().lower()
        return [doc for doc in self.documents if (doc.language or "").lower() == target]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "default": self.default,
            "documents": [doc.to_dict() for doc in self.documents],
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "CvManifest":
        if isinstance(raw, (bytes, bytearray)):
            try:
                raw = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise _invalid("manifest is not valid JSON") from exc
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise _invalid("manifest is not valid JSON") from exc
        if not isinstance(raw, Mapping):
            raise _invalid("manifest must be an object")

        schema = raw.get("schema", raw.get("schema_version"))
        if schema != SCHEMA:
            raise _invalid(f"schema must be {SCHEMA!r}")

        raw_documents = raw.get("documents", raw.get("cvs"))
        if isinstance(raw_documents, Mapping):
            documents = [
                CvDocument.from_dict(value, name=str(key))
                for key, value in raw_documents.items()
            ]
        elif isinstance(raw_documents, Sequence) and not isinstance(
            raw_documents, (str, bytes, bytearray)
        ):
            documents = [CvDocument.from_dict(value) for value in raw_documents]
        else:
            raise _invalid("documents must be an array or object")

        if not documents:
            raise _invalid("documents must not be empty")

        seen: set[str] = set()
        for doc in documents:
            if doc.name in seen:
                raise _invalid(f"duplicate document name {doc.name!r}")
            seen.add(doc.name)

        flagged = [doc for doc in documents if doc.is_default]
        explicit = raw.get("default", raw.get("default_name"))

        if explicit is None:
            if len(flagged) != 1:
                raise _invalid("default must name an existing document")
            default_name = flagged[0].name
        else:
            default_name = _clean_text(explicit, "default", required=True)
            assert default_name is not None
            if default_name not in seen:
                raise _invalid("default must name an existing document")
            if any(doc.name != default_name for doc in flagged):
                raise _invalid("only the default document may set default=true")

        # Keep is_default consistent with the resolved default.
        documents = tuple(
            CvDocument(
                name=doc.name,
                language=doc.language,
                mime=doc.mime,
                bytes=doc.bytes,
                sha256=doc.sha256,
                filename=doc.filename,
                is_default=doc.name == default_name,
            )
            for doc in documents
        )

        return cls(schema=SCHEMA, default=default_name, documents=documents)


class MaterializedCv(NamedTuple):
    """Result of :meth:`CvProvider.materialize`.

    Unpacks as ``(path, metadata)`` and exposes ``.path`` / ``.metadata``.
    """

    path: Path
    metadata: dict[str, Any]

    @property
    def name(self) -> str:
        return str(self.metadata["name"])

    @property
    def sha256(self) -> str:
        return str(self.metadata["sha256"])

    @property
    def bytes(self) -> int:
        return int(self.metadata["bytes"])

    @property
    def filename(self) -> str:
        return str(self.metadata["filename"])


# --------------------------------------------------------------------------- #
# Provider
# --------------------------------------------------------------------------- #
JsonFetcher = Callable[[], Any]
BytesFetcher = Callable[[str], Any]


class CvProvider:
    """Read-only CV provider backed by injected IO.

    Parameters
    ----------
    fetch_json:
        Zero-argument callable returning the manifest mapping (or JSON text).
    fetch_bytes:
        Callable taking a manifest-listed CV name and returning PDF bytes.
    """

    name = "personal_cv"

    def __init__(self, fetch_json: JsonFetcher, fetch_bytes: BytesFetcher) -> None:
        if not callable(fetch_json):
            raise TypeError("fetch_json must be callable")
        if not callable(fetch_bytes):
            raise TypeError("fetch_bytes must be callable")
        self._fetch_json = fetch_json
        self._fetch_bytes = fetch_bytes

    # -- manifest ---------------------------------------------------------- #
    def manifest(self) -> CvManifest:
        """Fetch and validate the manifest on every call (fresh by default)."""

        try:
            raw = self._fetch_json()
        except CvError:
            raise
        except Exception as exc:  # noqa: BLE001 - injected IO boundary
            raise UnavailableError("unavailable: could not load CV manifest") from exc

        try:
            return CvManifest.from_dict(raw)
        except CvError:
            raise
        except Exception as exc:  # noqa: BLE001 - defensive around injected data
            raise InvalidManifestError("invalid_manifest: could not parse manifest") from exc

    def list(self, language: Optional[str] = None) -> list[CvDocument]:
        """Return validated document metadata, optionally filtered by language."""

        docs = list(self.manifest().documents)
        if language is not None:
            docs = [doc for doc in docs if (doc.language or "").lower() == language.strip().lower()]
        return docs

    @property
    def default_name(self) -> str:
        return self.manifest().default_name

    # -- fetch ------------------------------------------------------------- #
    def fetch(self, name: Optional[str] = None) -> bytes:
        """Return verified PDF bytes for ``name`` (or the manifest default)."""

        doc = self._resolve(name)
        return self._fetch_verified(doc)

    def materialize(self, name: Optional[str], dest_dir: os.PathLike[str] | str) -> MaterializedCv:
        """Write verified PDF bytes to ``dest_dir`` and return path + metadata.

        The write goes through a ``0600`` temp file in ``dest_dir`` and is moved
        into place atomically.  On any failure the temp file is removed.
        """

        doc = self._resolve(name)
        data = self._fetch_verified(doc)

        directory = Path(dest_dir)
        directory.mkdir(parents=True, exist_ok=True)

        final_path = directory / doc.resolved_filename
        fd, tmp_name = tempfile.mkstemp(prefix=".cv-", suffix=".pdf", dir=str(directory))
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fd = -1
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, final_path)
            os.chmod(final_path, 0o600)
        except BaseException:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
            raise

        metadata = doc.to_dict()
        metadata["filename"] = doc.resolved_filename
        log.debug("materialized cv %s", doc.name)  # name only: no paths/bytes
        return MaterializedCv(path=final_path, metadata=metadata)

    # -- internals --------------------------------------------------------- #
    def _resolve(self, name: Optional[str]) -> CvDocument:
        manifest = self.manifest()
        if name is None:
            return manifest.default_document()
        return manifest.get(name)

    def _fetch_verified(self, doc: CvDocument) -> bytes:
        if doc.bytes > MAX_CV_BYTES:
            raise TooLargeError(
                f"too_large: {doc.name!r} declares {doc.bytes} bytes "
                f"(limit {MAX_CV_BYTES})"
            )

        try:
            raw = self._fetch_bytes(doc.name)
        except CvError:
            raise
        except Exception as exc:  # noqa: BLE001 - injected IO boundary
            raise UnavailableError(f"unavailable: could not fetch cv {doc.name!r}") from exc

        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise UnavailableError(f"unavailable: cv {doc.name!r} did not return bytes")
        data = bytes(raw)

        if len(data) > MAX_CV_BYTES:
            raise TooLargeError(
                f"too_large: cv {doc.name!r} is {len(data)} bytes "
                f"(limit {MAX_CV_BYTES})"
            )
        if len(data) != doc.bytes:
            raise HashMismatchError(
                f"hash_mismatch: cv {doc.name!r} has {len(data)} bytes, "
                f"manifest declares {doc.bytes}"
            )

        actual = hashlib.sha256(data).hexdigest()
        if not hmac.compare_digest(actual, doc.sha256):
            raise HashMismatchError(
                f"hash_mismatch: cv {doc.name!r} sha256 {actual} != {doc.sha256}"
            )
        return data
