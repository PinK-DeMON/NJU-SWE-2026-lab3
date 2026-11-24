"""查询、预订、修改、取消、入住退房、脱敏与只读审计日志测试（REQ-008~015, 018, 020, 026）。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import sqlite3
from typing import Any

import pytest

from hotel_booking.config import BEIJING_TZ
from hotel_booking.domain.enums import OrderStatus, RoomStatus
from hotel_booking.exceptions import (
    AuthorizationError,
    InsufficientInventoryError,
    InvalidStateTransitionError,
    ValidationError,
)
from hotel_booking.services import BookingApplication
from tests.conftest import FakeClock


def test_search_child_rule_price_range_and_empty_result(env: dict[str, Any]) -> None:
    """REQ-008：首名12岁以下儿童不计入人数，第二名起计入；均价区间筛选与空结果提示。"""
    app: BookingApplication = env["app"]
    d1, d2 = date(2026, 11, 21), date(2026, 11, 23)

    # 最多住2人的房型：2成人+1儿童可查到，2成人+2儿童查不到
    res_ok = app.booking_service.search_available_room_types(
        city="上海", check_in_date=d1, check_out_date=d2, adults_per_room=2, children_per_room=1
    )
    assert len(res_ok["results"]) == 1

    res_over = app.booking_service.search_available_room_types(
        city="上海", check_in_date=d1, check_out_date=d2, adults_per_room=2, children_per_room=2
    )
    assert res_over["results"] == []
    assert res_over["message"] == "没有符合条件的房间"
    assert res_over["query"]["city"] == "上海"

    # 超过 90 天或连住超过 30 晚报错
    with pytest.raises(ValidationError, match="90"):
        app.booking_service.search_available_room_types(
            city="上海",
            check_in_date=date(2027, 3, 1),
            check_out_date=date(2027, 3, 2),
        )
    with pytest.raises(ValidationError, match="30"):
        app.booking_service.search_available_room_types(
            city="上海",
            check_in_date=date(2026, 11, 21),
            check_out_date=date(2026, 12, 23),
        )


def test_atomic_multi_night_booking_idempotency_and_duplicate_warning(
    env: dict[str, Any],
) -> None:
    """REQ-009：任一晚库存不足则整单回滚；幂等键防重复下单；同客重复单先警告。"""
    app: BookingApplication = env["app"]
    manager = env["manager"]
    customer = env["customer"]
    rt = env["room_type"]

    # 第 2 晚（11/22）设可售为 0
    app.inventory_service.set_daily_inventory(
        manager, rt.room_type_id, date(2026, 11, 22), date(2026, 11, 22), available_count=0
    )
    with pytest.raises(InsufficientInventoryError):
        app.booking_service.create_order(
            customer,
            room_type_id=rt.room_type_id,
            check_in_date=date(2026, 11, 21),
            check_out_date=date(2026, 11, 24),
            room_count=1,
            adults_per_room=2,
            guest_name="张小明",
            guest_phone="13800138000",
        )
    # 确认第 1 晚和第 3 晚均未被扣减
    inv1 = app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 21))
    inv3 = app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 23))
    assert inv1 is not None and inv1.sold_count == 0
    assert inv3 is not None and inv3.sold_count == 0

    # 恢复第 2 晚库存并测试幂等重发 + 同客重复预警
    app.inventory_service.set_daily_inventory(
        manager, rt.room_type_id, date(2026, 11, 22), date(2026, 11, 22), available_count=5
    )
    first = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 21),
        check_out_date=date(2026, 11, 23),
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
        idempotency_key="idem-req-001",
    )
    replay = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 21),
        check_out_date=date(2026, 11, 23),
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
        idempotency_key="idem-req-001",
    )
    assert replay["idempotent_replay"] is True
    assert replay["order"]["order_no"] == first["order"]["order_no"]

    # 同一顾客再次提交相同日期订单 -> 返回重复提示，确认后才生成第二笔
    warn = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 21),
        check_out_date=date(2026, 11, 23),
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )
    assert warn["duplicate_warning"] is True
    second = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 21),
        check_out_date=date(2026, 11, 23),
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
        confirm_duplicate=True,
    )
    assert second["order"]["order_no"] != first["order"]["order_no"]


def test_order_modify_cancel_1800_rule_and_state_guard(
    env: dict[str, Any], clock: FakeClock
) -> None:
    """REQ-010, 011, 012, 018：修改保留旧日价、18:00 取消边界、状态冲突拦截。"""
    app: BookingApplication = env["app"]
    manager = env["manager"]
    receptionist = env["receptionist"]
    customer = env["customer"]
    rt = env["room_type"]

    # 创建 11/25 ~ 11/27 订单并由前台确认
    res = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 25),
        check_out_date=date(2026, 11, 27),
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )
    order_no = res["order"]["order_no"]
    app.booking_service.confirm_order(receptionist, order_no)

    # 涨价 11/26 和 11/27 到 680 元，顾客修改为 11/26 ~ 11/28
    app.inventory_service.set_daily_inventory(
        manager,
        rt.room_type_id,
        date(2026, 11, 26),
        date(2026, 11, 27),
        price=Decimal("680.00"),
    )
    modified = app.booking_service.modify_order(
        customer,
        order_no,
        new_check_in_date=date(2026, 11, 26),
        new_check_out_date=date(2026, 11, 28),
    )
    # 订单状态保持已确认；11/26 保留原成交价 500，11/27 使用新价格 680；11/25 库存已释放
    assert modified.status == OrderStatus.CONFIRMED
    price_map = {n.stay_date: n.unit_price for n in modified.nights}
    assert price_map[date(2026, 11, 26)] == Decimal("500.00")
    assert price_map[date(2026, 11, 27)] == Decimal("680.00")
    inv_25 = app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 25))
    assert inv_25 is not None and inv_25.sold_count == 0

    # 时间推进到入住前一天（11/25）18:00：顾客不可取消或修改，只能酒店填原因取消
    clock.set(datetime(2026, 11, 25, 18, 0, 0, tzinfo=BEIJING_TZ))
    with pytest.raises(AuthorizationError, match="18:00"):
        app.booking_service.cancel_order(customer, order_no)
    with pytest.raises(ValidationError, match="18:00"):
        app.booking_service.modify_order(customer, order_no, new_guest_name="改名")
    with pytest.raises(ValidationError, match="原因"):
        app.booking_service.cancel_order(receptionist, order_no, reason="")

    cancelled = app.booking_service.cancel_order(
        receptionist, order_no, reason="顾客电话沟通取消"
    )
    assert cancelled.status == OrderStatus.CANCELLED

    # 状态机校验：对已取消订单再次执行确认，提示当前状态并拒绝
    with pytest.raises(InvalidStateTransitionError, match="订单已取消，无法确认"):
        app.booking_service.confirm_order(receptionist, order_no)


def test_checkin_early_checkout_phone_masking_and_immutable_logs(
    env: dict[str, Any], clock: FakeClock
) -> None:
    """REQ-014, 015, 020, 026：入住日校验、提前退房释库、脱敏与只读审计日志。"""
    app: BookingApplication = env["app"]
    receptionist = env["receptionist"]
    customer = env["customer"]
    rt = env["room_type"]

    # 连住 3 晚：11/21, 11/22, 11/23（离店 11/24）
    res = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=date(2026, 11, 21),
        check_out_date=date(2026, 11, 24),
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )
    order_no = res["order"]["order_no"]
    app.booking_service.confirm_order(receptionist, order_no)

    # REQ-026：工作人员列表中手机号脱敏，详情中完整显示
    staff_list = app.booking_service.list_orders(receptionist)
    assert staff_list[0]["guest_phone"] == "138****8000"
    staff_detail = app.booking_service.get_order_detail(receptionist, order_no)
    assert staff_detail["guest_phone"] == "13800138000"

    # 入住日前一天（11/20）不能办理入住
    with pytest.raises(ValidationError, match="入住日之前"):
        app.stay_service.check_in(receptionist, order_no, ["801"])

    # 推进至入住日（11/21）办理入住
    clock.set(datetime(2026, 11, 21, 14, 0, 0, tzinfo=BEIJING_TZ))
    checked_in = app.stay_service.check_in(receptionist, order_no, ["801"])
    assert checked_in.status == OrderStatus.CHECKED_IN
    room801 = app.hotel_repo.get_room_by_number(env["hotel"].hotel_id, "801")
    assert room801 is not None and room801.status == RoomStatus.OCCUPIED

    # 已入住订单不能取消
    with pytest.raises(InvalidStateTransitionError, match="订单已入住，无法取消"):
        app.booking_service.cancel_order(receptionist, order_no, reason="尝试取消")

    # 第 2 晚结束后次日（11/23）提前退房 -> 释放第 3 晚（11/23）库存，房间转待清扫
    clock.set(datetime(2026, 11, 23, 11, 0, 0, tzinfo=BEIJING_TZ))
    co_res = app.stay_service.check_out(receptionist, order_no)
    assert co_res["order"]["status"] == OrderStatus.COMPLETED.value
    assert co_res["order"]["actual_check_out_date"] == "2026-11-23"
    assert co_res["released_dates"] == ["2026-11-23"]

    inv_night3 = app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 23))
    assert inv_night3 is not None and inv_night3.sold_count == 0
    room801_after = app.hotel_repo.get_room_by_number(env["hotel"].hotel_id, "801")
    assert room801_after is not None and room801_after.status == RoomStatus.DIRTY

    # REQ-020：操作日志数据库层强制不可修改/删除
    logs = app.audit_service.list_logs(env["admin"])
    assert len(logs) > 0
    conn = app.db.get_connection()
    with pytest.raises(sqlite3.IntegrityError, match="不可修改"):
        conn.execute("UPDATE operation_logs SET after_value = 'hacked'")
    with pytest.raises(sqlite3.IntegrityError, match="不可删除"):
        conn.execute("DELETE FROM operation_logs")
