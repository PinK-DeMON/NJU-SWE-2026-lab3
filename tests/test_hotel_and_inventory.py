"""酒店入驻、房型库存价格、停售、修改申请与房间维修单元测试（REQ-003 ~ 007, 016）。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from hotel_booking.domain.enums import HotelStatus, ReviewStatus, RoomStatus
from hotel_booking.exceptions import (
    AuthorizationError,
    InvalidStateTransitionError,
    ValidationError,
)
from hotel_booking.services import BookingApplication


def test_hotel_onboarding_takedown_and_restore(env: dict[str, Any]) -> None:
    """REQ-003：免登录入驻申请、驳回须填原因、下架与仅管理员可恢复。"""
    app: BookingApplication = env["app"]
    admin = env["admin"]
    manager = env["manager"]

    # 申请后处于待审核，查不到
    h = app.hotel_service.apply_for_onboarding(
        name="金陵新店",
        city="南京",
        address="南京市鼓楼区 10 号",
        star_rating=4,
        contact_name="孙经理",
        contact_phone="13912345678",
    )
    assert h.status == HotelStatus.PENDING_REVIEW
    assert h.hotel_id is not None

    # 驳回不填原因失败
    with pytest.raises(ValidationError, match="原因"):
        app.hotel_service.review_onboarding(
            admin, h.hotel_id, approved=False, reject_reason="  "
        )
    res_rej = app.hotel_service.review_onboarding(
        admin, h.hotel_id, approved=False, reject_reason="营业执照模糊"
    )
    assert res_rej["hotel"]["status"] == HotelStatus.TAKEN_DOWN.value

    # 下架已有营业酒店后搜索不可见，且店长不能自行恢复
    hotel_id = env["hotel"].hotel_id
    app.hotel_service.takedown_hotel(admin, hotel_id, "虚假宣传整改")
    search_res = app.booking_service.search_available_room_types(
        city="上海",
        check_in_date=date(2026, 11, 21),
        check_out_date=date(2026, 11, 22),
    )
    assert search_res["results"] == []

    with pytest.raises(AuthorizationError):
        app.hotel_service.restore_hotel(manager, hotel_id)

    restored = app.hotel_service.restore_hotel(admin, hotel_id)
    assert restored.status == HotelStatus.OPEN


def test_inventory_bounds_and_price_snapshot(env: dict[str, Any]) -> None:
    """REQ-005：可售数量受 [已售, 房间总数] 约束；调价不影响已有订单成交价。"""
    app: BookingApplication = env["app"]
    manager = env["manager"]
    customer = env["customer"]
    rt = env["room_type"]
    target_day = date(2026, 11, 22)

    # 下单占用 3 间（原价 500）
    order_res = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=target_day,
        check_out_date=date(2026, 11, 23),
        room_count=3,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )
    order_no = order_res["order"]["order_no"]
    assert order_res["order"]["total_amount"] == "1500.00"

    # 可售设为 6（> total_rooms=5）拒绝
    with pytest.raises(ValidationError, match="房间总数"):
        app.inventory_service.set_daily_inventory(
            manager, rt.room_type_id, target_day, target_day, available_count=6
        )
    # 可售设为 2（< sold_count=3）拒绝
    with pytest.raises(ValidationError, match="已售"):
        app.inventory_service.set_daily_inventory(
            manager, rt.room_type_id, target_day, target_day, available_count=2
        )
    # 设为可售 4、价格 650 成功
    app.inventory_service.set_daily_inventory(
        manager,
        rt.room_type_id,
        target_day,
        target_day,
        available_count=4,
        price=Decimal("650.00"),
    )

    # 旧订单仍保持 500 元成交价，新订单使用 650 元
    old_order = app.booking_service.get_order_detail(customer, order_no)
    assert old_order["nights"][0]["unit_price"] == "500.00"

    new_res = app.booking_service.create_order(
        env["customer2"],
        room_type_id=rt.room_type_id,
        check_in_date=target_day,
        check_out_date=date(2026, 11, 23),
        room_count=1,
        adults_per_room=2,
        guest_name="李小红",
        guest_phone="13800138001",
    )
    assert new_res["order"]["total_amount"] == "650.00"


def test_stop_sale_keeps_existing_order_and_blocks_rebooking(
    env: dict[str, Any],
) -> None:
    """REQ-007：停售日期隐藏房型但保留原订单，取消原订单后该日仍不可订。"""
    app: BookingApplication = env["app"]
    manager = env["manager"]
    customer = env["customer"]
    rt = env["room_type"]
    d1, d2 = date(2026, 11, 24), date(2026, 11, 25)

    res = app.booking_service.create_order(
        customer,
        room_type_id=rt.room_type_id,
        check_in_date=d1,
        check_out_date=d2,
        room_count=1,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )
    order_no = res["order"]["order_no"]

    app.inventory_service.set_stop_sale(
        manager, rt.room_type_id, d1, d1, is_stopped=True
    )
    search_after_stop = app.booking_service.search_available_room_types(
        city="上海", check_in_date=d1, check_out_date=d2
    )
    assert search_after_stop["results"] == []

    # 取消原订单释放库存后，停售日期依然查不到
    app.booking_service.cancel_order(customer, order_no)
    search_after_cancel = app.booking_service.search_available_room_types(
        city="上海", check_in_date=d1, check_out_date=d2
    )
    assert search_after_cancel["results"] == []


def test_receptionist_modify_request_workflow(env: dict[str, Any]) -> None:
    """REQ-006：前台提交价格修改申请，店长驳回须填原因，通过后更新价格。"""
    app: BookingApplication = env["app"]
    manager = env["manager"]
    receptionist = env["receptionist"]
    rt = env["room_type"]
    d = date(2026, 11, 26)

    req1 = app.inventory_service.submit_modify_request(
        receptionist,
        room_type_id=rt.room_type_id,
        request_type="PRICE",
        target_start_date=d,
        target_end_date=d,
        proposed_price=Decimal("580.00"),
        content="展会调价",
    )
    assert req1.request_id is not None
    reviewed1 = app.inventory_service.review_modify_request(
        manager, req1.request_id, approved=True, comment="同意"
    )
    assert reviewed1.review_status == ReviewStatus.APPROVED
    inv = app.inventory_repo.get_by_date(rt.room_type_id, d)
    assert inv is not None and inv.price == Decimal("580.00")

    req2 = app.inventory_service.submit_modify_request(
        receptionist,
        room_type_id=rt.room_type_id,
        request_type="PRICE",
        target_start_date=d,
        target_end_date=d,
        proposed_price=Decimal("300.00"),
        content="降价促销",
    )
    assert req2.request_id is not None
    with pytest.raises(ValidationError, match="原因"):
        app.inventory_service.review_modify_request(
            manager, req2.request_id, approved=False, comment=""
        )
    rejected = app.inventory_service.review_modify_request(
        manager, req2.request_id, approved=False, comment="当前入住率高，不降价"
    )
    assert rejected.review_status == ReviewStatus.REJECTED
    assert "不降价" in rejected.review_comment


def test_room_maintenance_inventory_sync_and_occupied_protection(
    env: dict[str, Any],
) -> None:
    """REQ-016：维修扣减可售、余量为0时不扣减并通知店长、提前结束恢复未来库存、已入住禁改。"""
    app: BookingApplication = env["app"]
    manager = env["manager"]
    receptionist = env["receptionist"]
    rt = env["room_type"]
    rooms = env["rooms"]
    today = env["clock"]().date()

    # 将第 2 天可售全部占满（5间全部下单）
    day2 = date(2026, 11, 21)
    app.booking_service.create_order(
        env["customer"],
        room_type_id=rt.room_type_id,
        check_in_date=day2,
        check_out_date=date(2026, 11, 22),
        room_count=5,
        adults_per_room=2,
        guest_name="张小明",
        guest_phone="13800138000",
    )

    # 将 801 设为维修中 3 天（11/20, 11/21, 11/22）
    res = app.stay_service.update_room_status(
        receptionist,
        rooms[0].room_id,
        RoomStatus.MAINTENANCE,
        maintenance_end_date=date(2026, 11, 22),
    )
    assert today.isoformat() in res["deducted_dates"]
    assert date(2026, 11, 22).isoformat() in res["deducted_dates"]
    assert day2.isoformat() in res["insufficient_dates"]

    # 店长应收到库存不足预警消息
    mgr_msgs = app.message_service.list_my_messages(manager)
    assert any("维修库存不足预警" in m.title for m in mgr_msgs)

    # 提前改回空闲 -> 恢复被扣减日期的可售数量至 5
    restore_res = app.stay_service.update_room_status(
        receptionist, rooms[0].room_id, RoomStatus.AVAILABLE
    )
    assert date(2026, 11, 22).isoformat() in restore_res["restored_dates"]
    inv_d3 = app.inventory_repo.get_by_date(rt.room_type_id, date(2026, 11, 22))
    assert inv_d3 is not None and inv_d3.available_count == 5

    # 已入住房间不能手动改状态
    order_today = app.booking_service.create_order(
        env["customer2"],
        room_type_id=rt.room_type_id,
        check_in_date=today,
        check_out_date=date(2026, 11, 21),
        room_count=1,
        adults_per_room=2,
        guest_name="李小红",
        guest_phone="13800138001",
    )
    order_no = order_today["order"]["order_no"]
    app.booking_service.confirm_order(receptionist, order_no)
    app.stay_service.check_in(receptionist, order_no, ["802"])
    with pytest.raises(InvalidStateTransitionError, match="已入住"):
        app.stay_service.update_room_status(
            receptionist, rooms[1].room_id, RoomStatus.AVAILABLE
        )
