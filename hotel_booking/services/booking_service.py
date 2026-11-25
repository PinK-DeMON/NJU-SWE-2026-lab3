"""预订与订单模块（BookingMod / REQ-008 ~ 012, 021, 026）。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from hotel_booking.config import (
    INVENTORY_OPEN_DAYS, MAX_ROOMS_PER_ORDER, MAX_STAY_NIGHTS, MIN_ROOMS_PER_ORDER,
    NowProvider, beijing_now, cancel_cutoff_time, date_range,
)
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import HotelRepository, InventoryRepository, OrderRepository
from hotel_booking.domain.account import Account, Customer, PlatformAdmin, Staff
from hotel_booking.domain.enums import HotelStatus, OrderStatus
from hotel_booking.domain.order import Order, OrderNight
from hotel_booking.exceptions import (
    AuthorizationError, InsufficientInventoryError, InvalidStateTransitionError, NotFoundError, ValidationError,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.inventory_service import InventoryService
from hotel_booking.services.message_service import MessageService


class BookingService:
    """空房查询、整单原子预订、确认/拒绝、修改、取消及订单统计服务。"""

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
        self._inv_repo = inventory_repo
        self._order_repo = order_repo
        self._inv = inventory_service
        self._msg = message_service
        self._audit = audit_service
        self._now = now_provider

    def _validate_stay_dates(self, check_in: date, check_out: date) -> list[date]:
        today = self._now().date()
        if check_in < today:
            raise ValidationError("入住日期不能早于今天")
        if check_out <= check_in:
            raise ValidationError("离店日期必须晚于入住日期")
        if check_in > today + timedelta(days=INVENTORY_OPEN_DAYS):
            raise ValidationError(f"入住日期不能超出当天起 {INVENTORY_OPEN_DAYS} 天")
        if (check_out - check_in).days > MAX_STAY_NIGHTS:
            raise ValidationError(f"单次连住不能超过 {MAX_STAY_NIGHTS} 晚")
        return date_range(check_in, check_out)

    @staticmethod
    def _validate_guests(room_count: int, adults: int, children: int) -> None:
        if not MIN_ROOMS_PER_ORDER <= room_count <= MAX_ROOMS_PER_ORDER:
            raise ValidationError(f"单次预订间数必须在 {MIN_ROOMS_PER_ORDER} 到 {MAX_ROOMS_PER_ORDER} 间之间")
        if adults < 1 or children < 0:
            raise ValidationError("每间至少 1 名成人且儿童数不能为负")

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
        """游客与顾客按条件查询可订房型（UC02 / REQ-008）。"""
        if not city.strip():
            raise ValidationError("请选择目的地城市")
        stay_dates = self._validate_stay_dates(check_in_date, check_out_date)
        self._validate_guests(room_count, adults_per_room, children_per_room)
        if min_price is not None and max_price is not None and min_price > max_price:
            raise ValidationError("最低价格不能高于最高价格")

        matches: list[dict[str, Any]] = []
        for hotel in self._hotel_repo.list_hotels(city=city.strip()):
            if hotel.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN}:
                continue
            if any(c.overlaps(check_in_date, check_out_date) for c in hotel.closures):
                continue
            assert hotel.hotel_id is not None
            for rt in self._hotel_repo.list_room_types(hotel.hotel_id):
                if (bed_type and bed_type.strip() and rt.bed_type != bed_type.strip()) or not rt.validate_guest_capacity(adults_per_room, children_per_room):
                    continue
                assert rt.room_type_id is not None
                inv_map = {
                    i.inv_date: i
                    for i in self._inv_repo.list_range(rt.room_type_id, check_in_date, stay_dates[-1])
                }
                if any((inv_map.get(d) is None or inv_map[d].is_stopped or inv_map[d].remaining() < room_count) for d in stay_dates):
                    continue

                nightly = [{"date": d.isoformat(), "price": str(inv_map[d].price), "remaining": inv_map[d].remaining()} for d in stay_dates]
                total_per_room = sum((inv_map[d].price for d in stay_dates), Decimal("0.00"))
                avg_price = (total_per_room / Decimal(len(stay_dates))).quantize(Decimal("0.01"))
                if (min_price is not None and avg_price < min_price) or (max_price is not None and avg_price > max_price):
                    continue
                matches.append({
                    "hotel": hotel.to_dict(),
                    "room_type": rt.to_dict(),
                    "min_remaining": min(inv_map[d].remaining() for d in stay_dates),
                    "avg_nightly_price": str(avg_price),
                    "total_price": str((total_per_room * room_count).quantize(Decimal("0.01"))),
                    "nightly_prices": nightly,
                })

        matches.sort(key=lambda x: (Decimal(x["avg_nightly_price"]), x["hotel"]["hotel_id"]), reverse=(sort_by == "price_desc"))
        return {
            "query": {
                "city": city.strip(), "check_in_date": check_in_date.isoformat(), "check_out_date": check_out_date.isoformat(),
                "adults_per_room": adults_per_room, "children_per_room": children_per_room, "room_count": room_count,
                "bed_type": bed_type or "", "min_price": str(min_price or ""), "max_price": str(max_price or ""), "sort_by": sort_by,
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
        """顾客提交预订并整单原子扣减每晚库存（UC03 / REQ-009）。"""
        if not isinstance(actor, Customer) or actor.account_id is None:
            raise AuthorizationError("只有已登录的顾客可以提交预订")
        idem = idempotency_key.strip() if idempotency_key else None
        if idem:
            ex = self._order_repo.get_by_idempotency_key(idem)
            if ex is not None:
                if ex.customer_id != actor.account_id:
                    raise AuthorizationError("幂等键属于其他账号")
                return {"order": ex.to_dict(), "idempotent_replay": True, "duplicate_warning": False}

        stay_dates = self._validate_stay_dates(check_in_date, check_out_date)
        self._validate_guests(room_count, adults_per_room, children_per_room)
        if not guest_name.strip() or not guest_phone.strip():
            raise ValidationError("入住人姓名和联系电话不能为空")

        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        hotel = self._hotel_repo.get_hotel(rt.hotel_id)
        if hotel is None or hotel.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN}:
            raise InsufficientInventoryError("该酒店当前不可预订")
        if any(c.overlaps(check_in_date, check_out_date) for c in hotel.closures):
            raise InsufficientInventoryError("所选日期处于酒店临时停业期间，无法预订")
        if not rt.validate_guest_capacity(adults_per_room, children_per_room):
            raise ValidationError(f"每间入住人数超出房型上限（最多可住 {rt.max_occupancy} 人）")

        if not confirm_duplicate:
            dups = self._order_repo.find_duplicate_active(actor.account_id, rt.hotel_id, room_type_id, check_in_date, check_out_date)
            if dups:
                return {
                    "duplicate_warning": True,
                    "message": "您已存在相同酒店、房型与入住日期的有效订单，确认后可继续预订",
                    "existing_orders": [o.order_no for o in dups],
                }

        now = self._now()
        with self._db.transaction():
            if idem and (ex := self._order_repo.get_by_idempotency_key(idem)):
                return {"order": ex.to_dict(), "idempotent_replay": True, "duplicate_warning": False}
            prices = self._inv.deduct_nights_atomic(room_type_id, stay_dates, room_count)
            order_no = Order.generate_order_no(now)
            nights = [OrderNight(order_no, d, room_count, prices[d]) for d in stay_dates]
            total = sum((n.subtotal for n in nights), Decimal("0.00"))
            saved = self._order_repo.create(
                Order(
                    order_no, actor.account_id, rt.hotel_id, room_type_id, check_in_date, check_out_date,
                    room_count, adults_per_room, children_per_room, guest_name.strip(), guest_phone.strip(),
                    total, OrderStatus.PENDING, now, now, idempotency_key=idem, nights=nights,
                )
            )
            self._audit.record(
                operator=actor, operation_type="ORDER_CREATE", target_type="ORDER", target_id=saved.order_no,
                hotel_id=saved.hotel_id, after_value={"status": saved.status.value, "total_amount": str(total)},
            )

        self._msg.notify_hotel_staff(
            saved.hotel_id, "收到新预订订单，请 30 分钟内处理",
            f"顾客 {saved.guest_name} 预订「{rt.name}」（{check_in_date} 至 {check_out_date}，{room_count} 间），订单号 {saved.order_no}。",
            related_order_no=saved.order_no,
        )
        return {"order": saved.to_dict(), "idempotent_replay": False, "duplicate_warning": False}

    def confirm_order(self, actor: Account, order_no: str) -> Order:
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
            before = order.status.value
            order.status, order.updated_at = OrderStatus.CONFIRMED, now
            self._order_repo.update(order)
            self._audit.record(
                operator=actor, operation_type="ORDER_CONFIRM", target_type="ORDER", target_id=order_no,
                hotel_id=order.hotel_id, before_value={"status": before}, after_value={"status": order.status.value},
            )
        self._msg.send(
            order.customer_id, "您的预订订单已确认",
            f"订单 {order_no}（{order.check_in_date} 至 {order.check_out_date}）已确认，请按时到店办理入住（到店支付）。",
            related_order_no=order_no,
        )
        return order

    def reject_order(self, actor: Account, order_no: str, reason: str) -> Order:
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以拒绝订单")
        if not reason.strip():
            raise ValidationError("拒绝订单必须填写拒绝原因")
        now = self._now()
        with self._db.transaction():
            order = self._order_repo.get_by_order_no(order_no)
            if order is None:
                raise NotFoundError("订单不存在")
            if order.hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限操作其他酒店的订单")
            order.validate_transition(OrderStatus.REJECTED, "拒绝")
            before = order.status.value
            order.status, order.cancel_reason, order.updated_at = OrderStatus.REJECTED, reason.strip(), now
            self._inv.release_nights(order.room_type_id, [n.stay_date for n in order.nights], order.room_count)
            self._order_repo.update(order)
            self._audit.record(
                operator=actor, operation_type="ORDER_REJECT", target_type="ORDER", target_id=order_no,
                hotel_id=order.hotel_id, before_value={"status": before},
                after_value={"status": order.status.value, "reason": order.cancel_reason},
            )
        self._msg.send(
            order.customer_id, "您的预订订单已被酒店拒绝",
            f"订单 {order_no} 已被酒店拒绝，原因：{order.cancel_reason}。", related_order_no=order_no,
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
        """顾客在入住日前一天 18:00 前修改订单，原日期保留原成交价、新日期按当前价（REQ-011）。"""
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
                raise InvalidStateTransitionError(f"订单{order.status.value}，无法修改")
            if now >= cancel_cutoff_time(order.check_in_date):
                raise ValidationError("已超过入住日前一天 18:00 修改截止时间，无法修改订单")

            check_in = new_check_in_date or order.check_in_date
            check_out = new_check_out_date or order.check_out_date
            rc = order.room_count if new_room_count is None else new_room_count
            adults = order.adults_per_room if new_adults_per_room is None else new_adults_per_room
            children = order.children_per_room if new_children_per_room is None else new_children_per_room
            g_name = order.guest_name if new_guest_name is None else new_guest_name.strip()
            g_phone = order.guest_phone if new_guest_phone is None else new_guest_phone.strip()

            new_dates = self._validate_stay_dates(check_in, check_out)
            self._validate_guests(rc, adults, children)
            if not g_name or not g_phone:
                raise ValidationError("入住人姓名和联系电话不能为空")

            rt, hotel = self._hotel_repo.get_room_type(order.room_type_id), self._hotel_repo.get_hotel(order.hotel_id)
            if rt is None or hotel is None:
                raise NotFoundError("关联酒店或房型不存在")
            if hotel.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN} or any(
                c.overlaps(check_in, check_out) for c in hotel.closures
            ):
                raise InsufficientInventoryError("酒店在修改后的日期不可预订")
            if not rt.validate_guest_capacity(adults, children):
                raise ValidationError(f"每间入住人数超出房型上限（最多可住 {rt.max_occupancy} 人）")

            before = {"check_in": order.check_in_date.isoformat(), "check_out": order.check_out_date.isoformat(),
                      "room_count": order.room_count, "total_amount": str(order.total_amount)}
            old_map = {n.stay_date: n for n in order.nights}
            old_qty = {n.stay_date: n.room_count for n in order.nights}
            new_qty = {d: rc for d in new_dates}
            all_dates = sorted(set(old_qty) | set(new_qty))

            for d in all_dates:
                delta = new_qty.get(d, 0) - old_qty.get(d, 0)
                if delta > 0:
                    inv = self._inv_repo.get_by_date(order.room_type_id, d)
                    if inv is None or inv.is_stopped or not self._inv_repo.atomic_deduct(order.room_type_id, d, delta):
                        raise InsufficientInventoryError(f"{d.isoformat()} 库存不足或已停售，修改失败")
            for d in all_dates:
                delta = new_qty.get(d, 0) - old_qty.get(d, 0)
                if delta < 0:
                    self._inv.release_nights(order.room_type_id, [d], -delta)

            new_nights = []
            for d in new_dates:
                price = old_map[d].unit_price if d in old_map else self._inv_repo.get_by_date(order.room_type_id, d).price
                new_nights.append(OrderNight(order.order_no, d, rc, price))

            order.adults_per_room, order.children_per_room, order.guest_name, order.guest_phone = adults, children, g_name, g_phone
            order.modify_terms(check_in, check_out, rc, new_nights, now)
            self._order_repo.update(order, replace_nights=True)
            self._audit.record(
                operator=actor, operation_type="ORDER_MODIFY", target_type="ORDER", target_id=order_no,
                hotel_id=order.hotel_id, before_value=before,
                after_value={"check_in": check_in.isoformat(), "check_out": check_out.isoformat(),
                             "room_count": rc, "total_amount": str(order.total_amount)},
            )

        self._msg.notify_hotel_staff(
            order.hotel_id, "顾客修改了预订订单",
            f"订单 {order_no} 已修改为 {order.check_in_date} 至 {order.check_out_date}（{order.room_count} 间），状态保持「{order.status.value}」。",
            related_order_no=order_no,
        )
        return order

    def cancel_order(self, actor: Account, order_no: str, reason: str = "") -> Order:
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
                    raise AuthorizationError("已超过入住日前一天 18:00 免费取消时限，请联系酒店工作人员协助取消")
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

            before = order.status.value
            order.cancel(final_reason, now)
            self._inv.release_nights(order.room_type_id, [n.stay_date for n in order.nights], order.room_count)
            self._order_repo.update(order)
            self._audit.record(
                operator=actor, operation_type="ORDER_CANCEL", target_type="ORDER", target_id=order_no,
                hotel_id=order.hotel_id, before_value={"status": before},
                after_value={"status": order.status.value, "reason": final_reason},
            )

        if isinstance(actor, Customer):
            self._msg.notify_hotel_staff(order.hotel_id, "顾客取消了预订订单", f"订单 {order_no} 已被顾客取消，原因：{final_reason}。", related_order_no=order_no)
        else:
            self._msg.send(order.customer_id, "您的预订订单已被酒店取消", f"订单 {order_no} 已由酒店取消，原因：{final_reason}。", related_order_no=order_no)
        return order

    def _enrich(self, order: Order, *, mask_phone_num: bool) -> dict[str, Any]:
        data = order.to_dict(mask_guest_phone=mask_phone_num)
        h, rt = self._hotel_repo.get_hotel(order.hotel_id), self._hotel_repo.get_room_type(order.room_type_id)
        data.update(hotel_name=h.name if h else "", hotel_city=h.city if h else "",
                    room_type_name=rt.name if rt else "", bed_type=rt.bed_type if rt else "")
        return data

    def list_orders(
        self,
        actor: Account,
        *,
        status: OrderStatus | None = None,
        hotel_id: int | None = None,
        check_in_date: date | None = None,
        keyword: str | None = None,
    ) -> list[dict[str, Any]]:
        if isinstance(actor, Customer):
            orders = self._order_repo.list_orders(customer_id=actor.account_id, status=status, check_in_date=check_in_date, keyword=keyword)
            return [self._enrich(o, mask_phone_num=False) for o in orders]
        if isinstance(actor, Staff):
            if hotel_id is not None and hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限查看其他酒店的订单")
            orders = self._order_repo.list_orders(hotel_id=actor.hotel_id, status=status, check_in_date=check_in_date, keyword=keyword)
            return [self._enrich(o, mask_phone_num=True) for o in orders]
        if isinstance(actor, PlatformAdmin):
            orders = self._order_repo.list_orders(hotel_id=hotel_id, status=status, check_in_date=check_in_date, keyword=keyword)
            return [self._enrich(o, mask_phone_num=True) for o in orders]
        raise AuthorizationError("无权限查看订单")

    def get_order_detail(self, actor: Account, order_no: str) -> dict[str, Any]:
        order = self._order_repo.get_by_order_no(order_no)
        if order is None:
            raise NotFoundError("订单不存在")
        if (isinstance(actor, Customer) and order.customer_id != actor.account_id) or (
            isinstance(actor, Staff) and order.hotel_id != actor.hotel_id
        ):
            raise AuthorizationError("无权限查看该订单")
        return self._enrich(order, mask_phone_num=False)

    def get_hotel_dashboard_stats(self, actor: Account, target_date: date | None = None) -> dict[str, Any]:
        if not isinstance(actor, Staff) or actor.hotel_id is None:
            raise AuthorizationError("只有酒店工作人员可以查看工作台统计")
        stat_d = target_date or self._now().date()
        orders = self._order_repo.list_orders(hotel_id=actor.hotel_id)
        counts = {s.value: 0 for s in OrderStatus}
        for o in orders:
            counts[o.status.value] += 1
        summary = []
        for rt in self._hotel_repo.list_room_types(actor.hotel_id):
            assert rt.room_type_id is not None
            inv = self._inv_repo.get_by_date(rt.room_type_id, stat_d)
            summary.append({
                "room_type_id": rt.room_type_id, "room_type_name": rt.name, "total_rooms": rt.total_rooms,
                "available_count": inv.available_count if inv else 0, "sold_count": inv.sold_count if inv else 0,
                "remaining_count": inv.remaining() if inv else 0,
                "price": str(inv.price) if inv else str(rt.base_price), "is_stopped": inv.is_stopped if inv else False,
            })
        return {
            "date": stat_d.isoformat(),
            "order_counts": counts,
            "today_checkins": [self._enrich(o, mask_phone_num=True) for o in orders if o.status == OrderStatus.CONFIRMED and o.check_in_date == stat_d],
            "today_checkouts": [self._enrich(o, mask_phone_num=True) for o in orders if o.status == OrderStatus.CHECKED_IN and o.check_out_date == stat_d],
            "inventory_summary": summary,
        }
