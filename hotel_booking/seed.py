"""示范数据初始化模块（幂等安全）。"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from hotel_booking.domain.account import PlatformAdmin, hash_password
from hotel_booking.domain.enums import AccountStatus, StaffRole
from hotel_booking.services import BookingApplication

DEMO_HOTELS = [
    ("云栖酒店 · 外滩店", "上海", "上海市黄浦区中山东一路 88 号", 5, "陈明远", "13900010001", "manager_sh1", "front_sh1", "林小雨", "13900010002", [
        ("豪华江景大床房", "大床", 2, 6, Decimal("568.00"), 42, True, "80"),
        ("雅致双床房", "双床", 2, 5, Decimal("458.00"), 36, True, "81"),
        ("家庭亲子套房", "家庭床", 4, 3, Decimal("828.00"), 65, True, "82"),
    ]),
    ("云栖酒店 · 陆家嘴店", "上海", "上海市浦东新区陆家嘴环路 100 号", 5, "周静怡", "13900020001", "manager_sh2", "front_sh2", "王晨", "13900020002", [
        ("商务大床房", "大床", 2, 5, Decimal("528.00"), 38, True, "50"),
        ("行政双床房", "双床", 2, 4, Decimal("618.00"), 44, True, "51"),
    ]),
    ("云栖雅舍 · 西湖店", "杭州", "杭州市西湖区南山路 168 号", 4, "沈清风", "13900030001", "manager_hz1", "front_hz1", "吴思琪", "13900030002", [
        ("湖景大床房", "大床", 2, 4, Decimal("498.00"), 40, True, "30"),
        ("庭院双床房", "双床", 3, 4, Decimal("428.00"), 38, False, "31"),
    ]),
    ("云栖府邸 · 王府井店", "北京", "北京市东城区王府井大街 66 号", 5, "赵国强", "13900040001", "manager_bj1", "front_bj1", "孙悦", "13900040002", [
        ("京韵大床房", "大床", 2, 5, Decimal("668.00"), 42, True, "60"),
        ("豪华家庭房", "双床", 4, 3, Decimal("888.00"), 58, True, "61"),
    ]),
]


def seed_demo_data(app: BookingApplication) -> dict[str, Any]:
    """若数据库为空则注入三端示范数据。"""
    if app.account_repo.get_by_username("admin") is not None:
        return {"seeded": False, "message": "数据库已存在初始数据"}

    now = app.now_provider()
    today = now.date()
    admin = app.account_repo.create(
        PlatformAdmin(None, "admin", hash_password("Admin@123"), AccountStatus.ACTIVE, created_at=now, name="系统平台管理员")
    )

    first_rt_id: int | None = None
    first_rec = None
    for name, city, addr, star, cname, cphone, m_user, r_user, r_name, r_phone, rts in DEMO_HOTELS:
        hotel = app.hotel_service.apply_for_onboarding(
            name=name, city=city, address=addr, star_rating=star, contact_name=cname, contact_phone=cphone,
        )
        assert hotel.hotel_id is not None
        rev = app.hotel_service.review_onboarding(
            admin, hotel.hotel_id, approved=True, manager_username=m_user, manager_password="Hotel@123",
        )
        mgr = app.account_repo.get_by_id(rev["manager_account"]["account_id"])
        assert mgr is not None
        rec = app.auth_service.create_staff_account(
            mgr, hotel_id=hotel.hotel_id, username=r_user, name=r_name, phone=r_phone,
            password="Hotel@123", role=StaffRole.RECEPTIONIST,
        )
        first_rec = first_rec or rec
        for rt_name, bed, occ, total, price, area, bfast, prefix in rts:
            rt, _ = app.hotel_service.create_room_type(
                mgr, hotel_id=hotel.hotel_id, name=rt_name, bed_type=bed, max_occupancy=occ,
                total_rooms=total, base_price=price, area_sqm=area, breakfast_included=bfast,
                room_numbers=[f"{prefix}{i}" for i in range(1, total + 1)],
            )
            first_rt_id = first_rt_id or rt.room_type_id

    app.hotel_service.apply_for_onboarding(
        name="金陵云栖驿站 · 新街口店", city="南京", address="南京市秦淮区中山南路 220 号",
        star_rating=4, contact_name="刘建华", contact_phone="13900050001", description="待审核示范酒店",
    )
    customer = app.auth_service.register_customer("13800138000", "张小明", "Guest@123")
    app.auth_service.register_customer("13800138001", "李华", "Guest@123")

    if first_rt_id and first_rec:
        app.booking_service.create_order(
            customer, room_type_id=first_rt_id, check_in_date=today + timedelta(days=2),
            check_out_date=today + timedelta(days=4), room_count=1, adults_per_room=2,
            guest_name="张小明", guest_phone="13800138000", idempotency_key="seed-pending-1",
        )
        confirmed = app.booking_service.create_order(
            customer, room_type_id=first_rt_id, check_in_date=today, check_out_date=today + timedelta(days=2),
            room_count=1, adults_per_room=2, children_per_room=1, guest_name="张小明", guest_phone="13800138000",
            idempotency_key="seed-confirmed-1", confirm_duplicate=True,
        )
        app.booking_service.confirm_order(first_rec, confirmed["order"]["order_no"])
        app.inventory_service.submit_modify_request(
            first_rec, room_type_id=first_rt_id, request_type="PRICE",
            target_start_date=today + timedelta(days=5), target_end_date=today + timedelta(days=6),
            proposed_price=Decimal("628.00"), content="周末活动建议调价至 628 元",
        )
    return {"seeded": True, "message": "示范数据初始化完成"}
