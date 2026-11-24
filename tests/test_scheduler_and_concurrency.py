"""定时任务调度器（超时/未入住/停业自动取消）与高并发防超卖测试（REQ-013, 017, 024）。"""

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


def test_scheduler_30min_timeout_and_next_day_noshow(
    env: dict[str, Any], clock: FakeClock
) -> None:
    """UC31 & UC32：30 分钟超时自动取消释放库存；入住日次日 12:00 标记未入住并释放后续晚库存。"""
    app: BookingApplication = env["app"]
    receptionist = env["receptionist"]
    customer = env["customer"]
    customer2 = env["customer2"]
    rt = env["room_type"]

    # 1. 待确认订单，30 分钟不处理 -> 自动取消并释放库存
    res_p = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 22),
        check_out_date=date(2026, 11, 24),
        room_count=2,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )
    pending_no = res_p["order"]["order_no"]

    # 2. 已确认连住 3 晚订单（11/21, 11/22, 11/23），一直未办理入住
    res_c = app.booking_service.create_order(
        customer2,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 21),
        check_out_date=date(2026, 11, 24),
        room_count=1,
        adults_per_room=2,
        guest_name="李小红",
        guest_phone="13800138001",
    )
    confirmed_no = res_c["order"]["order_no"]
    app.booking_service.confirm_order(receptionist, confirmed_no)

    # 推进 31 分钟执行扫描 -> pending_no 自动取消
    clock.advance(minutes=31)
    scan1 = app.scheduler.run_all_once()
    assert pending_no in scan1["timeout_cancelled"]
    p_after = app.order_repo.get_by_order_no(pending_no)
    assert p_after is not None and p_after.status == OrderStatus.CANCELLED
    # 11/22 仅剩 confirmed_no 占用的 1 间
    inv22 = app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 22))
    assert inv22 is not None and inv22.sold_count == 1

    # 推进至入住日次日 12:00（11/22 12:00）-> confirmed_no 标记未入住并释放 11/22、11/23 库存
    clock.set(datetime(2026, 11, 22, 12, 0, 0, tzinfo=BEIJING_TZ))
    scan2 = app.scheduler.run_all_once()
    assert confirmed_no in scan2["no_show_marked"]
    c_after = app.order_repo.get_by_order_no(confirmed_no)
    assert c_after is not None and c_after.status == OrderStatus.NO_SHOW
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 22)).sold_count == 0
    assert app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 23)).sold_count == 0


def test_temporary_closure_immediate_and_overdue_auto_cancel(
    env: dict[str, Any], clock: FakeClock
) -> None:
    """REQ-017：停业隐藏房型、已超期订单立即取消、未超期订单到期后由调度器自动取消并通知三方。"""
    app: BookingApplication = env["app"]
    admin = env["admin"]
    manager = env["manager"]
    customer = env["customer"]
    customer2 = env["customer2"]
    hotel = env["hotel"]
    rt = env["room_type"]

    # 订单 A：11/26 入住（72小时与11/25 18:00中较早者为 11/23 10:00）
    o_future = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 26),
        check_out_date=date(2026, 11, 27),
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )["order"]["order_no"]
    app.booking_service.confirm_order(manager, o_future)

    # 订单 B：11/21 入住（此时 11/20 19:00 已过 11/20 18:00 截止线，设停业时应立即自动取消）
    o_urgent = app.booking_service.create_order(
        customer2,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 21),
        check_out_date=date(2026, 11, 22),
        room_count=1,
        adults_per_room=2,
        guest_name="李小红",
        guest_phone="13800138001",
    )["order"]["order_no"]
    app.booking_service.confirm_order(manager, o_urgent)

    clock.set(datetime(2026, 11, 20, 19, 0, 0, tzinfo=BEIJING_TZ))
    closure_res = app.hotel_service.set_temporary_closure(
        manager,
        hotel_id=hotel.hotel_id,
        start_date=date(2026, 11, 21),
        end_date=date(2026, 11, 27),
        reason="管网升级改造",
    )
    # 订单 B 立即自动取消，订单 A 留在待处理列表
    auto_nos = [item["order_no"] for item in closure_res["auto_cancelled_orders"]]
    pending_nos = [item["order"]["order_no"] for item in closure_res["affected_orders"]]
    assert o_urgent in auto_nos
    assert o_future in pending_nos

    # 停业期间查不到该酒店
    search_res = app.booking_service.search_available_room_types(
        city="上海", check_in_date=date(2026, 11, 23), check_out_date=date(2026, 11, 24)
    )
    assert search_res["results"] == []

    # 推进超过 72 小时后，调度器自动取消订单 A 并通知三方
    clock.advance(hours=73)
    scan_res = app.scheduler.run_all_once()
    assert o_future in scan_res["closure_auto_cancelled"]
    assert any(o_future in m.content for m in app.message_service.list_my_messages(customer))
    assert any(o_future in m.content for m in app.message_service.list_my_messages(manager))
    assert any(o_future in m.content for m in app.message_service.list_my_messages(admin))

    # 停业期结束后（11/28），酒店自动恢复营业中并可重新查询
    clock.set(datetime(2026, 11, 28, 10, 0, 0, tzinfo=BEIJING_TZ))
    app.scheduler.run_all_once()
    refreshed_hotel = app.hotel_repo.get_hotel(hotel.hotel_id)
    assert refreshed_hotel is not None and refreshed_hotel.status == HotelStatus.OPEN


