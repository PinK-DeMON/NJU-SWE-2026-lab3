"""演示数据初始化模块：创建平台管理员、示范酒店、房型、90 天库存、顾客与示范订单。"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from hotel_booking.domain.account import PlatformAdmin, hash_password
from hotel_booking.domain.enums import AccountStatus, StaffRole
from hotel_booking.services import BookingApplication


def seed_demo_data(app: BookingApplication) -> dict[str, Any]:
    """若数据库为空，则注入一套覆盖三端所有角色的演示数据（幂等安全）。"""
    existing_admin = app.account_repo.get_by_username("admin")
    if existing_admin is not None:
        return {"seeded": False, "message": "数据库已存在初始数据"}

    now = app.now_provider()
    today = now.date()

    # 1. 创建平台管理员账号
    admin = app.account_repo.create(
        PlatformAdmin(
            account_id=None,
            username="admin",
            password_hash=hash_password("Admin@123"),
            status=AccountStatus.ACTIVE,
            created_at=now,
            name="系统平台管理员",
        )
    )

    # 2. 创建示范酒店并由管理员审核通过
    hotel_specs = [
        {
            "name": "云栖酒店 · 外滩店",
            "city": "上海",
            "address": "上海市黄浦区中山东一路 88 号",
            "star_rating": 5,
            "contact_name": "陈明远",
            "contact_phone": "13900010001",
            "description": "毗邻外滩万国建筑群，全景落地窗俯瞰黄浦江夜景，配备行政酒廊与健身房。",
            "manager_user": "manager_sh1",
            "receptionist_user": "front_sh1",
            "receptionist_name": "林小雨",
            "receptionist_phone": "13900010002",
            "room_types": [
                ("豪华江景大床房", "大床", 2, 6, Decimal("568.00"), 42, True, "80"),
                ("雅致双床房", "双床", 2, 5, Decimal("458.00"), 36, True, "81"),
                ("家庭亲子套房", "家庭床", 4, 3, Decimal("828.00"), 65, True, "82"),
            ],
        },
        {
            "name": "云栖酒店 · 陆家嘴店",
            "city": "上海",
            "address": "上海市浦东新区陆家嘴环路 100 号",
            "star_rating": 5,
            "contact_name": "周静怡",
            "contact_phone": "13900020001",
            "description": "位于浦东金融核心区，步行可达地铁站，商务出行与休闲度假兼宜。",
            "manager_user": "manager_sh2",
            "receptionist_user": "front_sh2",
            "receptionist_name": "王晨",
            "receptionist_phone": "13900020002",
            "room_types": [
                ("商务大床房", "大床", 2, 5, Decimal("528.00"), 38, True, "50"),
                ("行政双床房", "双床", 2, 4, Decimal("618.00"), 44, True, "51"),
            ],
        },
        {
            "name": "云栖雅舍 · 西湖店",
            "city": "杭州",
            "address": "杭州市西湖区南山路 168 号",
            "star_rating": 4,
            "contact_name": "沈清风",
            "contact_phone": "13900030001",
            "description": "静谧江南庭院风，步行 5 分钟可达西湖景区，提供免费下午茶。",
            "manager_user": "manager_hz1",
            "receptionist_user": "front_hz1",
            "receptionist_name": "吴思琪",
            "receptionist_phone": "13900030002",
            "room_types": [
                ("湖景大床房", "大床", 2, 4, Decimal("498.00"), 40, True, "30"),
                ("庭院双床房", "双床", 3, 4, Decimal("428.00"), 38, False, "31"),
            ],
        },
        {
            "name": "云栖府邸 · 王府井店",
            "city": "北京",
            "address": "北京市东城区王府井大街 66 号",
            "star_rating": 5,
            "contact_name": "赵国强",
            "contact_phone": "13900040001",
            "description": "地处首都核心商圈，古典与现代融合设计，毗邻故宫与天安门。",
            "manager_user": "manager_bj1",
            "receptionist_user": "front_bj1",
            "receptionist_name": "孙悦",
            "receptionist_phone": "13900040002",
            "room_types": [
                ("京韵大床房", "大床", 2, 5, Decimal("668.00"), 42, True, "60"),
                ("豪华家庭房", "双床", 4, 3, Decimal("888.00"), 58, True, "61"),
            ],
        },
    ]

    first_room_type_id: int | None = None
    first_manager = None
    first_receptionist = None

    for spec in hotel_specs:
        applied = app.hotel_service.apply_for_onboarding(
            name=spec["name"],
            city=spec["city"],
            address=spec["address"],
            star_rating=spec["star_rating"],
            contact_name=spec["contact_name"],
            contact_phone=spec["contact_phone"],
            description=spec["description"],
        )
        assert applied.hotel_id is not None
        review_res = app.hotel_service.review_onboarding(
            admin,
            applied.hotel_id,
            approved=True,
            manager_username=spec["manager_user"],
            manager_password="Hotel@123",
        )
        mgr = app.account_repo.get_by_id(review_res["manager_account"]["account_id"])
        assert mgr is not None
        rec = app.auth_service.create_staff_account(
            mgr,
            hotel_id=applied.hotel_id,
            username=spec["receptionist_user"],
            name=spec["receptionist_name"],
            phone=spec["receptionist_phone"],
            password="Hotel@123",
            role=StaffRole.RECEPTIONIST,
        )
        if first_manager is None:
            first_manager = mgr
            first_receptionist = rec

        for rt_name, bed, occ, total, price, area, bfast, prefix in spec["room_types"]:
            room_nums = [f"{prefix}{idx}" for idx in range(1, total + 1)]
            rt, _ = app.hotel_service.create_room_type(
                mgr,
                hotel_id=applied.hotel_id,
                name=rt_name,
                bed_type=bed,
                max_occupancy=occ,
                total_rooms=total,
                base_price=price,
                area_sqm=area,
                breakfast_included=bfast,
                room_numbers=room_nums,
            )
            if first_room_type_id is None:
                first_room_type_id = rt.room_type_id

    # 3. 额外提交一家待审核酒店供平台管理员审核演示
    app.hotel_service.apply_for_onboarding(
        name="金陵云栖驿站 · 新街口店",
        city="南京",
        address="南京市秦淮区中山南路 220 号",
        star_rating=4,
        contact_name="刘建华",
        contact_phone="13900050001",
        description="新街口核心商圈精品酒店，申请入驻云栖平台。",
    )

    # 4. 创建顾客账号并生成示例订单
    customer = app.auth_service.register_customer(
        "13800138000", "张小明", "Guest@123"
    )
    app.auth_service.register_customer("13800138001", "李华", "Guest@123")

    if first_room_type_id is not None and first_receptionist is not None:
        # 一笔待确认订单
        app.booking_service.create_order(
            customer,
            room_type_id=first_room_type_id,
            check_in_date=today + timedelta(days=2),
            check_out_date=today + timedelta(days=4),
            room_count=1,
            adults_per_room=2,
            children_per_room=0,
            guest_name="张小明",
            guest_phone="13800138000",
            idempotency_key="seed-order-pending-1",
        )
        # 一笔今日入住的已确认订单（便于直接体验办理入住与退房）
        res_confirmed = app.booking_service.create_order(
            customer,
            room_type_id=first_room_type_id,
            check_in_date=today,
            check_out_date=today + timedelta(days=2),
            room_count=1,
            adults_per_room=2,
            children_per_room=1,
            guest_name="张小明",
            guest_phone="13800138000",
            idempotency_key="seed-order-confirmed-1",
            confirm_duplicate=True,
        )
        app.booking_service.confirm_order(
            first_receptionist, res_confirmed["order"]["order_no"]
        )
        # 一条前台提交的调价修改申请（便于体验店长审批）
        app.inventory_service.submit_modify_request(
            first_receptionist,
            room_type_id=first_room_type_id,
            request_type="PRICE",
            target_start_date=today + timedelta(days=5),
            target_end_date=today + timedelta(days=6),
            proposed_price=Decimal("628.00"),
            content="周末外滩大型活动，建议上调江景大床房售价至 628 元",
        )

    return {"seeded": True, "message": "示范数据初始化完成"}
