"""预订与订单模块（UML 组件图: BookingMod / REQ-008 ~ REQ-012, REQ-021, REQ-026）。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from hotel_booking.config import (
    INVENTORY_OPEN_DAYS,
    MAX_ROOMS_PER_ORDER,
    MAX_STAY_NIGHTS,
    MIN_ROOMS_PER_ORDER,
    NowProvider,
    beijing_now,
    cancel_cutoff_time,
    date_range,
)
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import (
    HotelRepository,
    InventoryRepository,
    OrderRepository,
)
from hotel_booking.domain.account import Account, Customer, PlatformAdmin, Staff
from hotel_booking.domain.enums import HotelStatus, OrderStatus
from hotel_booking.domain.order import Order, OrderNight
from hotel_booking.exceptions import (
    AuthorizationError,
    InsufficientInventoryError,
    InvalidStateTransitionError,
    NotFoundError,
    ValidationError,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.inventory_service import InventoryService
from hotel_booking.services.message_service import MessageService


class BookingService:
    """空房查询、整单原子预订、确认/拒绝、修改与取消订单服务。"""

    def __init__(
        self,
        db: DatabaseManager,
        hotel_repo: HotelRepository,
        inventory_repo: InventoryRepository,
        order_repo: OrderRepository,
        inventory_service: InventoryService,
        message_service: MessageService,
        audit_service: AuditService,
        now_provider: NowProvider = beijing_now,
    ) -> None:
        self._db = db
        self._hotel_repo = hotel_repo
        self._inventory_repo = inventory_repo
        self._order_repo = order_repo
        self._inventory_service = inventory_service
        self._message_service = message_service
        self._audit_service = audit_service
        self._now = now_provider

    def _validate_stay_dates(self, check_in: date, check_out: date) -> list[date]:
        today = self._now().date()
        if check_in < today:
            raise ValidationError("入住日期不能早于今天")
        if check_out <= check_in:
            raise ValidationError("离店日期必须晚于入住日期")
        if check_in > today + timedelta(days=INVENTORY_OPEN_DAYS):
            raise ValidationError(f"入住日期不能超出当天起 {INVENTORY_OPEN_DAYS} 天")
        nights = (check_out - check_in).days
        if nights > MAX_STAY_NIGHTS:
            raise ValidationError(f"单次连住不能超过 {MAX_STAY_NIGHTS} 晚")
        return date_range(check_in, check_out)

    @staticmethod
    def _validate_room_and_guests(
        room_count: int, adults_per_room: int, children_per_room: int
    ) -> None:
        if not MIN_ROOMS_PER_ORDER <= room_count <= MAX_ROOMS_PER_ORDER:
            raise ValidationError(
                f"单次预订间数必须在 {MIN_ROOMS_PER_ORDER} 到 {MAX_ROOMS_PER_ORDER} 间之间"
            )
        if adults_per_room < 1:
            raise ValidationError("每间至少需要 1 名成人入住")
        if children_per_room < 0:
            raise ValidationError("儿童数不能为负数")

    def search_available_room_types(
        self,
        *,
        city: str,
        check_in_date: date,
        check_out_date: date,
        adults_per_room: int = 1,
        children_per_room: int = 0,
        room_count: int = 1,
        bed_type: str | None = None,
        min_price: Decimal | None = None,
        max_price: Decimal | None = None,
        sort_by: str = "price_asc",
    ) -> dict[str, Any]:
        """游客与顾客按条件查询可订房型（UC02 / UML 时序图-查询空房 / REQ-008）。"""
        if not city.strip():
            raise ValidationError("请选择或输入目的地城市")
        stay_dates = self._validate_stay_dates(check_in_date, check_out_date)
        self._validate_room_and_guests(room_count, adults_per_room, children_per_room)
        if min_price is not None and max_price is not None and min_price > max_price:
            raise ValidationError("最低价格不能高于最高价格")

        hotels = self._hotel_repo.list_hotels(city=city.strip())
        matches: list[dict[str, Any]] = []
        last_stay_date = stay_dates[-1]

        for hotel in hotels:
            if hotel.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN}:
                continue
            if any(
                closure.overlaps(check_in_date, check_out_date)
                for closure in hotel.closures
            ):
                continue

            assert hotel.hotel_id is not None
            room_types = self._hotel_repo.list_room_types(hotel.hotel_id)
            for rt in room_types:
                if bed_type and bed_type.strip() and rt.bed_type != bed_type.strip():
                    continue
                if not rt.validate_guest_capacity(adults_per_room, children_per_room):
                    continue

                assert rt.room_type_id is not None
                inventories = self._inventory_repo.list_range(
                    rt.room_type_id, check_in_date, last_stay_date
                )
                inv_by_date = {item.inv_date: item for item in inventories}
                if len(inv_by_date) != len(stay_dates):
                    continue

                valid = True
                nightly_prices: list[dict[str, Any]] = []
                min_remaining = 999999
                total_per_room = Decimal("0.00")
                for stay_d in stay_dates:
                    inv = inv_by_date.get(stay_d)
                    if inv is None or inv.is_stopped or inv.remaining() < room_count:
                        valid = False
                        break
                    min_remaining = min(min_remaining, inv.remaining())
                    total_per_room += inv.price
                    nightly_prices.append(
                        {
                            "date": stay_d.isoformat(),
                            "price": str(inv.price),
                            "remaining": inv.remaining(),
                        }
                    )
                if not valid:
                    continue

                avg_price = (total_per_room / Decimal(len(stay_dates))).quantize(
                    Decimal("0.01")
                )
                if min_price is not None and avg_price < min_price:
                    continue
                if max_price is not None and avg_price > max_price:
                    continue

                total_price = (total_per_room * room_count).quantize(Decimal("0.01"))
                matches.append(
                    {
                        "hotel": hotel.to_dict(),
                        "room_type": rt.to_dict(),
                        "min_remaining": min_remaining,
                        "avg_nightly_price": str(avg_price),
                        "total_price": str(total_price),
                        "nightly_prices": nightly_prices,
                    }
                )

        reverse = sort_by == "price_desc"
        matches.sort(
            key=lambda item: (Decimal(item["avg_nightly_price"]), item["hotel"]["hotel_id"]),
            reverse=reverse,
        )
        return {
            "query": {
                "city": city.strip(),
                "check_in_date": check_in_date.isoformat(),
                "check_out_date": check_out_date.isoformat(),
                "adults_per_room": adults_per_room,
                "children_per_room": children_per_room,
                "room_count": room_count,
                "bed_type": bed_type or "",
                "min_price": str(min_price) if min_price is not None else "",
                "max_price": str(max_price) if max_price is not None else "",
                "sort_by": sort_by,
            },
            "results": matches,
            "message": "" if matches else "没有符合条件的房间",
        }

    def create_order(
        self,
        actor: Account,
        *,
        room_type_id: int,
        check_in_date: date,
        check_out_date: date,
        room_count: int,
        adults_per_room: int,
        children_per_room: int = 0,
        guest_name: str,
        guest_phone: str,
        idempotency_key: str | None = None,
        confirm_duplicate: bool = False,
    ) -> dict[str, Any]:
        """顾客提交预订，整单原子扣减多晚库存（UC03 / UML 时序图-提交预订 / REQ-009）。"""
        if not isinstance(actor, Customer) or actor.account_id is None:
            raise AuthorizationError("只有已登录的顾客可以提交预订")

        clean_idem = idempotency_key.strip() if idempotency_key else None
        if clean_idem:
            existing = self._order_repo.get_by_idempotency_key(clean_idem)
            if existing is not None:
                if existing.customer_id != actor.account_id:
                    raise AuthorizationError("幂等键属于其他账号")
                return {
                    "order": existing.to_dict(),
                    "idempotent_replay": True,
                    "duplicate_warning": False,
                }

        stay_dates = self._validate_stay_dates(check_in_date, check_out_date)
        self._validate_room_and_guests(room_count, adults_per_room, children_per_room)
        if not guest_name.strip() or not guest_phone.strip():
            raise ValidationError("入住人姓名和联系电话不能为空")

        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        hotel = self._hotel_repo.get_hotel(rt.hotel_id)
        if hotel is None or hotel.status in {
            HotelStatus.PENDING_REVIEW,
            HotelStatus.TAKEN_DOWN,
        }:
            raise InsufficientInventoryError("该酒店当前不可预订")
        if any(
            closure.overlaps(check_in_date, check_out_date)
            for closure in hotel.closures
        ):
            raise InsufficientInventoryError("所选日期处于酒店临时停业期间，无法预订")
        if not rt.validate_guest_capacity(adults_per_room, children_per_room):
            raise ValidationError(
                f"每间入住人数超出房型上限（最多可住 {rt.max_occupancy} 人，"
                f"首名12岁及以下儿童不计入，第二名起计入）"
            )

        if not confirm_duplicate:
            duplicates = self._order_repo.find_duplicate_active(
                actor.account_id,
                rt.hotel_id,
                room_type_id,
                check_in_date,
                check_out_date,
            )
            if duplicates:
                return {
                    "duplicate_warning": True,
                    "message": "您已存在相同酒店、房型与入住日期的有效订单，确认后可继续预订",
                    "existing_orders": [item.order_no for item in duplicates],
                }

        now = self._now()
        with self._db.transaction():
            # 再次在事务内检查幂等键，防止并发重放
            if clean_idem:
                existing = self._order_repo.get_by_idempotency_key(clean_idem)
                if existing is not None:
                    return {
                        "order": existing.to_dict(),
                        "idempotent_replay": True,
                        "duplicate_warning": False,
                    }

            prices = self._inventory_service.deduct_nights_atomic(
                room_type_id, stay_dates, room_count
            )
            order_no = Order.generate_order_no(now)
            order_nights = [
                OrderNight(
                    order_no=order_no,
                    stay_date=stay_d,
                    room_count=room_count,
                    unit_price=prices[stay_d],
                )
                for stay_d in stay_dates
            ]
            total_amount = sum(
                (night.subtotal for night in order_nights), Decimal("0.00")
            )
            order = Order(
                order_no=order_no,
                customer_id=actor.account_id,
                hotel_id=rt.hotel_id,
                room_type_id=room_type_id,
                check_in_date=check_in_date,
                check_out_date=check_out_date,
                room_count=room_count,
                adults_per_room=adults_per_room,
                children_per_room=children_per_room,
                guest_name=guest_name.strip(),
                guest_phone=guest_phone.strip(),
                total_amount=total_amount,
                status=OrderStatus.PENDING,
                created_at=now,
                updated_at=now,
                idempotency_key=clean_idem,
                nights=order_nights,
            )
            saved = self._order_repo.create(order)
            self._audit_service.record(
                operator=actor,
                operation_type="ORDER_CREATE",
                target_type="ORDER",
                target_id=saved.order_no,
                hotel_id=saved.hotel_id,
                after_value={
                    "status": saved.status.value,
                    "room_type_id": saved.room_type_id,
                    "check_in": saved.check_in_date.isoformat(),
                    "check_out": saved.check_out_date.isoformat(),
                    "room_count": saved.room_count,
                    "total_amount": str(saved.total_amount),
                },
            )

        self._message_service.notify_hotel_staff(
            saved.hotel_id,
            title="收到新预订订单，请 30 分钟内处理",
            content=(
                f"顾客 {saved.guest_name} 预订了房型「{rt.name}」"
                f"（{saved.check_in_date} 至 {saved.check_out_date}，{saved.room_count} 间），"
                f"订单号 {saved.order_no}，请在 30 分钟内确认或拒绝。"
            ),
            related_order_no=saved.order_no,
        )
        return {
            "order": saved.to_dict(),
            "idempotent_replay": False,
            "duplicate_warning": False,
        }

    def confirm_order(self, actor: Account, order_no: str) -> Order:
        """酒店店长或前台在 30 分钟内确认待确认订单（UC11 / REQ-010）。"""
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以确认订单")
        now = self._now()

        with self._db.transaction():
            order = self._order_repo.get_by_order_no(order_no)
            if order is None:
                raise NotFoundError("订单不存在")
            if order.hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限操作其他酒店的订单")
            order.validate_transition(OrderStatus.CONFIRMED, "确认")
            if order.confirm_deadline is not None and now > order.confirm_deadline:
                raise InvalidStateTransitionError("订单已超过 30 分钟确认时限，无法确认")

            before_status = order.status.value
            order.status = OrderStatus.CONFIRMED
            order.updated_at = now
            self._order_repo.update(order)
            self._audit_service.record(
                operator=actor,
                operation_type="ORDER_CONFIRM",
                target_type="ORDER",
                target_id=order.order_no,
                hotel_id=order.hotel_id,
                before_value={"status": before_status},
                after_value={"status": order.status.value},
            )

        self._message_service.send(
            order.customer_id,
            title="您的预订订单已确认",
            content=(
                f"订单 {order.order_no}（{order.check_in_date} 至 {order.check_out_date}）"
                f"已由酒店确认，请按时凭有效证件到店办理入住（到店支付）。"
            ),
            related_order_no=order.order_no,
        )
        return order

    def reject_order(self, actor: Account, order_no: str, reason: str) -> Order:
        """酒店店长或前台拒绝待确认订单并释放库存（UC11 / REQ-010）。"""
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以拒绝订单")
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValidationError("拒绝订单必须填写拒绝原因")
        now = self._now()

        with self._db.transaction():
            order = self._order_repo.get_by_order_no(order_no)
            if order is None:
                raise NotFoundError("订单不存在")
            if order.hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限操作其他酒店的订单")
            order.validate_transition(OrderStatus.REJECTED, "拒绝")

            before_status = order.status.value
            order.status = OrderStatus.REJECTED
            order.cancel_reason = clean_reason
            order.updated_at = now
            stay_dates = [night.stay_date for night in order.nights]
            self._inventory_service.release_nights(
                order.room_type_id, stay_dates, order.room_count
            )
            self._order_repo.update(order)
            self._audit_service.record(
                operator=actor,
                operation_type="ORDER_REJECT",
                target_type="ORDER",
                target_id=order.order_no,
                hotel_id=order.hotel_id,
                before_value={"status": before_status},
                after_value={"status": order.status.value, "reason": clean_reason},
            )

        self._message_service.send(
            order.customer_id,
            title="您的预订订单已被酒店拒绝",
            content=f"订单 {order.order_no} 已被酒店拒绝，原因：{clean_reason}。",
            related_order_no=order.order_no,
        )
        return order

    def modify_order(
        self,
        actor: Account,
        order_no: str,
        *,
        new_check_in_date: date | None = None,
        new_check_out_date: date | None = None,
        new_room_count: int | None = None,
        new_adults_per_room: int | None = None,
        new_children_per_room: int | None = None,
        new_guest_name: str | None = None,
        new_guest_phone: str | None = None,
    ) -> Order:
        """顾客在入住日前一天 18:00 前修改订单（UC04 / REQ-011）。"""
        if not isinstance(actor, Customer):
            raise AuthorizationError("只有订单所属顾客可以修改订单")
        now = self._now()

        with self._db.transaction():
            order = self._order_repo.get_by_order_no(order_no)
            if order is None:
                raise NotFoundError("订单不存在")
            if order.customer_id != actor.account_id:
                raise AuthorizationError("无权限修改他人订单")
            if order.status not in {OrderStatus.PENDING, OrderStatus.CONFIRMED}:
                raise InvalidStateTransitionError(
                    f"订单{order.status.value}，无法修改"
                )
            if now >= cancel_cutoff_time(order.check_in_date):
                raise ValidationError("已超过入住日前一天 18:00 修改截止时间，无法修改订单")

            check_in = new_check_in_date or order.check_in_date
            check_out = new_check_out_date or order.check_out_date
            room_count = new_room_count if new_room_count is not None else order.room_count
            adults = (
                new_adults_per_room
                if new_adults_per_room is not None
                else order.adults_per_room
            )
            children = (
                new_children_per_room
                if new_children_per_room is not None
                else order.children_per_room
            )
            guest_name = (
                new_guest_name.strip()
                if new_guest_name is not None
                else order.guest_name
            )
            guest_phone = (
                new_guest_phone.strip()
                if new_guest_phone is not None
                else order.guest_phone
            )

            new_dates = self._validate_stay_dates(check_in, check_out)
            self._validate_room_and_guests(room_count, adults, children)
            if not guest_name or not guest_phone:
                raise ValidationError("入住人姓名和联系电话不能为空")

            rt = self._hotel_repo.get_room_type(order.room_type_id)
            hotel = self._hotel_repo.get_hotel(order.hotel_id)
            if rt is None or hotel is None:
                raise NotFoundError("关联酒店或房型不存在")
            if hotel.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN}:
                raise InsufficientInventoryError("酒店当前不可预订")
            if any(closure.overlaps(check_in, check_out) for closure in hotel.closures):
                raise InsufficientInventoryError("修改后的日期处于酒店临时停业期间")
            if not rt.validate_guest_capacity(adults, children):
                raise ValidationError(
                    f"每间入住人数超出房型上限（最多可住 {rt.max_occupancy} 人）"
                )

            before_snapshot = {
                "check_in": order.check_in_date.isoformat(),
                "check_out": order.check_out_date.isoformat(),
                "room_count": order.room_count,
                "total_amount": str(order.total_amount),
                "guest_name": order.guest_name,
            }

            old_night_map = {night.stay_date: night for night in order.nights}
            old_qty_by_date = {
                night.stay_date: night.room_count for night in order.nights
            }
            new_qty_by_date = {stay_d: room_count for stay_d in new_dates}
            all_dates = sorted(set(old_qty_by_date) | set(new_qty_by_date))

            # 先原子扣减增量库存；任一晚失败时事务自动回滚，原订单与原库存均不变
            for stay_d in all_dates:
                delta = new_qty_by_date.get(stay_d, 0) - old_qty_by_date.get(stay_d, 0)
                if delta > 0:
                    inv = self._inventory_repo.get_by_date(order.room_type_id, stay_d)
                    if inv is None or inv.is_stopped:
                        raise InsufficientInventoryError(
                            f"{stay_d.isoformat()} 已停售或无库存，修改失败"
                        )
                    if not self._inventory_repo.atomic_deduct(
                        order.room_type_id, stay_d, delta
                    ):
                        raise InsufficientInventoryError(
                            f"{stay_d.isoformat()} 剩余库存不足，修改失败"
                        )

            # 再释放减少或移出的日期库存
            for stay_d in all_dates:
                delta = new_qty_by_date.get(stay_d, 0) - old_qty_by_date.get(stay_d, 0)
                if delta < 0:
                    self._inventory_service.release_nights(
                        order.room_type_id, [stay_d], -delta
                    )

            # 组装新每晚明细：原有日期保留原成交价，新增日期按当前价格计算
            new_nights: list[OrderNight] = []
            for stay_d in new_dates:
                if stay_d in old_night_map:
                    unit_price = old_night_map[stay_d].unit_price
                else:
                    inv = self._inventory_repo.get_by_date(order.room_type_id, stay_d)
                    if inv is None:
                        raise InsufficientInventoryError(f"{stay_d.isoformat()} 缺少价格信息")
                    unit_price = inv.price
                new_nights.append(
                    OrderNight(
                        order_no=order.order_no,
                        stay_date=stay_d,
                        room_count=room_count,
                        unit_price=unit_price,
                    )
                )

            order.adults_per_room = adults
            order.children_per_room = children
            order.guest_name = guest_name
            order.guest_phone = guest_phone
            order.modify_terms(check_in, check_out, room_count, new_nights, now)
            self._order_repo.update(order, replace_nights=True)

            self._audit_service.record(
                operator=actor,
                operation_type="ORDER_MODIFY",
                target_type="ORDER",
                target_id=order.order_no,
                hotel_id=order.hotel_id,
                before_value=before_snapshot,
                after_value={
                    "check_in": order.check_in_date.isoformat(),
                    "check_out": order.check_out_date.isoformat(),
                    "room_count": order.room_count,
                    "total_amount": str(order.total_amount),
                    "guest_name": order.guest_name,
                },
            )

        self._message_service.notify_hotel_staff(
            order.hotel_id,
            title="顾客修改了预订订单",
            content=(
                f"订单 {order.order_no} 已被顾客修改为 {order.check_in_date} 至 "
                f"{order.check_out_date}（{order.room_count} 间），当前状态保持「{order.status.value}」。"
            ),
            related_order_no=order.order_no,
        )
        return order

    def cancel_order(
        self, actor: Account, order_no: str, reason: str = ""
    ) -> Order:
        """顾客或酒店工作人员取消订单并释放库存（UC05 / REQ-012）。"""
        now = self._now()
        clean_reason = reason.strip()

        with self._db.transaction():
            order = self._order_repo.get_by_order_no(order_no)
            if order is None:
                raise NotFoundError("订单不存在")

            if isinstance(actor, Customer):
                if order.customer_id != actor.account_id:
                    raise AuthorizationError("无权限取消他人订单")
                order.validate_transition(OrderStatus.CANCELLED, "取消")
                if now >= cancel_cutoff_time(order.check_in_date):
                    raise AuthorizationError(
                        "已超过入住日前一天 18:00 免费取消时限，请联系酒店工作人员协助取消"
                    )
                final_reason = clean_reason or "顾客在线免费取消"
            elif isinstance(actor, Staff):
                if order.hotel_id != actor.hotel_id:
                    raise AuthorizationError("无权限取消其他酒店的订单")
                order.validate_transition(OrderStatus.CANCELLED, "取消")
                if not clean_reason:
                    raise ValidationError("酒店工作人员取消订单时必须填写取消原因")
                final_reason = clean_reason
            else:
                raise AuthorizationError("当前角色无权限取消订单")

            before_status = order.status.value
            order.cancel(final_reason, now)
            stay_dates = [night.stay_date for night in order.nights]
            self._inventory_service.release_nights(
                order.room_type_id, stay_dates, order.room_count
            )
            self._order_repo.update(order)
            self._audit_service.record(
                operator=actor,
                operation_type="ORDER_CANCEL",
                target_type="ORDER",
                target_id=order.order_no,
                hotel_id=order.hotel_id,
                before_value={"status": before_status},
                after_value={"status": order.status.value, "reason": final_reason},
            )

        if isinstance(actor, Customer):
            self._message_service.notify_hotel_staff(
                order.hotel_id,
                title="顾客取消了预订订单",
                content=f"顾客已取消订单 {order.order_no}，原因：{final_reason}，对应库存已释放。",
                related_order_no=order.order_no,
            )
        else:
            self._message_service.send(
                order.customer_id,
                title="您的预订订单已被酒店取消",
                content=f"订单 {order.order_no} 已由酒店取消，原因：{final_reason}。",
                related_order_no=order.order_no,
            )
        return order

    def list_orders(
        self,
        actor: Account,
        *,
        status: OrderStatus | None = None,
        hotel_id: int | None = None,
        check_in_date: date | None = None,
        keyword: str | None = None,
    ) -> list[dict[str, Any]]:
        """按角色权限查询订单列表；工作人员与管理员列表视图隐藏手机号中间四位（REQ-026）。"""
        if isinstance(actor, Customer):
            orders = self._order_repo.list_orders(
                customer_id=actor.account_id,
                status=status,
                check_in_date=check_in_date,
                keyword=keyword,
            )
            mask = False
        elif isinstance(actor, Staff):
            if hotel_id is not None and hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限查看其他酒店的订单")
            orders = self._order_repo.list_orders(
                hotel_id=actor.hotel_id,
                status=status,
                check_in_date=check_in_date,
                keyword=keyword,
            )
            mask = True
        elif isinstance(actor, PlatformAdmin):
            orders = self._order_repo.list_orders(
                hotel_id=hotel_id,
                status=status,
                check_in_date=check_in_date,
                keyword=keyword,
            )
            mask = True
        else:
            raise AuthorizationError("无权限查看订单")

        return [self._enrich_order_dict(order, mask_phone_num=mask) for order in orders]

    def get_order_detail(self, actor: Account, order_no: str) -> dict[str, Any]:
        """获取单条订单详情（REQ-026：本酒店工作人员进入详情可查看完整手机号）。"""
        order = self._order_repo.get_by_order_no(order_no)
        if order is None:
            raise NotFoundError("订单不存在")
        if isinstance(actor, Customer) and order.customer_id != actor.account_id:
            raise AuthorizationError("无权限查看他人订单")
        if isinstance(actor, Staff) and order.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限查看其他酒店的订单")
        if not isinstance(actor, (Customer, Staff, PlatformAdmin)):
            raise AuthorizationError("无权限查看订单详情")
        return self._enrich_order_dict(order, mask_phone_num=False)

    def _enrich_order_dict(
        self, order: Order, *, mask_phone_num: bool
    ) -> dict[str, Any]:
        data = order.to_dict(mask_guest_phone=mask_phone_num)
        hotel = self._hotel_repo.get_hotel(order.hotel_id)
        rt = self._hotel_repo.get_room_type(order.room_type_id)
        data["hotel_name"] = hotel.name if hotel else ""
        data["hotel_city"] = hotel.city if hotel else ""
        data["room_type_name"] = rt.name if rt else ""
        data["bed_type"] = rt.bed_type if rt else ""
        return data

    def get_hotel_dashboard_stats(
        self, actor: Account, target_date: date | None = None
    ) -> dict[str, Any]:
        """酒店工作台首页统计：当日库存余量与各状态订单计数（REQ-021）。"""
        if not isinstance(actor, Staff) or actor.hotel_id is None:
            raise AuthorizationError("只有酒店工作人员可以查看工作台统计")
        stat_date = target_date or self._now().date()
        orders = self._order_repo.list_orders(hotel_id=actor.hotel_id)
        counts = {status.value: 0 for status in OrderStatus}
        today_checkins: list[dict[str, Any]] = []
        today_checkouts: list[dict[str, Any]] = []
        for order in orders:
            counts[order.status.value] = counts.get(order.status.value, 0) + 1
            if order.status == OrderStatus.CONFIRMED and order.check_in_date == stat_date:
                today_checkins.append(self._enrich_order_dict(order, mask_phone_num=True))
            if order.status == OrderStatus.CHECKED_IN and order.check_out_date == stat_date:
                today_checkouts.append(self._enrich_order_dict(order, mask_phone_num=True))

        room_types = self._hotel_repo.list_room_types(actor.hotel_id)
        inventory_summary: list[dict[str, Any]] = []
        for rt in room_types:
            assert rt.room_type_id is not None
            inv = self._inventory_repo.get_by_date(rt.room_type_id, stat_date)
            inventory_summary.append(
                {
                    "room_type_id": rt.room_type_id,
                    "room_type_name": rt.name,
                    "total_rooms": rt.total_rooms,
                    "available_count": inv.available_count if inv else 0,
                    "sold_count": inv.sold_count if inv else 0,
                    "remaining_count": inv.remaining() if inv else 0,
                    "price": str(inv.price) if inv else str(rt.base_price),
                    "is_stopped": inv.is_stopped if inv else False,
                }
            )
        return {
            "date": stat_date.isoformat(),
            "order_counts": counts,
            "today_checkins": today_checkins,
            "today_checkouts": today_checkouts,
            "inventory_summary": inventory_summary,
        }
