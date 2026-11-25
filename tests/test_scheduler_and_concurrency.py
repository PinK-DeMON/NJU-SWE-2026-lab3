"""定时任务调度器与 20 线程并发防超卖测试（REQ-013, 017, 024）。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from hotel_booking.config import BEIJING_TZ
from hotel_booking.domain.account import PlatformAdmin, hash_password
from hotel_booking.domain.enums import AccountStatus, HotelStatus, OrderStatus
from hotel_booking.exceptions import InsufficientInventoryError
from hotel_booking.services import BookingApplication
from tests.conftest import FakeClock


def test_scheduler_30min_timeout_and_next_day_noshow(env: dict[str, Any], clock: FakeClock) -> None:
    app, rt = env["app"], env["room_type"]
    p_no = env["book"](date(2026, 11, 22), date(2026, 11, 24), count=2)["order"]["order_no"]
    c_no = env["book"](date(2026, 11, 21), date(2026, 11, 24), actor=env["customer2"])["order"]["order_no"]
    app.booking_service.confirm_order(env["receptionist"], c_no)

    clock.advance(minutes=31)
    assert p_no in app.scheduler.run_all_once()["timeout_cancelled"]
    assert app.order_repo.get_by_order_no(p_no).status == OrderStatus.CANCELLED
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 22)).sold_count == 1

    clock.set(datetime(2026, 11, 22, 12, 0, 0, tzinfo=BEIJING_TZ))
    assert c_no in app.scheduler.run_all_once()["no_show_marked"]
    assert app.order_repo.get_by_order_no(c_no).status == OrderStatus.NO_SHOW
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 22)).sold_count == 0
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 23)).sold_count == 0


def test_temporary_closure_immediate_and_overdue_auto_cancel(env: dict[str, Any], clock: FakeClock) -> None:
    app, mgr, hid = env["app"], env["manager"], env["hotel"].hotel_id
    o_future = env["book"](date(2026, 11, 26), date(2026, 11, 27))["order"]["order_no"]
    o_urgent = env["book"](date(2026, 11, 21), date(2026, 11, 22), actor=env["customer2"])["order"]["order_no"]
    app.booking_service.confirm_order(mgr, o_future)
    app.booking_service.confirm_order(mgr, o_urgent)

    clock.set(datetime(2026, 11, 20, 19, 0, 0, tzinfo=BEIJING_TZ))
    res = app.hotel_service.set_temporary_closure(mgr, hotel_id=hid, start_date=date(2026, 11, 21), end_date=date(2026, 11, 27), reason="管网改造")
    assert o_urgent in [o["order_no"] for o in res["auto_cancelled_orders"]]
    assert o_future in [o["order"]["order_no"] for o in res["affected_orders"]]
    assert app.booking_service.search_available_room_types(city="上海", check_in_date=date(2026, 11, 23), check_out_date=date(2026, 11, 24))["results"] == []

    clock.advance(hours=73)
    assert o_future in app.scheduler.run_all_once()["closure_auto_cancelled"]
    for who in (env["customer"], mgr, env["admin"]):
        assert any(o_future in m.content for m in app.message_service.list_my_messages(who))

    clock.set(datetime(2026, 11, 28, 10, 0, 0, tzinfo=BEIJING_TZ))
    app.scheduler.run_all_once()
    assert app.hotel_repo.get_hotel(hid).status == HotelStatus.OPEN


def test_concurrent_20_requests_for_last_room_no_oversell(tmp_path: Path) -> None:
    clk = FakeClock(datetime(2026, 11, 20, 10, 0, 0, tzinfo=BEIJING_TZ))
    app = BookingApplication(tmp_path / "concurrency.db", now_provider=clk)
    try:
        admin = app.account_repo.create(PlatformAdmin(None, "admin", hash_password("Admin@123"), AccountStatus.ACTIVE, created_at=clk()))
        h = app.hotel_service.apply_for_onboarding(name="并发酒店", city="上海", address="浦东 88 号", star_rating=5, contact_name="张", contact_phone="13988880001")
        assert h.hotel_id is not None
        rev = app.hotel_service.review_onboarding(admin, h.hotel_id, approved=True, manager_username="cmgr", manager_password="Password123")
        mgr = app.account_repo.get_by_id(rev["manager_account"]["account_id"])
        assert mgr is not None
        rt, _ = app.hotel_service.create_room_type(mgr, hotel_id=h.hotel_id, name="最后1间", bed_type="大床", max_occupancy=2, total_rooms=1, base_price=Decimal("499"), room_numbers=["101"])
        custs = [app.auth_service.register_customer(f"1380000{i:04d}", f"客{i}", "Guest@123") for i in range(20)]

        def attempt(i: int) -> str:
            try:
                app.booking_service.create_order(custs[i], room_type_id=rt.room_type_id, check_in_date=date(2026, 11, 21), check_out_date=date(2026, 11, 23), room_count=1, adults_per_room=2, guest_name=f"客{i}", guest_phone=f"1380000{i:04d}")
                return "OK"
            except InsufficientInventoryError:
                return "NO_STOCK"

        with ThreadPoolExecutor(max_workers=20) as pool:
            outcomes = list(pool.map(attempt, range(20)))
        assert outcomes.count("OK") == 1 and outcomes.count("NO_STOCK") == 19
        assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 21)).remaining() == 0
        assert len(app.order_repo.list_orders(hotel_id=h.hotel_id)) == 1
    finally:
        app.close()
