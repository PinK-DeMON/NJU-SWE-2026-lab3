"""领域与业务异常定义。"""

from __future__ import annotations

from typing import Any


class HotelBookingError(Exception):
    """酒店预订系统基础异常。"""

    status_code: int = 400
    error_code: str = "BUSINESS_ERROR"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code
        self.details = details or {}


class ValidationError(HotelBookingError):
    status_code, error_code = 400, "VALIDATION_ERROR"


class AuthenticationError(HotelBookingError):
    status_code, error_code = 401, "AUTHENTICATION_ERROR"


class AuthorizationError(HotelBookingError):
    status_code, error_code = 403, "AUTHORIZATION_ERROR"


class NotFoundError(HotelBookingError):
    status_code, error_code = 404, "NOT_FOUND"


class ConflictError(HotelBookingError):
    status_code, error_code = 409, "CONFLICT"


class InsufficientInventoryError(ConflictError):
    error_code = "INSUFFICIENT_INVENTORY"


class InvalidStateTransitionError(ConflictError):
    error_code = "INVALID_STATE_TRANSITION"
