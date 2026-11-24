"""领域枚举定义，对应 UML 类图与状态图中的所有枚举类型。"""

from __future__ import annotations

from enum import Enum


class AccountStatus(str, Enum):
    """账号状态（AccountStatus）。"""

    ACTIVE = "启用"
    DISABLED = "禁用"


class StaffRole(str, Enum):
    """酒店工作人员角色（StaffRole）。"""

    MANAGER = "店长"
    RECEPTIONIST = "前台"


class HotelStatus(str, Enum):
    """酒店状态（HotelStatus）。"""

    PENDING_REVIEW = "待审核"
    OPEN = "营业中"
    TEMPORARILY_CLOSED = "临时停业"
    TAKEN_DOWN = "已下架"


class RoomStatus(str, Enum):
    """物理房间状态（RoomStatus）。"""

    AVAILABLE = "空闲"
    OCCUPIED = "已入住"
    DIRTY = "待清扫"
    MAINTENANCE = "维修中"


class OrderStatus(str, Enum):
    """订单状态（OrderStatus）。"""

    PENDING = "待确认"
    CONFIRMED = "已确认"
    REJECTED = "已拒绝"
    CANCELLED = "已取消"
    CHECKED_IN = "已入住"
    COMPLETED = "已完成"
    NO_SHOW = "未入住"


class ReviewStatus(str, Enum):
    """修改申请审核结果（ReviewStatus）。"""

    PENDING = "待审核"
    APPROVED = "通过"
    REJECTED = "驳回"


# 订单状态机允许的迁移集合（对应 UML 状态图-订单 与 REQ-018）
ALLOWED_ORDER_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING: frozenset(
        {OrderStatus.CONFIRMED, OrderStatus.REJECTED, OrderStatus.CANCELLED}
    ),
    OrderStatus.CONFIRMED: frozenset(
        {OrderStatus.CANCELLED, OrderStatus.CHECKED_IN, OrderStatus.NO_SHOW}
    ),
    OrderStatus.CHECKED_IN: frozenset({OrderStatus.COMPLETED}),
    OrderStatus.REJECTED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.COMPLETED: frozenset(),
    OrderStatus.NO_SHOW: frozenset(),
}

TERMINAL_ORDER_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.REJECTED,
        OrderStatus.CANCELLED,
        OrderStatus.COMPLETED,
        OrderStatus.NO_SHOW,
    }
)

# 房间允许工作人员手动执行的状态迁移（对应 UML 状态图-房间 与 REQ-016）
MANUAL_ROOM_TRANSITIONS: dict[RoomStatus, frozenset[RoomStatus]] = {
    RoomStatus.AVAILABLE: frozenset({RoomStatus.MAINTENANCE}),
    RoomStatus.DIRTY: frozenset({RoomStatus.AVAILABLE, RoomStatus.MAINTENANCE}),
    RoomStatus.MAINTENANCE: frozenset({RoomStatus.AVAILABLE}),
    RoomStatus.OCCUPIED: frozenset(),
}
