"""预订与订单领域模型（UML: Order / OrderNight / ModifyRequest）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
import secrets
from typing import Any

from hotel_booking.config import ORDER_CONFIRM_TIMEOUT_MINUTES, cancel_cutoff_time, format_dt, mask_phone
from hotel_booking.domain import model_to_dict
from hotel_booking.domain.enums import ALLOWED_ORDER_TRANSITIONS, OrderStatus, ReviewStatus
from hotel_booking.exceptions import InvalidStateTransitionError, ValidationError


@dataclass
class OrderNight:
    order_no: str
    stay_date: date
    room_count: int
    unit_price: Decimal

    @property
    def subtotal(self) -> Decimal:
        return self.unit_price * self.room_count

    def to_dict(self) -> dict[str, Any]:
        return {"date": self.stay_date.isoformat(), "room_count": self.room_count, "unit_price": str(self.unit_price), "subtotal": str(self.subtotal)}


@dataclass
class Order:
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
        return f"ORD{now.strftime('%Y%m%d%H%M%S')}{secrets.token_hex(3).upper()}"

    @property
    def confirm_deadline(self) -> datetime | None:
        return None if self.created_at is None else self.created_at + timedelta(minutes=ORDER_CONFIRM_TIMEOUT_MINUTES)

    def validate_transition(self, target_status: OrderStatus, action_name: str) -> None:
        if target_status not in ALLOWED_ORDER_TRANSITIONS.get(self.status, frozenset()):
            raise InvalidStateTransitionError(f"订单{self.status.value}，无法{action_name}")

    def can_modify(self, now: datetime) -> bool:
        return self.status in {OrderStatus.PENDING, OrderStatus.CONFIRMED} and now < cancel_cutoff_time(self.check_in_date)

    def cancel(self, reason: str, now: datetime) -> None:
        self.validate_transition(OrderStatus.CANCELLED, "取消")
        self.status, self.cancel_reason, self.updated_at = OrderStatus.CANCELLED, reason, now

    def modify_terms(self, new_in: date, new_out: date, new_rooms: int, new_nights: list[OrderNight], now: datetime) -> bool:
        if not self.can_modify(now):
            return False
        self.check_in_date, self.check_out_date, self.room_count, self.nights = new_in, new_out, new_rooms, new_nights
        self.total_amount = sum((n.subtotal for n in new_nights), Decimal("0.00"))
        self.updated_at = now
        return True

    def to_dict(self, *, mask_guest_phone: bool = False) -> dict[str, Any]:
        return model_to_dict(
            self,
            exclude={"idempotency_key"},
            extra={
                "nights_count": (self.check_out_date - self.check_in_date).days,
                "guest_phone": mask_phone(self.guest_phone) if mask_guest_phone else self.guest_phone,
                "confirm_deadline": format_dt(self.confirm_deadline),
            },
        )


@dataclass
class ModifyRequest:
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

    def review(self, approved: bool, comment: str, reviewer_id: int, reviewed_at: datetime) -> None:
        if self.review_status != ReviewStatus.PENDING:
            raise InvalidStateTransitionError("该修改申请已审批，不能重复操作")
        if not approved and not comment.strip():
            raise ValidationError("驳回修改申请时必须填写驳回原因")
        self.review_status = ReviewStatus.APPROVED if approved else ReviewStatus.REJECTED
        self.reviewer_id, self.review_comment, self.reviewed_at = reviewer_id, comment.strip(), reviewed_at

    def to_dict(self) -> dict[str, Any]:
        return model_to_dict(self)
