"""领域枚举与状态机迁移表（对应 UML 类图与状态图）。"""

from __future__ import annotations

from enum import Enum


class AccountStatus(str, Enum):
    ACTIVE = "启用"
    DISABLED = "禁用"


class StaffRole(str, Enum):
    MANAGER = "店长"
    RECEPTIONIST = "前台"


class HotelStatus(str, Enum):
    PENDING_REVIEW = "待审核"
    OPEN = "营业中"
    TEMPORARILY_CLOSED = "临时停业"
    TAKEN_DOWN = "已下架"


class RoomStatus(str, Enum):
    AVAILABLE = "空闲"
    OCCUPIED = "已入住"
    DIRTY = "待清扫"
    MAINTENANCE = "维修中"


class OrderStatus(str, Enum):
    PENDING = "待确认"
    CONFIRMED = "已确认"
    REJECTED = "已拒绝"
    CANCELLED = "已取消"
    CHECKED_IN = "已入住"
    COMPLETED = "已完成"
    NO_SHOW = "未入住"


class ReviewStatus(str, Enum):
    PENDING = "待审核"
    APPROVED = "通过"
    REJECTED = "驳回"


ALLOWED_ORDER_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING: frozenset({OrderStatus.CONFIRMED, OrderStatus.REJECTED, OrderStatus.CANCELLED}),
    OrderStatus.CONFIRMED: frozenset({OrderStatus.CANCELLED, OrderStatus.CHECKED_IN, OrderStatus.NO_SHOW}),
    OrderStatus.CHECKED_IN: frozenset({OrderStatus.COMPLETED}),
    OrderStatus.REJECTED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.COMPLETED: frozenset(),
    OrderStatus.NO_SHOW: frozenset(),
}

MANUAL_ROOM_TRANSITIONS: dict[RoomStatus, frozenset[RoomStatus]] = {
    RoomStatus.AVAILABLE: frozenset({RoomStatus.MAINTENANCE}),
    RoomStatus.DIRTY: frozenset({RoomStatus.AVAILABLE, RoomStatus.MAINTENANCE}),
    RoomStatus.MAINTENANCE: frozenset({RoomStatus.AVAILABLE}),
    RoomStatus.OCCUPIED: frozenset(),
}
