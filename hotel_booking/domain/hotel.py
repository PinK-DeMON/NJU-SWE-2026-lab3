"""酒店与房型领域模型，对应 UML 类图中的“酒店与房型”包。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from hotel_booking.config import format_dt
from hotel_booking.domain.enums import (
    HotelStatus,
    MANUAL_ROOM_TRANSITIONS,
    RoomStatus,
)
from hotel_booking.exceptions import InvalidStateTransitionError, ValidationError


@dataclass
class ClosureRecord:
    """酒店临时停业记录（UML: ClosureRecord）。"""

    closure_id: int | None
    hotel_id: int
    start_date: date
    end_date: date
    reason: str
    created_at: datetime

    def covers(self, target_date: date) -> bool:
        """判断指定日期是否处于停业区间内（闭区间）。"""
        return self.start_date <= target_date <= self.end_date

    def overlaps(self, check_in: date, check_out: date) -> bool:
        """判断入住区间 [check_in, check_out) 是否与停业区间有交集。"""
        if check_out <= check_in:
            return False
        last_stay_night = date.fromordinal(check_out.toordinal() - 1)
        return self.start_date <= last_stay_night and check_in <= self.end_date

    def to_dict(self) -> dict[str, Any]:
        return {
            "closure_id": self.closure_id,
            "hotel_id": self.hotel_id,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "reason": self.reason,
            "created_at": format_dt(self.created_at),
        }


@dataclass
class Hotel:
    """酒店实体（UML: Hotel）。"""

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

    def is_open_on(
        self,
        target_date: date,
        closures: Iterable[ClosureRecord] | None = None,
    ) -> bool:
        """判断酒店在指定日期是否正常营业（UML: +当前是否营业(日期): boolean）。"""
        if self.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN}:
            return False
        active_closures = self.closures if closures is None else closures
        return not any(record.covers(target_date) for record in active_closures)

    def to_dict(self) -> dict[str, Any]:
        return {
            "hotel_id": self.hotel_id,
            "name": self.name,
            "city": self.city,
            "address": self.address,
            "star_rating": self.star_rating,
            "status": self.status.value,
            "phone": self.phone,
            "description": self.description,
            "image_url": self.image_url,
            "contact_name": self.contact_name,
            "contact_phone": self.contact_phone,
            "reject_reason": self.reject_reason,
            "created_at": format_dt(self.created_at),
        }


@dataclass
class RoomType:
    """房型实体（UML: RoomType）。"""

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
        """校验人数是否满足房型上限（第一名12岁及以下儿童不计入，第二名起计入）。"""
        if adults < 1 or children < 0:
            return False
        effective_guests = adults + max(0, children - 1)
        return effective_guests <= self.max_occupancy

    def to_dict(self) -> dict[str, Any]:
        return {
            "room_type_id": self.room_type_id,
            "hotel_id": self.hotel_id,
            "name": self.name,
            "bed_type": self.bed_type,
            "max_occupancy": self.max_occupancy,
            "total_rooms": self.total_rooms,
            "area_sqm": self.area_sqm,
            "breakfast_included": self.breakfast_included,
            "base_price": str(self.base_price),
        }


@dataclass
class Room:
    """物理房间实体（UML: Room）。"""

    room_id: int | None
    room_type_id: int
    hotel_id: int
    room_number: str
    status: RoomStatus = RoomStatus.AVAILABLE
    maintenance_end_date: date | None = None

    def validate_manual_transition(self, target_status: RoomStatus) -> None:
        """校验工作人员手动修改房间状态是否合法（REQ-016）。"""
        if self.status == RoomStatus.OCCUPIED:
            raise InvalidStateTransitionError("已入住的房间不能手动修改状态")
        allowed = MANUAL_ROOM_TRANSITIONS.get(self.status, frozenset())
        if target_status not in allowed:
            raise InvalidStateTransitionError(
                f"房间当前状态为「{self.status.value}」，不能手动变更为「{target_status.value}」"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "room_type_id": self.room_type_id,
            "hotel_id": self.hotel_id,
            "room_number": self.room_number,
            "status": self.status.value,
            "maintenance_end_date": (
                self.maintenance_end_date.isoformat()
                if self.maintenance_end_date
                else None
            ),
        }


@dataclass
class DailyInventory:
    """每日库存与价格实体（UML: DailyInventory）。

    关键不变量：0 <= sold_count <= available_count <= total_rooms。
    """

    inventory_id: int | None
    room_type_id: int
    inv_date: date
    available_count: int
    sold_count: int
    price: Decimal
    is_stopped: bool = False

    def remaining(self) -> int:
        """返回剩余可订数量（UML: +剩余数量(): int）。"""
        return max(0, self.available_count - self.sold_count)

    def deduct(self, room_count: int) -> bool:
        """扣减库存（UML: +扣减(间数): boolean）。"""
        if room_count <= 0:
            raise ValidationError("扣减间数必须大于 0")
        if self.is_stopped or self.sold_count + room_count > self.available_count:
            return False
        self.sold_count += room_count
        return True

    def release(self, room_count: int) -> None:
        """释放库存（UML: +释放(间数): void）。"""
        if room_count <= 0:
            raise ValidationError("释放间数必须大于 0")
        self.sold_count = max(0, self.sold_count - room_count)

    def validate_bounds(self, total_rooms: int) -> None:
        """校验库存不变量：已售 <= 可售 <= 房间总数。"""
        if self.available_count < 0:
            raise ValidationError("可售数量不能小于 0")
        if self.available_count > total_rooms:
            raise ValidationError(f"可售数量不能大于房型房间总数（{total_rooms}）")
        if self.available_count < self.sold_count:
            raise ValidationError(f"可售数量不能小于当日已售数量（{self.sold_count}）")
        if self.price <= Decimal("0"):
            raise ValidationError("每日价格必须大于 0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "inventory_id": self.inventory_id,
            "room_type_id": self.room_type_id,
            "date": self.inv_date.isoformat(),
            "available_count": self.available_count,
            "sold_count": self.sold_count,
            "remaining_count": self.remaining(),
            "price": str(self.price),
            "is_stopped": self.is_stopped,
        }
