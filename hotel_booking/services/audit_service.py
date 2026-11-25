"""审计日志模块（AuditMod / REQ-020）。"""

from __future__ import annotations

import json
from typing import Any

from hotel_booking.config import NowProvider, beijing_now
from hotel_booking.data_access.repositories import OperationLogRepository
from hotel_booking.domain.account import Account, PlatformAdmin, Staff
from hotel_booking.domain.audit import OperationLog
from hotel_booking.exceptions import AuthorizationError


def _dump(value: Any) -> str:
    if value is None or value == "":
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


class AuditService:
    """只读审计日志服务：记录关键操作并按角色权限查询。"""

    def __init__(self, log_repo: OperationLogRepository, now_provider: NowProvider = beijing_now) -> None:
        self._log_repo = log_repo
        self._now = now_provider

    def record(
        self,
        *,
        operator: Account | None,
        operation_type: str,
        target_type: str,
        target_id: str,
        hotel_id: int | None = None,
        before_value: Any = "",
        after_value: Any = "",
        operator_role: str | None = None,
    ) -> OperationLog:
        role = operator_role or (operator.account_type if operator else "SYSTEM")
        op_id = operator.account_id if operator else None
        return self._log_repo.append(
            OperationLog(
                None, op_id, role, hotel_id, operation_type, target_type,
                str(target_id), _dump(before_value), _dump(after_value), self._now(),
            )
        )

    def list_logs(
        self,
        actor: Account,
        *,
        hotel_id: int | None = None,
        operator_id: int | None = None,
        operation_type: str | None = None,
        limit: int = 200,
    ) -> list[OperationLog]:
        if isinstance(actor, PlatformAdmin):
            return self._log_repo.query(hotel_id=hotel_id, operator_id=operator_id, operation_type=operation_type, limit=limit)
        if isinstance(actor, Staff):
            if hotel_id is not None and hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限查看其他酒店的操作记录")
            return self._log_repo.query(hotel_id=actor.hotel_id, operator_id=operator_id, operation_type=operation_type, limit=limit)
        raise AuthorizationError("当前角色无权限查看操作记录")
