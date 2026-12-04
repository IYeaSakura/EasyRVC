"""Domain errors that the HTTP layer knows how to render."""

from __future__ import annotations


class ServiceError(RuntimeError):
    """A request problem with the status code it should map to."""

    status_code = 400

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
