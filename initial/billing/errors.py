"""Error types shared by the RefundFlow service layer and HTTP layer."""
from __future__ import annotations


class ApiError(Exception):
    """An error that maps directly onto an HTTP error response."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code


def bad_request(message: str, code: str = "validation_error") -> ApiError:
    return ApiError(400, code, message)


def not_found(code: str, message: str) -> ApiError:
    return ApiError(404, code, message)


def conflict(code: str, message: str) -> ApiError:
    return ApiError(409, code, message)


def method_not_allowed() -> ApiError:
    return ApiError(405, "method_not_allowed", "HTTP method not allowed for this endpoint")
