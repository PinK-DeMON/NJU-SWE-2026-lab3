"""酒店与房型领域模型（UML: Hotel / RoomType / Room / DailyInventory / ClosureRecord）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from hotel_booking.domain import model_to_dict
from hotel_booking.domain.enums import HotelStatus, MANUAL_ROOM_TRANSITIONS, RoomStatus
from hotel_booking.exceptions import InvalidStateTransitionError, ValidationError


@dataclass
class ClosureRecord:
    closure_id: int | None
    hotel_id: int
    start_date: date
    end_date: date
    reason: str
    created_at: datetime

    def covers(self, target_date: date) -> bool:
        return self.start_date <= target_date <= self.end_date

    def overlaps(self, check_in: date, check_out: date) -> bool:
        return check_out > check_in and self.start_date <= date.fromordinal(check_out.toordinal() - 1) and check_in <= self.end_date

    def to_dict(self) -> dict[str, Any]:
        return model_to_dict(self)


@dataclass
class Hotel:
    hotel_id: int | None
    name: str
    city: str
    address: str
    star_rating: int
    status: HotelStatus = HotelStatus.PENDING_REVIEW
    phone: str = ""
    description: str = ""
    image_url: str = ""
    contact_name: str = ""
    contact_phone: str = ""
    reject_reason: str = ""
    created_at: datetime | None = None
    closures: list[ClosureRecord] = field(default_factory=list)

    def is_open_on(self, target_date: date, closures: Iterable[ClosureRecord] | None = None) -> bool:
        if self.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN}:
            return False
        return not any(rec.covers(target_date) for rec in (self.closures if closures is None else closures))

    def to_dict(self) -> dict[str, Any]:
        return model_to_dict(self, exclude={"closures"})


@dataclass
class RoomType:
    room_type_id: int | None
    hotel_id: int
    name: str
    bed_type: str
    max_occupancy: int
    total_rooms: int
    area_sqm: int = 30
    breakfast_included: bool = False
    base_price: Decimal = Decimal("399.00")

    def validate_guest_capacity(self, adults: int, children: int) -> bool:
        return adults >= 1 and children >= 0 and (adults + max(0, children - 1)) <= self.max_occupancy

    def to_dict(self) -> dict[str, Any]:
        return model_to_dict(self)


@dataclass
class Room:
    room_id: int | None
    room_type_id: int
    hotel_id: int
    room_number: str
    status: RoomStatus = RoomStatus.AVAILABLE
    maintenance_end_date: date | None = None

    def validate_manual_transition(self, target_status: RoomStatus) -> None:
        if self.status == RoomStatus.OCCUPIED:
            raise InvalidStateTransitionError("已入住的房间不能手动修改状态")
        if target_status not in MANUAL_ROOM_TRANSITIONS.get(self.status, frozenset()):
            raise InvalidStateTransitionError(f"房间当前状态为「{self.status.value}」，不能手动变更为「{target_status.value}」")

    def to_dict(self) -> dict[str, Any]:
        return model_to_dict(self)


@dataclass
class DailyInventory:
    inventory_id: int | None
    room_type_id: int
    inv_date: date
    available_count: int
    sold_count: int
    price: Decimal
    is_stopped: bool = False

    def remaining(self) -> int:
        return max(0, self.available_count - self.sold_count)

    def deduct(self, room_count: int) -> bool:
        if room_count <= 0:
            raise ValidationError("扣减间数必须大于 0")
        if self.is_stopped or self.sold_count + room_count > self.available_count:
            return False
        self.sold_count += room_count
        return True

    def release(self, room_count: int) -> None:
        if room_count <= 0:
            raise ValidationError("释放间数必须大于 0")
        self.sold_count = max(0, self.sold_count - room_count)

    def validate_bounds(self, total_rooms: int) -> None:
        if self.available_count < 0:
            raise ValidationError("可售数量不能小于 0")
        if self.available_count > total_rooms:
            raise ValidationError(f"可售数量不能大于房型房间总数（{total_rooms}）")
        if self.available_count < self.sold_count:
            raise ValidationError(f"可售数量不能小于当日已售数量（{self.sold_count}）")
        if self.price <= Decimal("0"):
            raise ValidationError("每日价格必须大于 0")

    def to_dict(self) -> dict[str, Any]:
        return model_to_dict(
            self, exclude={"inv_date"}, extra={"date": self.inv_date.isoformat(), "remaining_count": self.remaining()}
        )
