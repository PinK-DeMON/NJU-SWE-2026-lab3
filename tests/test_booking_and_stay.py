"""查询、预订、修改、取消、入住退房、脱敏与审计日志测试（REQ-008~015, 018, 020, 026）。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import sqlite3
from typing import Any

import pytest

from hotel_booking.config import BEIJING_TZ
from hotel_booking.domain.enums import OrderStatus, RoomStatus
from hotel_booking.exceptions import (
    AuthorizationError, InsufficientInventoryError, InvalidStateTransitionError, ValidationError,
)
from hotel_booking.services import BookingApplication
from tests.conftest import FakeClock


def test_search_child_rule_price_range_and_empty_result(env: dict[str, Any]) -> None:
    app = env["app"]
    d1, d2 = date(2026, 11, 21), date(2026, 11, 23)
    assert len(app.booking_service.search_available_room_types(city="上海", check_in_date=d1, check_out_date=d2, adults_per_room=2, children_per_room=1)["results"]) == 1
    over = app.booking_service.search_available_room_types(city="上海", check_in_date=d1, check_out_date=d2, adults_per_room=2, children_per_room=2)
    assert over["results"] == [] and over["message"] == "没有符合条件的房间" and over["query"]["city"] == "上海"
    with pytest.raises(ValidationError, match="90"):
        app.booking_service.search_available_room_types(city="上海", check_in_date=date(2027, 3, 1), check_out_date=date(2027, 3, 2))
    with pytest.raises(ValidationError, match="30"):
        app.booking_service.search_available_room_types(city="上海", check_in_date=d1, check_out_date=date(2026, 12, 23))


def test_atomic_multi_night_booking_idempotency_and_duplicate_warning(env: dict[str, Any]) -> None:
    app, mgr, rt = env["app"], env["manager"], env["room_type"]
    app.inventory_service.set_daily_inventory(mgr, rt.room_type_id, date(2026, 11, 22), date(2026, 11, 22), available_count=0)
    with pytest.raises(InsufficientInventoryError):
        env["book"](date(2026, 11, 21), date(2026, 11, 24))
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 21)).sold_count == 0
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 23)).sold_count == 0

    app.inventory_service.set_daily_inventory(mgr, rt.room_type_id, date(2026, 11, 22), date(2026, 11, 22), available_count=5)
    first = env["book"](date(2026, 11, 21), date(2026, 11, 23), idem="idem-001")
    replay = env["book"](date(2026, 11, 21), date(2026, 11, 23), idem="idem-001")
    assert replay["idempotent_replay"] and replay["order"]["order_no"] == first["order"]["order_no"]
    assert env["book"](date(2026, 11, 21), date(2026, 11, 23))["duplicate_warning"] is True
    assert env["book"](date(2026, 11, 21), date(2026, 11, 23), confirm_dup=True)["order"]["order_no"] != first["order"]["order_no"]


def test_order_modify_cancel_1800_rule_and_state_guard(env: dict[str, Any], clock: FakeClock) -> None:
    app, mgr, rec, cust, rt = env["app"], env["manager"], env["receptionist"], env["customer"], env["room_type"]
    ono = env["book"](date(2026, 11, 25), date(2026, 11, 27))["order"]["order_no"]
    app.booking_service.confirm_order(rec, ono)
    app.inventory_service.set_daily_inventory(mgr, rt.room_type_id, date(2026, 11, 26), date(2026, 11, 27), price=Decimal("680.00"))
    mod = app.booking_service.modify_order(cust, ono, new_check_in_date=date(2026, 11, 26), new_check_out_date=date(2026, 11, 28))
    pm = {n.stay_date: n.unit_price for n in mod.nights}
    assert mod.status == OrderStatus.CONFIRMED and pm[date(2026, 11, 26)] == Decimal("500.00") and pm[date(2026, 11, 27)] == Decimal("680.00")
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 25)).sold_count == 0

    clock.set(datetime(2026, 11, 25, 18, 0, 0, tzinfo=BEIJING_TZ))
    with pytest.raises(AuthorizationError, match="18:00"):
        app.booking_service.cancel_order(cust, ono)
    with pytest.raises(ValidationError, match="18:00"):
        app.booking_service.modify_order(cust, ono, new_guest_name="改名")
    with pytest.raises(ValidationError, match="原因"):
        app.booking_service.cancel_order(rec, ono, reason="")
    assert app.booking_service.cancel_order(rec, ono, reason="电话取消").status == OrderStatus.CANCELLED
    with pytest.raises(InvalidStateTransitionError, match="订单已取消，无法确认"):
        app.booking_service.confirm_order(rec, ono)


def test_checkin_early_checkout_phone_masking_and_immutable_logs(env: dict[str, Any], clock: FakeClock) -> None:
    app, rec, rt = env["app"], env["receptionist"], env["room_type"]
    ono = env["book"](date(2026, 11, 21), date(2026, 11, 24))["order"]["order_no"]
    app.booking_service.confirm_order(rec, ono)
    assert app.booking_service.list_orders(rec)[0]["guest_phone"] == "138****8000"
    assert app.booking_service.get_order_detail(rec, ono)["guest_phone"] == "13800138000"

    with pytest.raises(ValidationError, match="入住日之前"):
        app.stay_service.check_in(rec, ono, ["801"])
    clock.set(datetime(2026, 11, 21, 14, 0, 0, tzinfo=BEIJING_TZ))
    assert app.stay_service.check_in(rec, ono, ["801"]).status == OrderStatus.CHECKED_IN
    assert app.hotel_repo.get_room_by_number(env["hotel"].hotel_id, "801").status == RoomStatus.OCCUPIED
    with pytest.raises(InvalidStateTransitionError, match="订单已入住，无法取消"):
        app.booking_service.cancel_order(rec, ono, reason="尝试")

    clock.set(datetime(2026, 11, 23, 11, 0, 0, tzinfo=BEIJING_TZ))
    co = app.stay_service.check_out(rec, ono)
    assert co["order"]["status"] == OrderStatus.COMPLETED.value and co["released_dates"] == ["2026-11-23"]
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 23)).sold_count == 0
    assert app.hotel_repo.get_room_by_number(env["hotel"].hotel_id, "801").status == RoomStatus.DIRTY

    assert len(app.audit_service.list_logs(env["admin"])) > 0
    with pytest.raises(sqlite3.IntegrityError, match="不可修改"):
        app.db.get_connection().execute("UPDATE operation_logs SET after_value='x'")
    with pytest.raises(sqlite3.IntegrityError, match="不可删除"):
        app.db.get_connection().execute("DELETE FROM operation_logs")
