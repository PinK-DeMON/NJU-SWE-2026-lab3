"""酒店与房型模块（HotelMod / REQ-003, 004, 017）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import secrets
from typing import Any

from hotel_booking.config import (
    CLOSURE_HANDLE_HOURS, NowProvider, beijing_now, cancel_cutoff_time, format_dt,
)
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import HotelRepository, OrderRepository
from hotel_booking.domain.account import Account, Manager, PlatformAdmin, Staff
from hotel_booking.domain.enums import HotelStatus, OrderStatus, RoomStatus, StaffRole
from hotel_booking.domain.hotel import ClosureRecord, Hotel, Room, RoomType
from hotel_booking.domain.order import Order
from hotel_booking.exceptions import (
    AuthorizationError, ConflictError, InvalidStateTransitionError, NotFoundError, ValidationError,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.auth_service import AuthService
from hotel_booking.services.inventory_service import InventoryService
from hotel_booking.services.message_service import MessageService


class HotelService:
    """酒店入驻申请与审核、酒店与房型维护、下架恢复与临时停业管理服务。"""

    def __init__(
        self,
        db: DatabaseManager,
        hotel_repo: HotelRepository,
        order_repo: OrderRepository,
        auth_service: AuthService,
        inventory_service: InventoryService,
        message_service: MessageService,
        audit_service: AuditService,
        now_provider: NowProvider = beijing_now,
    ) -> None:
        self._db = db
        self._hotel_repo = hotel_repo
        self._order_repo = order_repo
        self._auth = auth_service
        self._inv = inventory_service
        self._msg = message_service
        self._audit = audit_service
        self._now = now_provider

    def apply_for_onboarding(
        self,
        *,
        name: str,
        city: str,
        address: str,
        star_rating: int,
        contact_name: str,
        contact_phone: str,
        phone: str = "",
        description: str = "",
        image_url: str = "",
    ) -> Hotel:
        if not name.strip() or not city.strip() or not address.strip():
            raise ValidationError("酒店名称、城市和地址不能为空")
        if not 1 <= star_rating <= 5:
            raise ValidationError("酒店星级必须在 1 到 5 之间")
        if not contact_name.strip() or not contact_phone.strip():
            raise ValidationError("联系人姓名和手机号不能为空")

        saved = self._hotel_repo.create_hotel(
            Hotel(
                None, name.strip(), city.strip(), address.strip(), star_rating,
                HotelStatus.PENDING_REVIEW, phone.strip() or contact_phone.strip(),
                description.strip(), image_url.strip(), contact_name.strip(),
                contact_phone.strip(), created_at=self._now(),
            )
        )
        self._audit.record(
            operator=None, operator_role="APPLICANT", operation_type="HOTEL_APPLY",
            target_type="HOTEL", target_id=str(saved.hotel_id), hotel_id=saved.hotel_id, after_value=saved.to_dict(),
        )
        self._msg.notify_platform_admins(
            "新的酒店入驻申请待审核", f"酒店「{saved.name}」（{saved.city}）已提交入驻申请，联系人：{saved.contact_name}。"
        )
        return saved

    def review_onboarding(
        self,
        actor: Account,
        hotel_id: int,
        *,
        approved: bool,
        reject_reason: str = "",
        manager_username: str | None = None,
        manager_password: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("只有平台管理员可以审核酒店入驻")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        if hotel.status != HotelStatus.PENDING_REVIEW:
            raise InvalidStateTransitionError(f"酒店当前状态为「{hotel.status.value}」，无法执行入驻审核")
        if not approved and not reject_reason.strip():
            raise ValidationError("审核不通过时必须填写驳回原因")

        before = {"status": hotel.status.value, "reject_reason": hotel.reject_reason}
        manager_acc, init_pwd = None, None
        with self._db.transaction():
            if approved:
                hotel.status, hotel.reject_reason = HotelStatus.OPEN, ""
                self._hotel_repo.update_hotel(hotel)
                u = manager_username.strip() if manager_username and manager_username.strip() else (hotel.contact_phone or f"mgr_hotel_{hotel_id}")
                init_pwd = manager_password or f"Mgr{secrets.token_hex(3)}!"
                manager_acc = self._auth.create_staff_account(
                    actor, hotel_id=hotel_id, username=u, name=hotel.contact_name or f"{hotel.name}店长",
                    phone=hotel.contact_phone, password=init_pwd, role=StaffRole.MANAGER,
                )
            else:
                hotel.status, hotel.reject_reason = HotelStatus.TAKEN_DOWN, reject_reason.strip()
                self._hotel_repo.update_hotel(hotel)
            self._audit.record(
                operator=actor, operation_type="HOTEL_APPROVE" if approved else "HOTEL_REJECT",
                target_type="HOTEL", target_id=str(hotel_id), hotel_id=hotel_id,
                before_value=before, after_value={"status": hotel.status.value, "reject_reason": hotel.reject_reason},
            )
        res: dict[str, Any] = {"hotel": hotel.to_dict()}
        if manager_acc is not None:
            res.update(manager_account=manager_acc.to_dict(), initial_password=init_pwd)
        return res

    def takedown_hotel(self, actor: Account, hotel_id: int, reason: str) -> Hotel:
        if not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("只有平台管理员可以下架酒店")
        if not reason.strip():
            raise ValidationError("下架酒店必须填写原因")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        if hotel.status not in {HotelStatus.OPEN, HotelStatus.TEMPORARILY_CLOSED}:
            raise InvalidStateTransitionError(f"酒店当前状态为「{hotel.status.value}」，无法下架")
        before = hotel.status.value
        hotel.status, hotel.reject_reason = HotelStatus.TAKEN_DOWN, reason.strip()
        self._hotel_repo.update_hotel(hotel)
        self._audit.record(
            operator=actor, operation_type="HOTEL_TAKEDOWN", target_type="HOTEL", target_id=str(hotel_id),
            hotel_id=hotel_id, before_value={"status": before}, after_value={"status": hotel.status.value, "reason": hotel.reject_reason},
        )
        self._msg.notify_hotel_staff(hotel_id, "酒店已下架通知", f"酒店「{hotel.name}」已被平台下架，原因：{hotel.reject_reason}。")
        return hotel

    def restore_hotel(self, actor: Account, hotel_id: int) -> Hotel:
        if not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("只有平台管理员可以恢复已下架酒店")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        if hotel.status != HotelStatus.TAKEN_DOWN:
            raise InvalidStateTransitionError(f"酒店当前状态为「{hotel.status.value}」，无需恢复")
        hotel.status, hotel.reject_reason = HotelStatus.OPEN, ""
        self._hotel_repo.update_hotel(hotel)
        self._audit.record(
            operator=actor, operation_type="HOTEL_RESTORE", target_type="HOTEL", target_id=str(hotel_id),
            hotel_id=hotel_id, before_value={"status": HotelStatus.TAKEN_DOWN.value}, after_value={"status": hotel.status.value},
        )
        return hotel

    def update_hotel_info(self, actor: Account, hotel_id: int, **fields: Any) -> Hotel:
        if not isinstance(actor, Manager) or actor.hotel_id != hotel_id:
            raise AuthorizationError("只有本酒店店长可以修改酒店信息")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        before = hotel.to_dict()
        for key in ("name", "city", "address", "phone", "description", "image_url"):
            val = fields.get(key)
            if val is not None and (key in {"phone", "description", "image_url"} or str(val).strip()):
                setattr(hotel, key, str(val).strip())
        if fields.get("star_rating") is not None:
            if not 1 <= int(fields["star_rating"]) <= 5:
                raise ValidationError("星级必须在 1 到 5 之间")
            hotel.star_rating = int(fields["star_rating"])
        self._hotel_repo.update_hotel(hotel)
        self._audit.record(
            operator=actor, operation_type="HOTEL_UPDATE", target_type="HOTEL",
            target_id=str(hotel_id), hotel_id=hotel_id, before_value=before, after_value=hotel.to_dict(),
        )
        return hotel

    def create_room_type(
        self,
        actor: Account,
        *,
        hotel_id: int,
        name: str,
        bed_type: str,
        max_occupancy: int,
        total_rooms: int,
        base_price: Decimal,
        area_sqm: int = 30,
        breakfast_included: bool = False,
        room_numbers: list[str] | None = None,
    ) -> tuple[RoomType, list[Room]]:
        if not isinstance(actor, Manager) or actor.hotel_id != hotel_id:
            raise AuthorizationError("只有本酒店店长可以维护房型")
        if not name.strip() or not bed_type.strip():
            raise ValidationError("房型名称和床型不能为空")
        if max_occupancy < 1 or total_rooms < 1 or base_price <= Decimal("0"):
            raise ValidationError("人数上限、房间总数和基础房价必须大于 0")
        if self._hotel_repo.get_hotel(hotel_id) is None:
            raise NotFoundError("酒店不存在")

        with self._db.transaction():
            rt = self._hotel_repo.create_room_type(
                RoomType(None, hotel_id, name.strip(), bed_type.strip(), max_occupancy,
                         total_rooms, area_sqm, breakfast_included, base_price)
            )
            assert rt.room_type_id is not None
            nums = room_numbers or [f"{rt.room_type_id}{i:02d}" for i in range(1, total_rooms + 1)]
            if len(nums) != total_rooms:
                raise ValidationError(f"房间号数量（{len(nums)}）与房间总数（{total_rooms}）不一致")
            rooms: list[Room] = []
            for num in nums:
                cn = num.strip()
                if self._hotel_repo.get_room_by_number(hotel_id, cn):
                    raise ConflictError(f"房间号「{cn}」已存在")
                rooms.append(self._hotel_repo.create_room(Room(None, rt.room_type_id, hotel_id, cn, RoomStatus.AVAILABLE)))
            self._inv.initialize_default_inventory(rt.room_type_id, total_rooms, base_price)
            self._audit.record(
                operator=actor, operation_type="ROOM_TYPE_CREATE", target_type="ROOM_TYPE",
                target_id=str(rt.room_type_id), hotel_id=hotel_id, after_value=rt.to_dict(),
            )
        return rt, rooms

    def update_room_type(self, actor: Account, room_type_id: int, **fields: Any) -> RoomType:
        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        if not isinstance(actor, Manager) or rt.hotel_id != actor.hotel_id:
            raise AuthorizationError("只有本酒店店长可以修改房型信息")
        before = rt.to_dict()
        for key in ("name", "bed_type"):
            if fields.get(key) and str(fields[key]).strip():
                setattr(rt, key, str(fields[key]).strip())
        if fields.get("max_occupancy") is not None:
            if int(fields["max_occupancy"]) < 1:
                raise ValidationError("最多可住人数必须大于 0")
            rt.max_occupancy = int(fields["max_occupancy"])
        if fields.get("area_sqm") is not None and int(fields["area_sqm"]) > 0:
            rt.area_sqm = int(fields["area_sqm"])
        if fields.get("breakfast_included") is not None:
            rt.breakfast_included = bool(fields["breakfast_included"])
        if fields.get("base_price") is not None:
            if fields["base_price"] <= Decimal("0"):
                raise ValidationError("基础房价必须大于 0")
            rt.base_price = fields["base_price"]
        self._hotel_repo.update_room_type(rt)
        self._audit.record(
            operator=actor, operation_type="ROOM_TYPE_UPDATE", target_type="ROOM_TYPE",
            target_id=str(room_type_id), hotel_id=rt.hotel_id, before_value=before, after_value=rt.to_dict(),
        )
        return rt

    def auto_cancel_closure_order(self, order: Order, hotel: Hotel, now: datetime) -> None:
        """公共停业超期自动取消逻辑（供设置停业与定时调度器复用，通知三方）。"""
        before = order.status.value
        order.cancel("酒店临时停业", now)
        self._inv.release_nights(order.room_type_id, [n.stay_date for n in order.nights], order.room_count)
        self._order_repo.update(order)
        self._audit.record(
            operator=None, operator_role="SYSTEM", operation_type="ORDER_CLOSURE_AUTO_CANCEL",
            target_type="ORDER", target_id=order.order_no, hotel_id=order.hotel_id,
            before_value={"status": before}, after_value={"status": order.status.value, "reason": "酒店临时停业"},
        )
        notice = f"因酒店「{hotel.name}」临时停业且已超处理期限，订单 {order.order_no} 已由系统自动取消并释放库存。"
        self._msg.send(order.customer_id, "订单因酒店临时停业自动取消", notice, related_order_no=order.order_no)
        self._msg.notify_hotel_staff(order.hotel_id, "停业订单超期自动取消通知", notice, related_order_no=order.order_no)
        self._msg.notify_platform_admins("停业酒店超期订单自动取消通知", notice, related_order_no=order.order_no)

    def set_temporary_closure(
        self, actor: Account, *, hotel_id: int, start_date: date, end_date: date, reason: str
    ) -> dict[str, Any]:
        if not isinstance(actor, Manager) or actor.hotel_id != hotel_id:
            raise AuthorizationError("只有本酒店店长可以设置临时停业")
        if end_date < start_date or not reason.strip():
            raise ValidationError("停业日期范围无效或未填写原因")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        if hotel.status not in {HotelStatus.OPEN, HotelStatus.TEMPORARILY_CLOSED}:
            raise InvalidStateTransitionError(f"酒店当前状态为「{hotel.status.value}」，不能设置临时停业")

        now = self._now()
        affected, auto_cancelled = [], []
        with self._db.transaction():
            closure = self._hotel_repo.create_closure(ClosureRecord(None, hotel_id, start_date, end_date, reason.strip(), now))
            if start_date <= now.date() <= end_date and hotel.status == HotelStatus.OPEN:
                hotel.status = HotelStatus.TEMPORARILY_CLOSED
                self._hotel_repo.update_hotel(hotel)
            for order in self._order_repo.list_orders(hotel_id=hotel_id, statuses=[OrderStatus.PENDING, OrderStatus.CONFIRMED]):
                if not closure.overlaps(order.check_in_date, order.check_out_date):
                    continue
                deadline = min(now + timedelta(hours=CLOSURE_HANDLE_HOURS), cancel_cutoff_time(order.check_in_date))
                if now >= deadline:
                    self.auto_cancel_closure_order(order, hotel, now)
                    auto_cancelled.append(order)
                else:
                    affected.append({"order": order.to_dict(mask_guest_phone=True), "handle_deadline": format_dt(deadline)})
            self._audit.record(
                operator=actor, operation_type="HOTEL_CLOSURE_SET", target_type="CLOSURE_RECORD",
                target_id=str(closure.closure_id), hotel_id=hotel_id,
                after_value={"start_date": start_date.isoformat(), "end_date": end_date.isoformat(), "reason": reason.strip()},
            )
        return {
            "closure": closure.to_dict(),
            "hotel_status": hotel.status.value,
            "affected_orders": affected,
            "auto_cancelled_orders": [o.to_dict() for o in auto_cancelled],
        }

    def list_closure_affected_orders(self, actor: Account, *, hotel_id: int | None = None) -> list[dict[str, Any]]:
        if isinstance(actor, Staff):
            if hotel_id is not None and hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限查看其他酒店的停业受影响订单")
            hids = [actor.hotel_id] if actor.hotel_id is not None else []
        elif isinstance(actor, PlatformAdmin):
            hids = [hotel_id] if hotel_id is not None else [h.hotel_id for h in self._hotel_repo.list_hotels() if h.hotel_id]
        else:
            raise AuthorizationError("当前角色无权限查看停业受影响订单")

        affected, seen = [], set()
        for hid in hids:
            closures = self._hotel_repo.list_closures(hid)
            if not closures:
                continue
            for o in self._order_repo.list_orders(hotel_id=hid, statuses=[OrderStatus.PENDING, OrderStatus.CONFIRMED]):
                for c in closures:
                    if c.overlaps(o.check_in_date, o.check_out_date) and o.order_no not in seen:
                        seen.add(o.order_no)
                        dl = min(c.created_at + timedelta(hours=CLOSURE_HANDLE_HOURS), cancel_cutoff_time(o.check_in_date))
                        affected.append({"order": o.to_dict(mask_guest_phone=True), "closure": c.to_dict(), "handle_deadline": format_dt(dl)})
        return affected

    def list_hotels(self, *, city: str | None = None, status: HotelStatus | None = None) -> list[Hotel]:
        return self._hotel_repo.list_hotels(city=city, status=status)

    def get_hotel_detail(self, hotel_id: int) -> dict[str, Any]:
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        return {
            "hotel": hotel.to_dict(),
            "room_types": [rt.to_dict() for rt in self._hotel_repo.list_room_types(hotel_id)],
            "closures": [c.to_dict() for c in hotel.closures],
        }
