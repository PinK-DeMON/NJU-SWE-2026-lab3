"""站内消息与只读审计日志领域模型（UML: Message / OperationLog）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hotel_booking.domain import model_to_dict


@dataclass
class Message:
    message_id: int | None
    receiver_id: int
    title: str
    content: str
    is_read: bool = False
    related_order_no: str | None = None
    created_at: datetime | None = None

    def mark_read(self) -> None:
        self.is_read = True

    def to_dict(self) -> dict[str, Any]:
        return model_to_dict(self)


@dataclass(frozen=True)
class OperationLog:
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
        return model_to_dict(self)
