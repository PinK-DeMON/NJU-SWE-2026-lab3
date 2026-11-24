"""领域模型、账号安全、权限隔离与工作人员管理单元测试（REQ-001, 002, 025, 027）。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from hotel_booking.domain.enums import StaffRole
from hotel_booking.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
)
from hotel_booking.services import BookingApplication
from tests.conftest import FakeClock


def test_customer_register_and_password_not_plaintext(
    app: BookingApplication,
) -> None:
    """REQ-025 & REQ-027：顾客注册、重复手机号拦截以及密码哈希存储。"""
    customer = app.auth_service.register_customer("13811112222", "王五", "Secret99")
    assert customer.account_id is not None
    assert customer.password_hash != "Secret99"
    assert customer.password_hash.startswith("pbkdf2_sha256$")
    assert customer.verify_password("Secret99") is True
    assert customer.verify_password("WrongPass") is False

    with pytest.raises(ConflictError, match="已注册"):
        app.auth_service.register_customer("13811112222", "王五二号", "Secret99")


def test_login_lockout_five_failures_fifteen_minutes(
    app: BookingApplication, clock: FakeClock
) -> None:
    """REQ-025：连续登录失败 5 次锁定 15 分钟，锁定期内正确密码也拒绝，期满恢复。"""
    app.auth_service.register_customer("13822223333", "赵六", "RightPass1")

    for _ in range(5):
        with pytest.raises(AuthenticationError):
            app.auth_service.login("13822223333", "WrongPass")

    # 锁定期间即使用正确密码也拒绝
    with pytest.raises(AuthenticationError, match="锁定"):
        app.auth_service.login("13822223333", "RightPass1")

    # 推进 14 分钟仍在锁定中
    clock.advance(minutes=14)
    with pytest.raises(AuthenticationError, match="锁定"):
        app.auth_service.login("13822223333", "RightPass1")

    # 推进至满 15 分钟后恢复正常登录
    clock.advance(minutes=1)
    token, acc = app.auth_service.login("13822223333", "RightPass1")
    assert token
    assert acc.username == "13822223333"


def test_staff_creation_notifies_admin_and_disable_blocks_login(
    env: dict[str, Any],
) -> None:
    """REQ-002：店长新增工作人员自动通知平台管理员；管理员禁用后无法登录。"""
    app: BookingApplication = env["app"]
    admin = env["admin"]
    manager = env["manager"]
    hotel = env["hotel"]

    new_rec = app.auth_service.create_staff_account(
        manager,
        hotel_id=hotel.hotel_id,
        username="rec_new",
        name="周新前台",
        phone="13900010099",
        password="Password123",
        role=StaffRole.RECEPTIONIST,
    )
    assert new_rec.hotel_id == hotel.hotel_id

    admin_msgs = app.message_service.list_my_messages(admin)
    assert any("周新前台" in m.content and "前台" in m.content for m in admin_msgs)

    # 禁用账号后无法登录
    assert new_rec.account_id is not None
    app.auth_service.set_account_status(admin, new_rec.account_id, enabled=False)
    with pytest.raises(AuthenticationError, match="禁用"):
        app.auth_service.login("rec_new", "Password123")


def test_rbac_unauthorized_operations_blocked(env: dict[str, Any]) -> None:
    """REQ-001：验证越权操作（前台直接改价、管理员代客下单、顾客看他人订单、跨酒店操作）。"""
    app: BookingApplication = env["app"]
    admin = env["admin"]
    manager = env["manager"]
    receptionist = env["receptionist"]
    room_type = env["room_type"]
    customer = env["customer"]
    customer2 = env["customer2"]

    # 1. 前台不能直接改库存/价格、不能设停售、不能设停业
    with pytest.raises(AuthorizationError):
        app.inventory_service.set_daily_inventory(
            receptionist,
            room_type.room_type_id,
            date(2026, 11, 21),
            date(2026, 11, 21),
            price=Decimal("450.00"),
        )
    with pytest.raises(AuthorizationError):
        app.inventory_service.set_stop_sale(
            receptionist,
            room_type.room_type_id,
            date(2026, 11, 21),
            date(2026, 11, 21),
            is_stopped=True,
        )
    with pytest.raises(AuthorizationError):
        app.hotel_service.set_temporary_closure(
            receptionist,
            hotel_id=env["hotel"].hotel_id,
            start_date=date(2026, 11, 25),
            end_date=date(2026, 11, 26),
            reason="无权操作",
        )

    # 2. 平台管理员不能代顾客下单、不能改酒店价格库存
    with pytest.raises(AuthorizationError):
        app.booking_service.create_order(
            admin,
            room_type_id=room_type.room_type_id,
            check_in_date=date(2026, 11, 21),
            check_out_date=date(2026, 11, 22),
            room_count=1,
            adults_per_room=2,
            guest_name="测试",
            guest_phone="13800138000",
        )
    with pytest.raises(AuthorizationError):
        app.inventory_service.set_daily_inventory(
            admin,
            room_type.room_type_id,
            date(2026, 11, 21),
            date(2026, 11, 21),
            price=Decimal("100.00"),
        )

    # 3. 顾客不能访问他人订单
    created = app.booking_service.create_order(
        customer,
        room_type_id=room_type.room_type_id,
        check_in_date=date(2026, 11, 22),
        check_out_date=date(2026, 11, 23),
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )
    order_no = created["order"]["order_no"]
    with pytest.raises(AuthorizationError):
        app.booking_service.get_order_detail(customer2, order_no)

    # 4. 店长不能为其他酒店创建员工
    hotel2 = app.hotel_service.apply_for_onboarding(
        name="二号酒店",
        city="北京",
        address="北京市朝阳区 1 号",
        star_rating=4,
        contact_name="刘总",
        contact_phone="13900090001",
    )
    assert hotel2.hotel_id is not None
    app.hotel_service.review_onboarding(admin, hotel2.hotel_id, approved=True)
    with pytest.raises(AuthorizationError):
        app.auth_service.create_staff_account(
            manager,
            hotel_id=hotel2.hotel_id,
            username="cross_staff",
            name="跨店员",
            phone="13900090009",
            password="Password123",
            role=StaffRole.RECEPTIONIST,
        )
