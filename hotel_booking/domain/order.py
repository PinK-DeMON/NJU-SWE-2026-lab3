"""预订与订单领域模型，对应 UML 类图中的“预订与订单”包。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
import secrets
from typing import Any

from hotel_booking.config import (
    ORDER_CONFIRM_TIMEOUT_MINUTES,
    cancel_cutoff_time,
    format_dt,
    mask_phone,
)
from hotel_booking.domain.enums import (
    ALLOWED_ORDER_TRANSITIONS,
    OrderStatus,
    ReviewStatus,
)
from hotel_booking.exceptions import InvalidStateTransitionError, ValidationError


@dataclass
class OrderNight:
    """订单每晚明细（UML: OrderNight）。"""

    order_no: str
    stay_date: date
    room_count: int
    unit_price: Decimal

    @property
    def subtotal(self) -> Decimal:
        """当晚小计金额。"""
        return self.unit_price * self.room_count

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.stay_date.isoformat(),
            "room_count": self.room_count,
            "unit_price": str(self.unit_price),
            "subtotal": str(self.subtotal),
        }


@dataclass
class Order:
    """酒店订单实体（UML: Order）。"""

    order_no: str
    customer_id: int
    hotel_id: int
    room_type_id: int
    check_in_date: date
    check_out_date: date
    room_count: int
    adults_per_room: int
    children_per_room: int
    guest_name: str
    guest_phone: str
    total_amount: Decimal
    status: OrderStatus = OrderStatus.PENDING
    created_at: datetime | None = None
    updated_at: datetime | None = None
    actual_check_out_date: date | None = None
    assigned_rooms: list[str] = field(default_factory=list)
    cancel_reason: str = ""
    idempotency_key: str | None = None
    nights: list[OrderNight] = field(default_factory=list)

    @staticmethod
    def generate_order_no(now: datetime) -> str:
        """生成全局唯一订单号（UML: +生成订单号(): String）。"""
        stamp = now.strftime("%Y%m%d%H%M%S")
        suffix = secrets.token_hex(3).upper()
        return f"ORD{stamp}{suffix}"

    @property
    def confirm_deadline(self) -> datetime | None:
        """订单 30 分钟确认截止时间。"""
        if self.created_at is None:
            return None
        return self.created_at + timedelta(minutes=ORDER_CONFIRM_TIMEOUT_MINUTES)

    def validate_transition(self, target_status: OrderStatus, action_name: str) -> None:
        """依据状态机规则校验订单迁移合法性（REQ-018）。"""
        allowed = ALLOWED_ORDER_TRANSITIONS.get(self.status, frozenset())
        if target_status not in allowed:
            raise InvalidStateTransitionError(
                f"订单{self.status.value}，无法{action_name}"
            )

    def can_modify(self, now: datetime) -> bool:
        """判断顾客当前是否可修改订单（待确认/已确认且在入住前一日18:00前）。"""
        if self.status not in {OrderStatus.PENDING, OrderStatus.CONFIRMED}:
            return False
        return now < cancel_cutoff_time(self.check_in_date)

    def can_customer_cancel(self, now: datetime) -> bool:
        """判断顾客当前是否可在线免费取消订单。"""
        return self.can_modify(now)

    def cancel(self, reason: str, now: datetime) -> None:
        """执行订单取消状态迁移（UML: +取消(原因): void）。"""
        self.validate_transition(OrderStatus.CANCELLED, "取消")
        self.status = OrderStatus.CANCELLED
        self.cancel_reason = reason
        self.updated_at = now

    def modify_terms(
        self,
        new_check_in: date,
        new_check_out: date,
        new_room_count: int,
        new_nights: list[OrderNight],
        now: datetime,
    ) -> bool:
        """更新订单日期、间数与每晚成交价（UML: +修改(入住日期, 间数): boolean）。"""
        if not self.can_modify(now):
            return False
        self.check_in_date = new_check_in
        self.check_out_date = new_check_out
        self.room_count = new_room_count
        self.nights = new_nights
        self.total_amount = sum(
            (night.subtotal for night in new_nights), Decimal("0.00")
        )
        self.updated_at = now
        return True

    def to_dict(self, *, mask_guest_phone: bool = False) -> dict[str, Any]:
        """序列化订单；列表视图可按 REQ-026 隐藏手机号中间四位。"""
        phone_display = mask_phone(self.guest_phone) if mask_guest_phone else self.guest_phone
        return {
            "order_no": self.order_no,
            "customer_id": self.customer_id,
            "hotel_id": self.hotel_id,
            "room_type_id": self.room_type_id,
            "check_in_date": self.check_in_date.isoformat(),
            "check_out_date": self.check_out_date.isoformat(),
            "nights_count": (self.check_out_date - self.check_in_date).days,
            "room_count": self.room_count,
            "adults_per_room": self.adults_per_room,
            "children_per_room": self.children_per_room,
            "guest_name": self.guest_name,
            "guest_phone": phone_display,
            "total_amount": str(self.total_amount),
            "status": self.status.value,
            "created_at": format_dt(self.created_at),
            "updated_at": format_dt(self.updated_at),
            "confirm_deadline": format_dt(self.confirm_deadline),
            "actual_check_out_date": (
                self.actual_check_out_date.isoformat()
                if self.actual_check_out_date
                else None
            ),
            "assigned_rooms": list(self.assigned_rooms),
            "cancel_reason": self.cancel_reason,
            "nights": [night.to_dict() for night in self.nights],
        }


@dataclass
class ModifyRequest:
    """前台提交的价格/库存修改申请（UML: ModifyRequest）。"""

    request_id: int | None
    hotel_id: int
    room_type_id: int
    applicant_id: int
    request_type: str
    target_start_date: date
    target_end_date: date
    proposed_price: Decimal | None
    proposed_available: int | None
    content: str
    review_status: ReviewStatus = ReviewStatus.PENDING
    reviewer_id: int | None = None
    review_comment: str = ""
    order_no: str | None = None
    created_at: datetime | None = None
    reviewed_at: datetime | None = None

    def review(
        self,
        approved: bool,
        comment: str,
        reviewer_id: int,
        reviewed_at: datetime,
    ) -> None:
        """店长审批修改申请（UML: +审批(是否通过, 意见): void）。"""
        if self.review_status != ReviewStatus.PENDING:
            raise InvalidStateTransitionError("该修改申请已审批，不能重复操作")
        if not approved and not comment.strip():
            raise ValidationError("驳回修改申请时必须填写驳回原因")
        self.review_status = ReviewStatus.APPROVED if approved else ReviewStatus.REJECTED
        self.reviewer_id = reviewer_id
        self.review_comment = comment.strip()
        self.reviewed_at = reviewed_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "hotel_id": self.hotel_id,
            "room_type_id": self.room_type_id,
            "applicant_id": self.applicant_id,
            "order_no": self.order_no,
            "request_type": self.request_type,
            "target_start_date": self.target_start_date.isoformat(),
            "target_end_date": self.target_end_date.isoformat(),
            "proposed_price": (
                str(self.proposed_price) if self.proposed_price is not None else None
            ),
            "proposed_available": self.proposed_available,
            "content": self.content,
            "review_status": self.review_status.value,
            "reviewer_id": self.reviewer_id,
            "review_comment": self.review_comment,
            "created_at": format_dt(self.created_at),
            "reviewed_at": format_dt(self.reviewed_at),
        }
