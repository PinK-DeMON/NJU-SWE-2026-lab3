"""领域模型包与通用序列化工具（对应实验二 UML 类图）。"""

from __future__ import annotations

from dataclasses import fields as dc_fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from hotel_booking.config import format_dt


def serialize_value(val: Any) -> Any:
    """将领域字段统一转换为 JSON 安全值。"""
    if isinstance(val, Enum):
        return val.value
    if isinstance(val, datetime):
        return format_dt(val)
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, list):
        return [serialize_value(x) for x in val]
    if is_dataclass(val):
        return val.to_dict() if hasattr(val, "to_dict") else model_to_dict(val)
    return val


def model_to_dict(obj: Any, *, exclude: set[str] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """将领域 dataclass 序列化为字典，自动处理枚举、日期、金额与嵌套对象。"""
    skip = exclude or set()
    data = {f.name: serialize_value(getattr(obj, f.name)) for f in dc_fields(obj) if f.name not in skip}
    if extra:
        data.update(extra)
    return data


from hotel_booking.domain.account import (  # noqa: E402
    Account, Customer, Manager, PlatformAdmin, Receptionist, Staff, hash_password, verify_password_hash,
)
from hotel_booking.domain.audit import Message, OperationLog  # noqa: E402
from hotel_booking.domain.enums import (  # noqa: E402
    AccountStatus, HotelStatus, OrderStatus, ReviewStatus, RoomStatus, StaffRole,
)
from hotel_booking.domain.hotel import ClosureRecord, DailyInventory, Hotel, Room, RoomType  # noqa: E402
from hotel_booking.domain.order import ModifyRequest, Order, OrderNight  # noqa: E402

__all__ = [
    "Account", "AccountStatus", "ClosureRecord", "Customer", "DailyInventory", "Hotel", "HotelStatus",
    "Manager", "Message", "ModifyRequest", "OperationLog", "Order", "OrderNight", "OrderStatus",
    "PlatformAdmin", "Receptionist", "ReviewStatus", "Room", "RoomStatus", "RoomType", "Staff",
    "StaffRole", "hash_password", "model_to_dict", "verify_password_hash",
]
