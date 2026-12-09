"""Domain exceptions for backup-drive.

None of these ever carry secrets.  Messages are sanitized before being raised;
see :func:`core.redact.redact`.
"""

from __future__ import annotations


class BackupError(Exception):
    """Base class for all backup-drive errors."""


class ConfigError(BackupError):
    """Missing or invalid configuration (e.g. unknown provider)."""


class SourceError(BackupError):
    """The source provider could not fulfil a request."""


class DestinationError(BackupError):
    """The destination provider could not fulfil a request."""


class QueueError(BackupError):
    """The queue provider could not enqueue work."""


class IntegrityError(BackupError):
    """A downloaded artifact does not match the expected SHA-256/size."""


class VerificationError(BackupError):
    """A destination object failed post-upload verification."""


class SourceDeleteError(BackupError):
    """The source refused to delete a snapshot (e.g. 409 latest-protection)."""


class UnknownTaskError(BackupError):
    """A task name is not registered."""


class NotReadyError(BackupError):
    """A provider is not ready."""
