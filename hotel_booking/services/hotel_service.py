"""酒店与房型模块（UML 组件图: HotelMod / REQ-003, REQ-004, REQ-017）。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import secrets
from typing import Any

from hotel_booking.config import (
    CLOSURE_HANDLE_HOURS,
    NowProvider,
    beijing_now,
    cancel_cutoff_time,
    format_dt,
)
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import (
    HotelRepository,
    OrderRepository,
)
from hotel_booking.domain.account import Account, Manager, PlatformAdmin, Staff
from hotel_booking.domain.enums import (
    HotelStatus,
    OrderStatus,
    RoomStatus,
    StaffRole,
)
from hotel_booking.domain.hotel import ClosureRecord, Hotel, Room, RoomType
from hotel_booking.domain.order import Order
from hotel_booking.exceptions import (
    AuthorizationError,
    ConflictError,
    InvalidStateTransitionError,
    NotFoundError,
    ValidationError,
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
        self._auth_service = auth_service
        self._inventory_service = inventory_service
        self._message_service = message_service
        self._audit_service = audit_service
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
        """酒店方无需登录提交入驻申请（REQ-003）。"""
        if not name.strip() or not city.strip() or not address.strip():
            raise ValidationError("酒店名称、城市和地址不能为空")
        if not 1 <= star_rating <= 5:
            raise ValidationError("酒店星级必须在 1 到 5 之间")
        if not contact_name.strip() or not contact_phone.strip():
            raise ValidationError("联系人姓名和手机号不能为空")

        hotel = Hotel(
            hotel_id=None,
            name=name.strip(),
            city=city.strip(),
            address=address.strip(),
            star_rating=star_rating,
            status=HotelStatus.PENDING_REVIEW,
            phone=phone.strip() or contact_phone.strip(),
            description=description.strip(),
            image_url=image_url.strip(),
            contact_name=contact_name.strip(),
            contact_phone=contact_phone.strip(),
            created_at=self._now(),
        )
        saved = self._hotel_repo.create_hotel(hotel)
        self._audit_service.record(
            operator=None,
            operator_role="APPLICANT",
            operation_type="HOTEL_APPLY",
            target_type="HOTEL",
            target_id=str(saved.hotel_id),
            hotel_id=saved.hotel_id,
            after_value=saved.to_dict(),
        )
        self._message_service.notify_platform_admins(
            title="新的酒店入驻申请待审核",
            content=f"酒店「{saved.name}」（{saved.city}）已提交入驻申请，联系人：{saved.contact_name}。",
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
        """平台管理员审核酒店入驻（UC21 / REQ-003）。

        审核通过时自动为联系人创建店长账号；审核不通过必须填写原因。
        """
        if not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("只有平台管理员可以审核酒店入驻")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        if hotel.status != HotelStatus.PENDING_REVIEW:
            raise InvalidStateTransitionError(
                f"酒店当前状态为「{hotel.status.value}」，无法执行入驻审核"
            )
        if not approved and not reject_reason.strip():
            raise ValidationError("审核不通过时必须填写驳回原因")

        before = {"status": hotel.status.value, "reject_reason": hotel.reject_reason}
        created_manager = None
        initial_password = None

        with self._db.transaction():
            if approved:
                hotel.status = HotelStatus.OPEN
                hotel.reject_reason = ""
                self._hotel_repo.update_hotel(hotel)
                username = (
                    manager_username.strip()
                    if manager_username and manager_username.strip()
                    else hotel.contact_phone or f"mgr_hotel_{hotel.hotel_id}"
                )
                initial_password = manager_password or f"Mgr{secrets.token_hex(3)}!"
                created_manager = self._auth_service.create_staff_account(
                    actor,
                    hotel_id=hotel_id,
                    username=username,
                    name=hotel.contact_name or f"{hotel.name}店长",
                    phone=hotel.contact_phone,
                    password=initial_password,
                    role=StaffRole.MANAGER,
                )
            else:
                hotel.status = HotelStatus.TAKEN_DOWN
                hotel.reject_reason = reject_reason.strip()
                self._hotel_repo.update_hotel(hotel)

            self._audit_service.record(
                operator=actor,
                operation_type="HOTEL_APPROVE" if approved else "HOTEL_REJECT",
                target_type="HOTEL",
                target_id=str(hotel_id),
                hotel_id=hotel_id,
                before_value=before,
                after_value={
                    "status": hotel.status.value,
                    "reject_reason": hotel.reject_reason,
                },
            )

        result: dict[str, Any] = {"hotel": hotel.to_dict()}
        if created_manager is not None:
            result["manager_account"] = created_manager.to_dict()
            result["initial_password"] = initial_password
        return result

    def takedown_hotel(self, actor: Account, hotel_id: int, reason: str) -> Hotel:
        """平台管理员下架违规酒店（UC22 / REQ-003）。"""
        if not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("只有平台管理员可以下架酒店")
        if not reason.strip():
            raise ValidationError("下架酒店必须填写原因")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        if hotel.status not in {HotelStatus.OPEN, HotelStatus.TEMPORARILY_CLOSED}:
            raise InvalidStateTransitionError(
                f"酒店当前状态为「{hotel.status.value}」，无法下架"
            )

        before_status = hotel.status.value
        hotel.status = HotelStatus.TAKEN_DOWN
        hotel.reject_reason = reason.strip()
        self._hotel_repo.update_hotel(hotel)
        self._audit_service.record(
            operator=actor,
            operation_type="HOTEL_TAKEDOWN",
            target_type="HOTEL",
            target_id=str(hotel_id),
            hotel_id=hotel_id,
            before_value={"status": before_status},
            after_value={"status": hotel.status.value, "reason": reason.strip()},
        )
        self._message_service.notify_hotel_staff(
            hotel_id,
            title="酒店已下架通知",
            content=f"您的酒店「{hotel.name}」已被平台管理员下架，原因：{reason.strip()}。",
        )
        return hotel

    def restore_hotel(self, actor: Account, hotel_id: int) -> Hotel:
        """平台管理员恢复已下架酒店（REQ-003：店长不能自行恢复）。"""
        if not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("只有平台管理员可以恢复已下架酒店")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        if hotel.status != HotelStatus.TAKEN_DOWN:
            raise InvalidStateTransitionError(
                f"酒店当前状态为「{hotel.status.value}」，无需恢复"
            )

        hotel.status = HotelStatus.OPEN
        hotel.reject_reason = ""
        self._hotel_repo.update_hotel(hotel)
        self._audit_service.record(
            operator=actor,
            operation_type="HOTEL_RESTORE",
            target_type="HOTEL",
            target_id=str(hotel_id),
            hotel_id=hotel_id,
            before_value={"status": HotelStatus.TAKEN_DOWN.value},
            after_value={"status": hotel.status.value},
        )
        return hotel

    def update_hotel_info(
        self,
        actor: Account,
        hotel_id: int,
        *,
        name: str | None = None,
        city: str | None = None,
        address: str | None = None,
        star_rating: int | None = None,
        phone: str | None = None,
        description: str | None = None,
        image_url: str | None = None,
    ) -> Hotel:
        """店长维护本酒店基本信息（UC15 / REQ-004）。"""
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以修改酒店信息")
        if actor.hotel_id != hotel_id:
            raise AuthorizationError("无权限修改其他酒店的信息")
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")

        before = hotel.to_dict()
        if name is not None and name.strip():
            hotel.name = name.strip()
        if city is not None and city.strip():
            hotel.city = city.strip()
        if address is not None and address.strip():
            hotel.address = address.strip()
        if star_rating is not None:
            if not 1 <= star_rating <= 5:
                raise ValidationError("星级必须在 1 到 5 之间")
            hotel.star_rating = star_rating
        if phone is not None:
            hotel.phone = phone.strip()
        if description is not None:
            hotel.description = description.strip()
        if image_url is not None:
            hotel.image_url = image_url.strip()

        self._hotel_repo.update_hotel(hotel)
        self._audit_service.record(
            operator=actor,
            operation_type="HOTEL_UPDATE",
            target_type="HOTEL",
            target_id=str(hotel_id),
            hotel_id=hotel_id,
            before_value=before,
            after_value=hotel.to_dict(),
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
        """店长新增房型、生成物理房间并初始化默认 90 天库存（REQ-004, REQ-005）。"""
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以维护房型")
        if actor.hotel_id != hotel_id:
            raise AuthorizationError("无权限维护其他酒店的房型")
        if not name.strip() or not bed_type.strip():
            raise ValidationError("房型名称和床型不能为空")
        if max_occupancy < 1 or total_rooms < 1:
            raise ValidationError("最多可住人数和房间总数必须大于 0")
        if base_price <= Decimal("0"):
            raise ValidationError("基础房价必须大于 0")

        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")

        with self._db.transaction():
            rt = RoomType(
                room_type_id=None,
                hotel_id=hotel_id,
                name=name.strip(),
                bed_type=bed_type.strip(),
                max_occupancy=max_occupancy,
                total_rooms=total_rooms,
                area_sqm=area_sqm,
                breakfast_included=breakfast_included,
                base_price=base_price,
            )
            saved_rt = self._hotel_repo.create_room_type(rt)
            assert saved_rt.room_type_id is not None

            generated_numbers = room_numbers or [
                f"{saved_rt.room_type_id}{idx:02d}"
                for idx in range(1, total_rooms + 1)
            ]
            if len(generated_numbers) != total_rooms:
                raise ValidationError(
                    f"提供的房间号数量（{len(generated_numbers)}）与房间总数（{total_rooms}）不一致"
                )
            created_rooms: list[Room] = []
            for num in generated_numbers:
                clean_num = num.strip()
                if self._hotel_repo.get_room_by_number(hotel_id, clean_num) is not None:
                    raise ConflictError(f"房间号「{clean_num}」已存在")
                created_rooms.append(
                    self._hotel_repo.create_room(
                        Room(
                            room_id=None,
                            room_type_id=saved_rt.room_type_id,
                            hotel_id=hotel_id,
                            room_number=clean_num,
                            status=RoomStatus.AVAILABLE,
                        )
                    )
                )

            self._inventory_service.initialize_default_inventory(
                saved_rt.room_type_id, total_rooms, base_price
            )
            self._audit_service.record(
                operator=actor,
                operation_type="ROOM_TYPE_CREATE",
                target_type="ROOM_TYPE",
                target_id=str(saved_rt.room_type_id),
                hotel_id=hotel_id,
                after_value=saved_rt.to_dict(),
            )
        return saved_rt, created_rooms

    def update_room_type(
        self,
        actor: Account,
        room_type_id: int,
        *,
        name: str | None = None,
        bed_type: str | None = None,
        max_occupancy: int | None = None,
        area_sqm: int | None = None,
        breakfast_included: bool | None = None,
        base_price: Decimal | None = None,
    ) -> RoomType:
        """店长更新房型信息（REQ-004）。"""
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以修改房型信息")
        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        if rt.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限修改其他酒店的房型")

        before = rt.to_dict()
        if name is not None and name.strip():
            rt.name = name.strip()
        if bed_type is not None and bed_type.strip():
            rt.bed_type = bed_type.strip()
        if max_occupancy is not None:
            if max_occupancy < 1:
                raise ValidationError("最多可住人数必须大于 0")
            rt.max_occupancy = max_occupancy
        if area_sqm is not None and area_sqm > 0:
            rt.area_sqm = area_sqm
        if breakfast_included is not None:
            rt.breakfast_included = breakfast_included
        if base_price is not None:
            if base_price <= Decimal("0"):
                raise ValidationError("基础房价必须大于 0")
            rt.base_price = base_price

        self._hotel_repo.update_room_type(rt)
        self._audit_service.record(
            operator=actor,
            operation_type="ROOM_TYPE_UPDATE",
            target_type="ROOM_TYPE",
            target_id=str(room_type_id),
            hotel_id=rt.hotel_id,
            before_value=before,
            after_value=rt.to_dict(),
        )
        return rt

    def set_temporary_closure(
        self,
        actor: Account,
        *,
        hotel_id: int,
        start_date: date,
        end_date: date,
        reason: str,
    ) -> dict[str, Any]:
        """店长设置临时停业并识别/自动取消超期受影响订单（UC19 / REQ-017）。"""
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以设置临时停业")
        if actor.hotel_id != hotel_id:
            raise AuthorizationError("无权限为其他酒店设置临时停业")
        if end_date < start_date:
            raise ValidationError("停业结束日期不能早于开始日期")
        if not reason.strip():
            raise ValidationError("设置临时停业必须填写原因")

        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        if hotel.status not in {HotelStatus.OPEN, HotelStatus.TEMPORARILY_CLOSED}:
            raise InvalidStateTransitionError(
                f"酒店当前状态为「{hotel.status.value}」，不能设置临时停业"
            )

        now = self._now()
        today = now.date()
        closure = ClosureRecord(
            closure_id=None,
            hotel_id=hotel_id,
            start_date=start_date,
            end_date=end_date,
            reason=reason.strip(),
            created_at=now,
        )

        pending_affected: list[dict[str, Any]] = []
        auto_cancelled: list[Order] = []

        with self._db.transaction():
            saved_closure = self._hotel_repo.create_closure(closure)
            if start_date <= today <= end_date and hotel.status == HotelStatus.OPEN:
                hotel.status = HotelStatus.TEMPORARILY_CLOSED
                self._hotel_repo.update_hotel(hotel)

            active_orders = self._order_repo.list_orders(
                hotel_id=hotel_id,
                statuses=[OrderStatus.PENDING, OrderStatus.CONFIRMED],
            )
            for order in active_orders:
                if not saved_closure.overlaps(order.check_in_date, order.check_out_date):
                    continue
                deadline = min(
                    now + timedelta(hours=CLOSURE_HANDLE_HOURS),
                    cancel_cutoff_time(order.check_in_date),
                )
                if now >= deadline:
                    self._auto_cancel_closure_order(order, hotel, now)
                    auto_cancelled.append(order)
                else:
                    pending_affected.append(
                        {
                            "order": order.to_dict(mask_guest_phone=True),
                            "handle_deadline": format_dt(deadline),
                        }
                    )

            self._audit_service.record(
                operator=actor,
                operation_type="HOTEL_CLOSURE_SET",
                target_type="CLOSURE_RECORD",
                target_id=str(saved_closure.closure_id),
                hotel_id=hotel_id,
                after_value={
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "reason": reason.strip(),
                    "auto_cancelled_count": len(auto_cancelled),
                    "pending_affected_count": len(pending_affected),
                },
            )

        return {
            "closure": saved_closure.to_dict(),
            "hotel_status": hotel.status.value,
            "affected_orders": pending_affected,
            "auto_cancelled_orders": [item.to_dict() for item in auto_cancelled],
        }

    def _auto_cancel_closure_order(
        self, order: Order, hotel: Hotel, now: Any
    ) -> None:
        """在事务中自动取消停业超期订单、释放库存并通知三方（REQ-017）。"""
        before_status = order.status.value
        order.cancel("酒店临时停业", now)
        stay_dates = [night.stay_date for night in order.nights]
        self._inventory_service.release_nights(
            order.room_type_id, stay_dates, order.room_count
        )
        self._order_repo.update(order)
        self._audit_service.record(
            operator=None,
            operator_role="SYSTEM",
            operation_type="ORDER_CLOSURE_AUTO_CANCEL",
            target_type="ORDER",
            target_id=order.order_no,
            hotel_id=order.hotel_id,
            before_value={"status": before_status},
            after_value={"status": order.status.value, "reason": "酒店临时停业"},
        )
        msg_content = (
            f"因酒店「{hotel.name}」临时停业且已超处理期限，订单 {order.order_no} "
            f"（{order.check_in_date} 至 {order.check_out_date}）已由系统自动取消。"
        )
        self._message_service.send(
            order.customer_id,
            title="订单因酒店临时停业自动取消",
            content=msg_content,
            related_order_no=order.order_no,
        )
        self._message_service.notify_hotel_staff(
            order.hotel_id,
            title="停业受影响订单自动取消通知",
            content=msg_content,
            related_order_no=order.order_no,
        )
        self._message_service.notify_platform_admins(
            title="停业酒店超期订单自动取消通知",
            content=msg_content,
            related_order_no=order.order_no,
        )

    def list_closure_affected_orders(
        self, actor: Account, *, hotel_id: int | None = None
    ) -> list[dict[str, Any]]:
        """查询停业期间尚未处理的受影响订单（店长查本店，平台管理员可查全平台）。"""
        if isinstance(actor, Staff):
            if hotel_id is not None and hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限查看其他酒店的停业受影响订单")
            target_hotel_ids = [actor.hotel_id] if actor.hotel_id is not None else []
        elif isinstance(actor, PlatformAdmin):
            if hotel_id is not None:
                target_hotel_ids = [hotel_id]
            else:
                target_hotel_ids = [
                    h.hotel_id
                    for h in self._hotel_repo.list_hotels()
                    if h.hotel_id is not None
                ]
        else:
            raise AuthorizationError("当前角色无权限查看停业受影响订单")

        affected: list[dict[str, Any]] = []
        seen_orders: set[str] = set()
        for hid in target_hotel_ids:
            closures = self._hotel_repo.list_closures(hid)
            if not closures:
                continue
            orders = self._order_repo.list_orders(
                hotel_id=hid,
                statuses=[OrderStatus.PENDING, OrderStatus.CONFIRMED],
            )
            for order in orders:
                for closure in closures:
                    if closure.overlaps(order.check_in_date, order.check_out_date):
                        if order.order_no in seen_orders:
                            continue
                        seen_orders.add(order.order_no)
                        deadline = min(
                            closure.created_at + timedelta(hours=CLOSURE_HANDLE_HOURS),
                            cancel_cutoff_time(order.check_in_date),
                        )
                        affected.append(
                            {
                                "order": order.to_dict(mask_guest_phone=True),
                                "closure": closure.to_dict(),
                                "handle_deadline": format_dt(deadline),
                            }
                        )
        return affected

    def list_hotels(
        self,
        *,
        city: str | None = None,
        status: HotelStatus | None = None,
    ) -> list[Hotel]:
        """查询酒店列表。"""
        return self._hotel_repo.list_hotels(city=city, status=status)

    def get_hotel_detail(self, hotel_id: int) -> dict[str, Any]:
        """获取酒店详情、房型列表与停业记录。"""
        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("酒店不存在")
        room_types = self._hotel_repo.list_room_types(hotel_id)
        return {
            "hotel": hotel.to_dict(),
            "room_types": [rt.to_dict() for rt in room_types],
            "closures": [c.to_dict() for c in hotel.closures],
        }
