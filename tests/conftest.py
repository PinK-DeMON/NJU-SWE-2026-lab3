"""Pytest 共享夹具：可控北京时间时钟、隔离数据库实例与标准角色场景。"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from hotel_booking.config import BEIJING_TZ
from hotel_booking.domain.account import PlatformAdmin, hash_password
from hotel_booking.domain.enums import AccountStatus, StaffRole
from hotel_booking.services import BookingApplication


class FakeClock:
    """可控北京时间时钟，用于确定性测试超时、18:00 截止与 15 分钟锁定。"""

    def __init__(self, initial: datetime) -> None:
        self._current = initial

    def __call__(self) -> datetime:
        return self._current

    def advance(self, **kwargs: float) -> datetime:
        self._current = self._current + timedelta(**kwargs)
        return self._current

    def set(self, target: datetime) -> None:
        self._current = target


@pytest.fixture
def clock() -> FakeClock:
    """固定在 2026-11-20 10:00:00 +08:00 的可控时钟。"""
    return FakeClock(datetime(2026, 11, 20, 10, 0, 0, tzinfo=BEIJING_TZ))


@pytest.fixture
def app(clock: FakeClock) -> BookingApplication:
    """基于内存 SQLite 的干净应用实例。"""
    application = BookingApplication(":memory:", now_provider=clock)
    yield application
    application.close()


@pytest.fixture
def env(app: BookingApplication, clock: FakeClock) -> dict[str, Any]:
    """预置管理员、一家营业酒店、店长、前台、一个房型（5间房）与两名顾客。"""
    admin = app.account_repo.create(
        PlatformAdmin(
            account_id=None,
            username="admin",
            password_hash=hash_password("Admin@123"),
            status=AccountStatus.ACTIVE,
            created_at=clock(),
            name="平台管理员",
        )
    )
    hotel = app.hotel_service.apply_for_onboarding(
        name="测试云栖酒店",
        city="上海",
        address="上海市黄浦区南京东路 1 号",
        star_rating=5,
        contact_name="陈店长",
        contact_phone="13900010001",
        description="测试酒店",
    )
    assert hotel.hotel_id is not None
    review_res = app.hotel_service.review_onboarding(
        admin,
        hotel.hotel_id,
        approved=True,
        manager_username="mgr1",
        manager_password="Password123",
    )
    manager = app.account_repo.get_by_id(review_res["manager_account"]["account_id"])
    assert manager is not None
    receptionist = app.auth_service.create_staff_account(
        manager,
        hotel_id=hotel.hotel_id,
        username="rec1",
        name="林前台",
        phone="13900010002",
        password="Password123",
        role=StaffRole.RECEPTIONIST,
    )
    room_type, rooms = app.hotel_service.create_room_type(
        manager,
        hotel_id=hotel.hotel_id,
        name="豪华大床房",
        bed_type="大床",
        max_occupancy=2,
        total_rooms=5,
        base_price=Decimal("500.00"),
        area_sqm=40,
        breakfast_included=True,
        room_numbers=["801", "802", "803", "804", "805"],
    )
    customer = app.auth_service.register_customer("13800138000", "张小明", "Guest@123")
    customer2 = app.auth_service.register_customer("13800138001", "李小红", "Guest@123")

    return {
        "app": app,
        "clock": clock,
        "admin": admin,
        "hotel": hotel,
        "manager": manager,
        "receptionist": receptionist,
        "room_type": room_type,
        "rooms": rooms,
        "customer": customer,
        "customer2": customer2,
    }
