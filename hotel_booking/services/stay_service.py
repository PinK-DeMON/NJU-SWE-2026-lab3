"""入住与退房模块（StayMod / REQ-014, 015, 016）。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from hotel_booking.config import NowProvider, beijing_now, date_range_inclusive
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import HotelRepository, InventoryRepository, OrderRepository
from hotel_booking.domain.account import Account, Staff
from hotel_booking.domain.enums import OrderStatus, RoomStatus
from hotel_booking.domain.order import Order
from hotel_booking.exceptions import (
    AuthorizationError, InvalidStateTransitionError, NotFoundError, ValidationError,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.inventory_service import InventoryService
from hotel_booking.services.message_service import MessageService


class StayService:
    """办理入住、办理退房（含提前退房释库）及物理房间状态/维修管理服务。"""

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

    def check_in(self, actor: Account, order_no: str, room_numbers: list[str]) -> Order:
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以办理入住")
        now = self._now()
        with self._db.transaction():
            order = self._order_repo.get_by_order_no(order_no)
            if order is None:
                raise NotFoundError("订单不存在")
            if order.hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限为其他酒店订单办理入住")
            order.validate_transition(OrderStatus.CHECKED_IN, "办理入住")
            if now.date() < order.check_in_date:
                raise ValidationError(f"入住日期为 {order.check_in_date.isoformat()}，入住日之前不能办理入住")

            nums = [n.strip() for n in room_numbers if n.strip()]
            if len(nums) != order.room_count or len(set(nums)) != order.room_count:
                raise ValidationError(f"需要分配 {order.room_count} 个不重复的房间号")

            rooms = []
            for num in nums:
                room = self._hotel_repo.get_room_by_number(order.hotel_id, num)
                if room is None:
                    raise NotFoundError(f"房间号「{num}」不存在")
                if room.room_type_id != order.room_type_id:
                    raise ValidationError(f"房间「{num}」不属于订单预订的房型，不能分配")
                if room.status != RoomStatus.AVAILABLE:
                    raise InvalidStateTransitionError(f"房间「{num}」当前状态为「{room.status.value}」，不能分配")
                rooms.append(room)

            for room in rooms:
                assert room.room_id is not None
                self._hotel_repo.update_room_status(room.room_id, RoomStatus.OCCUPIED, None)
            before = order.status.value
            order.status, order.assigned_rooms, order.updated_at = OrderStatus.CHECKED_IN, nums, now
            self._order_repo.update(order)
            self._audit.record(
                operator=actor, operation_type="ORDER_CHECK_IN", target_type="ORDER", target_id=order_no,
                hotel_id=order.hotel_id, before_value={"status": before},
                after_value={"status": order.status.value, "assigned_rooms": nums},
            )
        return order

    def check_out(self, actor: Account, order_no: str) -> dict[str, Any]:
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以办理退房")
        now = self._now()
        today = now.date()
        with self._db.transaction():
            order = self._order_repo.get_by_order_no(order_no)
            if order is None:
                raise NotFoundError("订单不存在")
            if order.hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限为其他酒店订单办理退房")
            order.validate_transition(OrderStatus.COMPLETED, "办理退房")

            for num in order.assigned_rooms:
                room = self._hotel_repo.get_room_by_number(order.hotel_id, num)
                if room and room.room_id is not None:
                    self._hotel_repo.update_room_status(room.room_id, RoomStatus.DIRTY, None)

            threshold = max(today, order.check_in_date + timedelta(days=1))
            released = [n.stay_date for n in order.nights if n.stay_date >= threshold]
            if released:
                self._inv.release_nights(order.room_type_id, released, order.room_count)

            before = order.status.value
            order.status, order.actual_check_out_date, order.updated_at = OrderStatus.COMPLETED, today, now
            self._order_repo.update(order)
            self._audit.record(
                operator=actor, operation_type="ORDER_CHECK_OUT", target_type="ORDER", target_id=order_no,
                hotel_id=order.hotel_id, before_value={"status": before},
                after_value={"status": order.status.value, "actual_check_out_date": today.isoformat()},
            )
        return {"order": order.to_dict(), "released_dates": [d.isoformat() for d in released]}

    def update_room_status(
        self, actor: Account, room_id: int, target_status: RoomStatus, *, maintenance_end_date: date | None = None
    ) -> dict[str, Any]:
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以修改房间状态")
        today = self._now().date()
        room = self._hotel_repo.get_room(room_id)
        if room is None:
            raise NotFoundError("房间不存在")
        if room.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限修改其他酒店的房间状态")
        room.validate_manual_transition(target_status)

        if target_status == RoomStatus.MAINTENANCE and (maintenance_end_date is None or maintenance_end_date < today):
            raise ValidationError("设为维修中时必须填写不早于今天的预计结束日期")
        rt = self._hotel_repo.get_room_type(room.room_type_id)
        if rt is None:
            raise NotFoundError("房间所属房型不存在")

        before = room.status.value
        deducted, insufficient, restored = [], [], []
        with self._db.transaction():
            assert room.room_id is not None
            if target_status == RoomStatus.MAINTENANCE:
                assert maintenance_end_date is not None
                for d in date_range_inclusive(today, maintenance_end_date):
                    ok = self._inv_repo.decrement_available_for_maintenance(room.room_id, room.room_type_id, d)
                    (deducted if ok else insufficient).append(d.isoformat())
                self._hotel_repo.update_room_status(room.room_id, RoomStatus.MAINTENANCE, maintenance_end_date)
            elif room.status == RoomStatus.MAINTENANCE and target_status == RoomStatus.AVAILABLE:
                restored = [d.isoformat() for d in self._inv_repo.restore_available_from_maintenance(room.room_id, room.room_type_id, today, rt.total_rooms)]
                self._hotel_repo.update_room_status(room.room_id, RoomStatus.AVAILABLE, None)
            else:
                self._hotel_repo.update_room_status(room.room_id, target_status, None)
            self._audit.record(
                operator=actor, operation_type="ROOM_STATUS_UPDATE", target_type="ROOM",
                target_id=f"{room.hotel_id}:{room.room_number}", hotel_id=room.hotel_id,
                before_value={"status": before}, after_value={"status": target_status.value},
            )

        if target_status == RoomStatus.MAINTENANCE:
            self._msg.notify_hotel_staff(
                room.hotel_id, f"房间 {room.room_number} 已设为维修中",
                f"房间 {room.room_number}（{rt.name}）已设为维修中至 {maintenance_end_date}，维修期间不可售。",
            )
            if insufficient:
                self._msg.notify_hotel_staff(
                    room.hotel_id, f"房间 {room.room_number} 维修库存不足预警",
                    f"以下日期余量为 0 未能扣减，请店长协调受影响订单：{', '.join(insufficient)}。",
                    managers_only=True,
                )
        updated = self._hotel_repo.get_room(room_id)
        assert updated is not None
        return {"room": updated.to_dict(), "deducted_dates": deducted, "insufficient_dates": insufficient, "restored_dates": restored}

    def list_rooms(
        self, actor: Account, *, room_type_id: int | None = None, status: RoomStatus | None = None
    ) -> list[dict[str, Any]]:
        if not isinstance(actor, Staff) or actor.hotel_id is None:
            raise AuthorizationError("只有酒店工作人员可以查看房态看板")
        rt_map = {rt.room_type_id: rt.name for rt in self._hotel_repo.list_room_types(actor.hotel_id)}
        return [{**r.to_dict(), "room_type_name": rt_map.get(r.room_type_id, "")}
                for r in self._hotel_repo.list_rooms(actor.hotel_id, room_type_id=room_type_id, status=status)]
