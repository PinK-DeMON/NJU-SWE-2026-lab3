"""领域与业务异常定义模块。"""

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
    """输入参数或业务规则校验失败。"""

    status_code = 400
    error_code = "VALIDATION_ERROR"


class AuthenticationError(HotelBookingError):
    """未登录、密码错误、账号被锁定或被禁用。"""

    status_code = 401
    error_code = "AUTHENTICATION_ERROR"


class AuthorizationError(HotelBookingError):
    """角色或数据归属权限不足。"""

    status_code = 403
    error_code = "AUTHORIZATION_ERROR"


class NotFoundError(HotelBookingError):
    """目标资源不存在。"""

    status_code = 404
    error_code = "NOT_FOUND"


class ConflictError(HotelBookingError):
    """并发冲突、状态机非法迁移或库存不足。"""

    status_code = 409
    error_code = "CONFLICT"


class InsufficientInventoryError(ConflictError):
    """库存不足或房型已停售/停业。"""

    error_code = "INSUFFICIENT_INVENTORY"


class InvalidStateTransitionError(ConflictError):
    """状态机不允许的状态迁移。"""

    error_code = "INVALID_STATE_TRANSITION"