def test_concurrent_20_requests_for_last_room_no_oversell(tmp_path: Path) -> None:
    """REQ-024：某房型某日仅剩 1 间，20 个并发线程同时预订，有且仅有 1 个成功，零超卖。"""
    db_file = tmp_path / "concurrency_test.db"
    fixed_clock = FakeClock(datetime(2026, 11, 20, 10, 0, 0, tzinfo=BEIJING_TZ))
    app = BookingApplication(db_file, now_provider=fixed_clock)
    try:
        admin = app.account_repo.create(
            PlatformAdmin(
                account_id=None,
                username="admin",
                password_hash=hash_password("Admin@123"),
                status=AccountStatus.ACTIVE,
                created_at=fixed_clock(),
            )
        )
        hotel = app.hotel_service.apply_for_onboarding(
            name="并发测试酒店",
            city="上海",
            address="浦东新区 88 号",
            star_rating=5,
            contact_name="测试店长",
            contact_phone="13988880001",
        )
        assert hotel.hotel_id is not None
        rev = app.hotel_service.review_onboarding(
            admin, hotel.hotel_id, approved=True, manager_username="cmgr", manager_password="Password123"
        )
        manager = app.account_repo.get_by_id(rev["manager_account"]["account_id"])
        assert manager is not None
        rt, _ = app.hotel_service.create_room_type(
            manager,
            hotel_id=hotel.hotel_id,
            name="最后一间房",
            bed_type="大床",
            max_occupancy=2,
            total_rooms=1,
            base_price=Decimal("499.00"),
            room_numbers=["101"],
        )
        customers = [
            app.auth_service.register_customer(f"1380000{i:04d}", f"顾客{i}", "Guest@123")
            for i in range(20)
        ]

        def attempt_book(idx: int) -> str:
            try:
                res = app.booking_service.create_order(
                    customers[idx],
                    room_type_id=rt.room_type_id,
                    check_in_date=date(2026, 11, 21),
                    check_out_date=date(2026, 11, 23),
                    room_count=1,
                    adults_per_room=2,
                    guest_name=f"顾客{idx}",
                    guest_phone=f"1380000{idx:04d}",
                )
                return f"OK:{res['order']['order_no']}"
            except InsufficientInventoryError:
                return "NO_STOCK"

        with ThreadPoolExecutor(max_workers=20) as pool:
            outcomes = list(pool.map(attempt_book, range(20)))

        successes = [item for item in outcomes if item.startswith("OK:")]
        failures = [item for item in outcomes if item == "NO_STOCK"]
        assert len(successes) == 1
        assert len(failures) == 19

        # 校验数据库最终一致性：每晚剩余库存均为 0，总有效订单为 1
        inv1 = app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 21))
        inv2 = app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 22))
        assert inv1 is not None and inv1.remaining() == 0 and inv1.sold_count == 1
        assert inv2 is not None and inv2.remaining() == 0 and inv2.sold_count == 1
        assert len(app.order_repo.list_orders(hotel_id=hotel.hotel_id)) == 1
    finally:
        app.close()
