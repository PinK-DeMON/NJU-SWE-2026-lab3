"""审计日志模块（UML 组件图: AuditMod / REQ-020）。"""

from __future__ import annotations

import json
from typing import Any

from hotel_booking.config import NowProvider, beijing_now
from hotel_booking.data_access.repositories import OperationLogRepository
from hotel_booking.domain.account import Account, PlatformAdmin, Staff
from hotel_booking.domain.audit import OperationLog
from hotel_booking.exceptions import AuthorizationError


def _serialize_snapshot(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class AuditService:
    """只读审计日志服务：记录关键操作并按角色权限提供查询。"""

    def __init__(
        self,
        log_repo: OperationLogRepository,
        now_provider: NowProvider = beijing_now,
    ) -> None:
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
        """写入一条不可篡改的审计日志。"""
        role_label = operator_role or (
            operator.account_type if operator is not None else "SYSTEM"
        )
        op_id = operator.account_id if operator is not None else None
        log = OperationLog(
            log_id=None,
            operator_id=op_id,
            operator_role=role_label,
            hotel_id=hotel_id,
            operation_type=operation_type,
            target_type=target_type,
            target_id=str(target_id),
            before_value=_serialize_snapshot(before_value),
            after_value=_serialize_snapshot(after_value),
            created_at=self._now(),
        )
        return self._log_repo.append(log)

    def list_logs(
        self,
        actor: Account,
        *,
        hotel_id: int | None = None,
        operator_id: int | None = None,
        operation_type: str | None = None,
        limit: int = 200,
    ) -> list[OperationLog]:
        """查询操作日志：平台管理员可查全部，酒店工作人员仅可查本酒店。"""
        if isinstance(actor, PlatformAdmin):
            return self._log_repo.query(
                hotel_id=hotel_id,
                operator_id=operator_id,
                operation_type=operation_type,
                limit=limit,
            )
        if isinstance(actor, Staff):
            if hotel_id is not None and hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限查看其他酒店的操作记录")
            return self._log_repo.query(
                hotel_id=actor.hotel_id,
                operator_id=operator_id,
                operation_type=operation_type,
                limit=limit,
            )
        raise AuthorizationError("当前角色无权限查看操作记录")
