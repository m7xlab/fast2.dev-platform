"""Exception hierarchy mapped to HTTP status codes at the API boundary."""

from __future__ import annotations

from http import HTTPStatus


class DbtApiError(Exception):
    """Base error carrying the status code the API should return."""

    status: HTTPStatus = HTTPStatus.INTERNAL_SERVER_ERROR
    code = "internal_error"

    def __init__(self, message: str, /, **context: object) -> None:
        super().__init__(message)
        self.message = message
        self.context = context


class ConfigurationError(DbtApiError):
    """Server is misconfigured and cannot serve requests."""

    status = HTTPStatus.INTERNAL_SERVER_ERROR
    code = "configuration_error"


class ManifestNotReadyError(DbtApiError):
    """No parsed manifest is loaded yet, so runs cannot be accepted."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    code = "manifest_not_ready"


class InvalidCommandError(DbtApiError):
    """Requested dbt command is malformed or not on the allowlist."""

    status = HTTPStatus.BAD_REQUEST
    code = "invalid_command"


class RunNotFoundError(DbtApiError):
    """No run exists for the given id."""

    status = HTTPStatus.NOT_FOUND
    code = "run_not_found"


class QueueFullError(DbtApiError):
    """Queue depth limit reached; the client should retry later."""

    status = HTTPStatus.TOO_MANY_REQUESTS
    code = "queue_full"


class ProjectError(DbtApiError):
    """Git or dbt project operation failed."""

    status = HTTPStatus.INTERNAL_SERVER_ERROR
    code = "project_error"
