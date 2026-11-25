"""酒店入驻、库存价格、停售、修改申请与房间维修测试（REQ-003 ~ 007, 016）。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from hotel_booking.domain.enums import HotelStatus, ReviewStatus, RoomStatus
from hotel_booking.exceptions import AuthorizationError, InvalidStateTransitionError, ValidationError
from hotel_booking.services import BookingApplication


def test_hotel_onboarding_takedown_and_restore(env: dict[str, Any]) -> None:
    app, admin = env["app"], env["admin"]
    h = app.hotel_service.apply_for_onboarding(
        name="金陵新店", city="南京", address="鼓楼 10 号", star_rating=4, contact_name="孙", contact_phone="13912345678"
    )
    assert h.status == HotelStatus.PENDING_REVIEW and h.hotel_id is not None
    with pytest.raises(ValidationError, match="原因"):
        app.hotel_service.review_onboarding(admin, h.hotel_id, approved=False, reject_reason=" ")
    assert app.hotel_service.review_onboarding(admin, h.hotel_id, approved=False, reject_reason="资料不全")["hotel"]["status"] == HotelStatus.TAKEN_DOWN.value

    hid = env["hotel"].hotel_id
    app.hotel_service.takedown_hotel(admin, hid, "违规整改")
    assert app.booking_service.search_available_room_types(city="上海", check_in_date=date(2026, 11, 21), check_out_date=date(2026, 11, 22))["results"] == []
    with pytest.raises(AuthorizationError):
        app.hotel_service.restore_hotel(env["manager"], hid)
    assert app.hotel_service.restore_hotel(admin, hid).status == HotelStatus.OPEN


def test_inventory_bounds_and_price_snapshot(env: dict[str, Any]) -> None:
    app, mgr, rt = env["app"], env["manager"], env["room_type"]
    d = date(2026, 11, 22)
    ono = env["book"](d, date(2026, 11, 23), count=3)["order"]["order_no"]

    with pytest.raises(ValidationError, match="房间总数"):
        app.inventory_service.set_daily_inventory(mgr, rt.room_type_id, d, d, available_count=6)
    with pytest.raises(ValidationError, match="已售"):
        app.inventory_service.set_daily_inventory(mgr, rt.room_type_id, d, d, available_count=2)
    app.inventory_service.set_daily_inventory(mgr, rt.room_type_id, d, d, available_count=4, price=Decimal("650.00"))

    assert app.booking_service.get_order_detail(env["customer"], ono)["nights"][0]["unit_price"] == "500.00"
    assert env["book"](d, date(2026, 11, 23), actor=env["customer2"])["order"]["total_amount"] == "650.00"


def test_stop_sale_keeps_existing_order_and_blocks_rebooking(env: dict[str, Any]) -> None:
    app, rt = env["app"], env["room_type"]
    d1, d2 = date(2026, 11, 24), date(2026, 11, 25)
    ono = env["book"](d1, d2)["order"]["order_no"]
    app.inventory_service.set_stop_sale(env["manager"], rt.room_type_id, d1, d1, is_stopped=True)
    assert app.booking_service.search_available_room_types(city="上海", check_in_date=d1, check_out_date=d2)["results"] == []
    app.booking_service.cancel_order(env["customer"], ono)
    assert app.booking_service.search_available_room_types(city="上海", check_in_date=d1, check_out_date=d2)["results"] == []


def test_receptionist_modify_request_workflow(env: dict[str, Any]) -> None:
    app, mgr, rec, rt = env["app"], env["manager"], env["receptionist"], env["room_type"]
    d = date(2026, 11, 26)
    r1 = app.inventory_service.submit_modify_request(rec, room_type_id=rt.room_type_id, request_type="PRICE", target_start_date=d, target_end_date=d, proposed_price=Decimal("580.00"), content="展会调价")
    assert r1.request_id is not None
    assert app.inventory_service.review_modify_request(mgr, r1.request_id, approved=True, comment="同意").review_status == ReviewStatus.APPROVED
    assert app.inventory_repo.get_by_date(rt.room_type_id, d).price == Decimal("580.00")

    r2 = app.inventory_service.submit_modify_request(rec, room_type_id=rt.room_type_id, request_type="PRICE", target_start_date=d, target_end_date=d, proposed_price=Decimal("300.00"), content="降价")
    assert r2.request_id is not None
    with pytest.raises(ValidationError, match="原因"):
        app.inventory_service.review_modify_request(mgr, r2.request_id, approved=False, comment="")
    assert app.inventory_service.review_modify_request(mgr, r2.request_id, approved=False, comment="不降价").review_status == ReviewStatus.REJECTED


def test_room_maintenance_inventory_sync_and_occupied_protection(env: dict[str, Any]) -> None:
    app, rec, rt, rooms = env["app"], env["receptionist"], env["room_type"], env["rooms"]
    today, day2, day3 = env["clock"]().date(), date(2026, 11, 21), date(2026, 11, 22)
    env["book"](day2, day3, count=5)

    res = app.stay_service.update_room_status(rec, rooms[0].room_id, RoomStatus.MAINTENANCE, maintenance_end_date=day3)
    assert today.isoformat() in res["deducted_dates"] and day3.isoformat() in res["deducted_dates"]
    assert day2.isoformat() in res["insufficient_dates"]
    assert any("维修库存不足预警" in m.title for m in app.message_service.list_my_messages(env["manager"]))

    restored = app.stay_service.update_room_status(rec, rooms[0].room_id, RoomStatus.AVAILABLE)
    assert day3.isoformat() in restored["restored_dates"]
    assert app.inventory_repo.get_by_date(rt.room_type_id, day3).available_count == 5

    ono = env["book"](today, day2, actor=env["customer2"])["order"]["order_no"]
    app.booking_service.confirm_order(rec, ono)
    app.stay_service.check_in(rec, ono, ["802"])
    with pytest.raises(InvalidStateTransitionError, match="已入住"):
        app.stay_service.update_room_status(rec, rooms[1].room_id, RoomStatus.AVAILABLE)
