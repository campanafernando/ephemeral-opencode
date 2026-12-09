"""Gateway error hierarchy.

All errors are safe to serialize: messages must never contain credentials,
raw paths outside the workspace, remote URLs with userinfo, or file content.
"""

from __future__ import annotations


class GatewayError(Exception):
    """Base class for expected gateway failures."""

    code = "gateway_error"

    def __init__(self, message: str = "") -> None:
        super().__init__(message or self.__class__.__name__)
        self.message = message or self.__class__.__name__

    def to_dict(self) -> dict[str, str]:
        return {"error": self.code, "message": self.message}


class ConfigurationError(GatewayError):
    code = "configuration_error"


class ProjectNotFound(GatewayError):
    code = "project_not_found"


class ProjectAccessDenied(GatewayError):
    code = "project_access_denied"


class PathNotAllowed(GatewayError):
    code = "path_not_allowed"


class FileNotAllowed(GatewayError):
    code = "file_not_allowed"


class FileTooLarge(GatewayError):
    code = "file_too_large"


class GitError(GatewayError):
    code = "git_error"


class GitTimeout(GitError):
    code = "git_timeout"


class SessionNotFound(GatewayError):
    code = "session_not_found"


class PolicyDenied(GatewayError):
    code = "policy_denied"


class ApprovalRequired(GatewayError):
    code = "approval_required"


class ApprovalInvalid(GatewayError):
    code = "approval_invalid"


class ApprovalExpired(ApprovalInvalid):
    code = "approval_expired"


class ApprovalUsed(ApprovalInvalid):
    code = "approval_used"


class ApprovalScopeMismatch(ApprovalInvalid):
    code = "approval_scope_mismatch"


class NotSupported(GatewayError):
    code = "not_supported"
