"""领域模型、账号安全、权限隔离与工作人员管理测试（REQ-001, 002, 025, 027）。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from hotel_booking.domain.enums import StaffRole
from hotel_booking.exceptions import AuthenticationError, AuthorizationError, ConflictError
from hotel_booking.services import BookingApplication
from tests.conftest import FakeClock


def test_customer_register_and_password_not_plaintext(app: BookingApplication) -> None:
    c = app.auth_service.register_customer("13811112222", "王五", "Secret99")
    assert c.password_hash != "Secret99" and c.password_hash.startswith("pbkdf2_sha256$")
    assert c.verify_password("Secret99") and not c.verify_password("Wrong")
    with pytest.raises(ConflictError, match="已注册"):
        app.auth_service.register_customer("13811112222", "王五二号", "Secret99")


def test_login_lockout_five_failures_fifteen_minutes(app: BookingApplication, clock: FakeClock) -> None:
    app.auth_service.register_customer("13822223333", "赵六", "RightPass1")
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            app.auth_service.login("13822223333", "WrongPass")
    with pytest.raises(AuthenticationError, match="锁定"):
        app.auth_service.login("13822223333", "RightPass1")
    clock.advance(minutes=14)
    with pytest.raises(AuthenticationError, match="锁定"):
        app.auth_service.login("13822223333", "RightPass1")
    clock.advance(minutes=1)
    token, acc = app.auth_service.login("13822223333", "RightPass1")
    assert token and acc.username == "13822223333"


def test_staff_creation_notifies_admin_and_disable_blocks_login(env: dict[str, Any]) -> None:
    app: BookingApplication = env["app"]
    rec = app.auth_service.create_staff_account(
        env["manager"], hotel_id=env["hotel"].hotel_id, username="rec_new", name="周新前台",
        phone="13900010099", password="Password123", role=StaffRole.RECEPTIONIST,
    )
    assert any("周新前台" in m.content for m in app.message_service.list_my_messages(env["admin"]))
    assert rec.account_id is not None
    app.auth_service.set_account_status(env["admin"], rec.account_id, enabled=False)
    with pytest.raises(AuthenticationError, match="禁用"):
        app.auth_service.login("rec_new", "Password123")


def test_rbac_unauthorized_operations_blocked(env: dict[str, Any]) -> None:
    app, rt = env["app"], env["room_type"]
    d = date(2026, 11, 21)
    with pytest.raises(AuthorizationError):
        app.inventory_service.set_daily_inventory(env["receptionist"], rt.room_type_id, d, d, price=Decimal("450"))
    with pytest.raises(AuthorizationError):
        app.inventory_service.set_stop_sale(env["receptionist"], rt.room_type_id, d, d, is_stopped=True)
    with pytest.raises(AuthorizationError):
        app.hotel_service.set_temporary_closure(env["receptionist"], hotel_id=env["hotel"].hotel_id, start_date=d, end_date=d, reason="越权")
    with pytest.raises(AuthorizationError):
        env["book"](d, date(2026, 11, 22), actor=env["admin"])
    with pytest.raises(AuthorizationError):
        app.inventory_service.set_daily_inventory(env["admin"], rt.room_type_id, d, d, price=Decimal("100"))

    ono = env["book"](date(2026, 11, 22), date(2026, 11, 23))["order"]["order_no"]
    with pytest.raises(AuthorizationError):
        app.booking_service.get_order_detail(env["customer2"], ono)

    h2 = app.hotel_service.apply_for_onboarding(name="二号酒店", city="北京", address="朝阳 1 号", star_rating=4, contact_name="刘", contact_phone="13900090001")
    assert h2.hotel_id is not None
    app.hotel_service.review_onboarding(env["admin"], h2.hotel_id, approved=True)
    with pytest.raises(AuthorizationError):
        app.auth_service.create_staff_account(
            env["manager"], hotel_id=h2.hotel_id, username="cross", name="跨店", phone="13900090009",
            password="Password123", role=StaffRole.RECEPTIONIST,
        )
