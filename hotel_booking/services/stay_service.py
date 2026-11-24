"""入住与退房模块（UML 组件图: StayMod / REQ-014, REQ-015, REQ-016）。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from hotel_booking.config import (
    NowProvider,
    beijing_now,
    date_range_inclusive,
)
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import (
    HotelRepository,
    InventoryRepository,
    OrderRepository,
)
from hotel_booking.domain.account import Account, Staff
from hotel_booking.domain.enums import OrderStatus, RoomStatus
from hotel_booking.domain.hotel import Room
from hotel_booking.domain.order import Order
from hotel_booking.exceptions import (
    AuthorizationError,
    InvalidStateTransitionError,
    NotFoundError,
    ValidationError,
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
        self._inventory_repo = inventory_repo
        self._order_repo = order_repo
        self._inventory_service = inventory_service
        self._message_service = message_service
        self._audit_service = audit_service
        self._now = now_provider

    def check_in(
        self,
        actor: Account,
        order_no: str,
        room_numbers: list[str],
    ) -> Order:
        """办理入住：分配同房型空闲物理房间并联动更新订单与房间状态（UC12 / REQ-014）。"""
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以办理入住")
        now = self._now()
        today = now.date()

        with self._db.transaction():
            order = self._order_repo.get_by_order_no(order_no)
            if order is None:
                raise NotFoundError("订单不存在")
            if order.hotel_id != actor.hotel_id:
                raise AuthorizationError("无权限为其他酒店订单办理入住")

            order.validate_transition(OrderStatus.CHECKED_IN, "办理入住")
            if today < order.check_in_date:
                raise ValidationError(
                    f"入住日期为 {order.check_in_date.isoformat()}，入住日之前不能办理入住"
                )

            cleaned_numbers = [num.strip() for num in room_numbers if num.strip()]
            if len(cleaned_numbers) != order.room_count or len(set(cleaned_numbers)) != order.room_count:
                raise ValidationError(
                    f"需要分配 {order.room_count} 个不重复的房间号"
                )

            allocated_rooms: list[Room] = []
            for room_num in cleaned_numbers:
                room = self._hotel_repo.get_room_by_number(order.hotel_id, room_num)
                if room is None:
                    raise NotFoundError(f"房间号「{room_num}」不存在")
                if room.room_type_id != order.room_type_id:
                    raise ValidationError(
                        f"房间「{room_num}」不属于订单预订的房型，不能分配"
                    )
                if room.status != RoomStatus.AVAILABLE:
                    raise InvalidStateTransitionError(
                        f"房间「{room_num}」当前状态为「{room.status.value}」，不是空闲房间，不能分配"
                    )
                allocated_rooms.append(room)

            for room in allocated_rooms:
                assert room.room_id is not None
                self._hotel_repo.update_room_status(
                    room.room_id, RoomStatus.OCCUPIED, None
                )

            before_status = order.status.value
            order.status = OrderStatus.CHECKED_IN
            order.assigned_rooms = cleaned_numbers
            order.updated_at = now
            self._order_repo.update(order)

            self._audit_service.record(
                operator=actor,
                operation_type="ORDER_CHECK_IN",
                target_type="ORDER",
                target_id=order.order_no,
                hotel_id=order.hotel_id,
                before_value={"status": before_status},
                after_value={
                    "status": order.status.value,
                    "assigned_rooms": cleaned_numbers,
                },
            )
        return order

    def check_out(self, actor: Account, order_no: str) -> dict[str, Any]:
        """办理退房（支持提前退房释放未住日期库存，房间转为待清扫）（UC13 / REQ-015）。"""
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

            # 将已分配房间全部置为待清扫
            for room_num in order.assigned_rooms:
                room = self._hotel_repo.get_room_by_number(order.hotel_id, room_num)
                if room is not None and room.room_id is not None:
                    self._hotel_repo.update_room_status(
                        room.room_id, RoomStatus.DIRTY, None
                    )

            # 提前退房：释放未入住的剩余夜晚库存
            release_threshold = max(today, order.check_in_date + timedelta(days=1))
            released_dates = [
                night.stay_date
                for night in order.nights
                if night.stay_date >= release_threshold
            ]
            if released_dates:
                self._inventory_service.release_nights(
                    order.room_type_id, released_dates, order.room_count
                )

            before_status = order.status.value
            order.status = OrderStatus.COMPLETED
            order.actual_check_out_date = today
            order.updated_at = now
            self._order_repo.update(order)

            self._audit_service.record(
                operator=actor,
                operation_type="ORDER_CHECK_OUT",
                target_type="ORDER",
                target_id=order.order_no,
                hotel_id=order.hotel_id,
                before_value={"status": before_status},
                after_value={
                    "status": order.status.value,
                    "actual_check_out_date": today.isoformat(),
                    "released_dates": [d.isoformat() for d in released_dates],
                },
            )

        return {
            "order": order.to_dict(),
            "released_dates": [d.isoformat() for d in released_dates],
        }

    def update_room_status(
        self,
        actor: Account,
        room_id: int,
        target_status: RoomStatus,
        *,
        maintenance_end_date: date | None = None,
    ) -> dict[str, Any]:
        """工作人员维护物理房间状态及维修库存联动（UC14 / REQ-016）。"""
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以修改房间状态")
        now = self._now()
        today = now.date()

        room = self._hotel_repo.get_room(room_id)
        if room is None:
            raise NotFoundError("房间不存在")
        if room.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限修改其他酒店的房间状态")

        room.validate_manual_transition(target_status)

        if target_status == RoomStatus.MAINTENANCE:
            if maintenance_end_date is None:
                raise ValidationError("设为维修中时必须填写预计结束日期")
            if maintenance_end_date < today:
                raise ValidationError("预计维修结束日期不能早于今天")

        rt = self._hotel_repo.get_room_type(room.room_type_id)
        if rt is None:
            raise NotFoundError("房间所属房型不存在")

        before_status = room.status.value
        deducted_dates: list[str] = []
        insufficient_dates: list[str] = []
        restored_dates: list[str] = []

        with self._db.transaction():
            assert room.room_id is not None
            if target_status == RoomStatus.MAINTENANCE:
                assert maintenance_end_date is not None
                for inv_date in date_range_inclusive(today, maintenance_end_date):
                    ok = self._inventory_repo.decrement_available_for_maintenance(
                        room.room_id, room.room_type_id, inv_date
                    )
                    if ok:
                        deducted_dates.append(inv_date.isoformat())
                    else:
                        insufficient_dates.append(inv_date.isoformat())
                self._hotel_repo.update_room_status(
                    room.room_id, RoomStatus.MAINTENANCE, maintenance_end_date
                )
            elif (
                room.status == RoomStatus.MAINTENANCE
                and target_status == RoomStatus.AVAILABLE
            ):
                restored = self._inventory_repo.restore_available_from_maintenance(
                    room.room_id, room.room_type_id, today, rt.total_rooms
                )
                restored_dates = [d.isoformat() for d in restored]
                self._hotel_repo.update_room_status(
                    room.room_id, RoomStatus.AVAILABLE, None
                )
            else:
                self._hotel_repo.update_room_status(room.room_id, target_status, None)

            self._audit_service.record(
                operator=actor,
                operation_type="ROOM_STATUS_UPDATE",
                target_type="ROOM",
                target_id=f"{room.hotel_id}:{room.room_number}",
                hotel_id=room.hotel_id,
                before_value={"status": before_status},
                after_value={
                    "status": target_status.value,
                    "maintenance_end_date": (
                        maintenance_end_date.isoformat()
                        if maintenance_end_date
                        else None
                    ),
                    "deducted_dates": deducted_dates,
                    "insufficient_dates": insufficient_dates,
                    "restored_dates": restored_dates,
                },
            )

        if target_status == RoomStatus.MAINTENANCE:
            self._message_service.notify_hotel_staff(
                room.hotel_id,
                title=f"房间 {room.room_number} 已设为维修中",
                content=(
                    f"房间 {room.room_number}（{rt.name}）已设为维修中至 {maintenance_end_date}，"
                    f"维修期间该房间不可售。"
                ),
            )
            if insufficient_dates:
                self._message_service.notify_hotel_staff(
                    room.hotel_id,
                    title=f"房间 {room.room_number} 维修库存不足预警",
                    content=(
                        f"房间 {room.room_number} 维修期间以下日期剩余可售库存为 0，"
                        f"未能扣减，请店长尽快协调受影响订单：{', '.join(insufficient_dates)}。"
                    ),
                    managers_only=True,
                )

        updated_room = self._hotel_repo.get_room(room_id)
        assert updated_room is not None
        return {
            "room": updated_room.to_dict(),
            "deducted_dates": deducted_dates,
            "insufficient_dates": insufficient_dates,
            "restored_dates": restored_dates,
        }

    def list_rooms(
        self,
        actor: Account,
        *,
        room_type_id: int | None = None,
        status: RoomStatus | None = None,
    ) -> list[dict[str, Any]]:
        """工作人员查询本酒店房态看板列表。"""
        if not isinstance(actor, Staff) or actor.hotel_id is None:
            raise AuthorizationError("只有酒店工作人员可以查看房态看板")
        rooms = self._hotel_repo.list_rooms(
            actor.hotel_id, room_type_id=room_type_id, status=status
        )
        rt_map = {
            rt.room_type_id: rt.name
            for rt in self._hotel_repo.list_room_types(actor.hotel_id)
        }
        result: list[dict[str, Any]] = []
        for room in rooms:
            item = room.to_dict()
            item["room_type_name"] = rt_map.get(room.room_type_id, "")
            result.append(item)
        return result
