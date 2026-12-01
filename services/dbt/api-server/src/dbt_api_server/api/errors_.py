"""API-internal exception that carries an HTTP status code.

A real HTTPException would couple this service module to fastapi, so we
use a small dataclass and let the API layer translate to HTTPException.
"""

from __future__ import annotations


class HttpError(Exception):
    """An error that the API should surface as a specific HTTP status."""

    def __init__(self, status_code: int, message: str, code: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code
