"""站内消息与审计日志领域模型，对应 UML 类图中的“消息与审计”包。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hotel_booking.config import format_dt


@dataclass
class Message:
    """站内消息实体（UML: Message）。"""

    message_id: int | None
    receiver_id: int
    title: str
    content: str
    is_read: bool = False
    related_order_no: str | None = None
    created_at: datetime | None = None

    def mark_read(self) -> None:
        """标记消息已读（UML: +标记已读(): void）。"""
        self.is_read = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "receiver_id": self.receiver_id,
            "title": self.title,
            "content": self.content,
            "is_read": self.is_read,
            "related_order_no": self.related_order_no,
            "created_at": format_dt(self.created_at),
        }


@dataclass(frozen=True)
class OperationLog:
    """只读审计操作日志实体（UML: OperationLog，REQ-020 要求不可修改或删除）。"""

    log_id: int | None
    operator_id: int | None
    operator_role: str
    hotel_id: int | None
    operation_type: str
    target_type: str
    target_id: str
    before_value: str
    after_value: str
    created_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "log_id": self.log_id,
            "operator_id": self.operator_id,
            "operator_role": self.operator_role,
            "hotel_id": self.hotel_id,
            "operation_type": self.operation_type,
            "target_type": self.target_type,
            "target_id": self.target_id,
            "before_value": self.before_value,
            "after_value": self.after_value,
            "created_at": format_dt(self.created_at),
        }
