"""库存与价格模块（InventoryMod / REQ-005, 006, 007）。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from hotel_booking.config import INVENTORY_OPEN_DAYS, NowProvider, beijing_now, date_range_inclusive
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import (
    HotelRepository, InventoryRepository, ModifyRequestRepository,
)
from hotel_booking.domain.account import Account, Manager, Receptionist, Staff
from hotel_booking.domain.enums import ReviewStatus
from hotel_booking.domain.hotel import DailyInventory
from hotel_booking.domain.order import ModifyRequest
from hotel_booking.exceptions import (
    AuthorizationError, InsufficientInventoryError, NotFoundError, ValidationError,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.message_service import MessageService


class InventoryService:
    """每日库存/价格维护、原子扣减与释放、停售及前台修改申请审批服务。"""

    def __init__(
        self,
        db: DatabaseManager,
        hotel_repo: HotelRepository,
        inventory_repo: InventoryRepository,
        modify_req_repo: ModifyRequestRepository,
        message_service: MessageService,
        audit_service: AuditService,
        now_provider: NowProvider = beijing_now,
    ) -> None:
        self._db = db
        self._hotel_repo = hotel_repo
        self._inv_repo = inventory_repo
        self._req_repo = modify_req_repo
        self._msg = message_service
        self._audit = audit_service
        self._now = now_provider

    def initialize_default_inventory(
        self, room_type_id: int, total_rooms: int, base_price: Decimal, *, days: int = INVENTORY_OPEN_DAYS
    ) -> None:
        today = self._now().date()
        self._inv_repo.upsert_many_if_missing(
            DailyInventory(None, room_type_id, today + timedelta(days=i), total_rooms, 0, base_price, False)
            for i in range(days)
        )

    def get_inventory_calendar(
        self, actor: Account, room_type_id: int, start_date: date, end_date: date
    ) -> list[DailyInventory]:
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以查看房型库存日历")
        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        if rt.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限查看其他酒店的库存数据")
        if end_date < start_date:
            raise ValidationError("结束日期不能早于开始日期")
        return self._inv_repo.list_range(room_type_id, start_date, end_date)

    def _apply_changes(
        self,
        actor: Account,
        room_type_id: int,
        start_date: date,
        end_date: date,
        *,
        available_count: int | None = None,
        price: Decimal | None = None,
        is_stopped: bool | None = None,
        op_type: str = "INVENTORY_UPDATE",
    ) -> list[DailyInventory]:
        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        if end_date < start_date:
            raise ValidationError("结束日期不能早于开始日期")

        updated: list[DailyInventory] = []
        before_snap, after_snap = [], []
        with self._db.transaction():
            for d in date_range_inclusive(start_date, end_date):
                cur = self._inv_repo.get_by_date(room_type_id, d) or DailyInventory(
                    None, room_type_id, d, rt.total_rooms, 0, rt.base_price, False
                )
                before_snap.append(cur.to_dict())
                cand = DailyInventory(
                    cur.inventory_id, room_type_id, d,
                    cur.available_count if available_count is None else available_count,
                    cur.sold_count,
                    cur.price if price is None else price,
                    cur.is_stopped if is_stopped is None else is_stopped,
                )
                cand.validate_bounds(rt.total_rooms)
                saved = self._inv_repo.upsert(cand)
                updated.append(saved)
                after_snap.append(saved.to_dict())
            self._audit.record(
                operator=actor, operation_type=op_type, target_type="DAILY_INVENTORY",
                target_id=f"room_type:{room_type_id}", hotel_id=rt.hotel_id,
                before_value=before_snap, after_value=after_snap,
            )
        return updated

    def set_daily_inventory(
        self,
        actor: Account,
        room_type_id: int,
        start_date: date,
        end_date: date,
        *,
        available_count: int | None = None,
        price: Decimal | None = None,
    ) -> list[DailyInventory]:
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以直接修改每日库存与价格，前台请提交修改申请")
        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        if rt.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限修改其他酒店的库存或价格")
        if available_count is None and price is None:
            raise ValidationError("请至少提供可售数量或价格之一")
        return self._apply_changes(
            actor, room_type_id, start_date, end_date,
            available_count=available_count, price=price, op_type="INVENTORY_PRICE_SET",
        )

    def set_stop_sale(
        self, actor: Account, room_type_id: int, start_date: date, end_date: date, *, is_stopped: bool
    ) -> list[DailyInventory]:
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以设置房型停售")
        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        if rt.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限操作其他酒店的房型停售")
        return self._apply_changes(
            actor, room_type_id, start_date, end_date,
            is_stopped=is_stopped, op_type="STOP_SALE_SET" if is_stopped else "STOP_SALE_CLEAR",
        )

    def deduct_nights_atomic(self, room_type_id: int, dates: list[date], room_count: int) -> dict[date, Decimal]:
        """整单原子扣减多晚库存，任一晚不足则全部回滚（UC07）。"""
        if not dates or room_count <= 0:
            raise ValidationError("预订日期和间数无效")
        prices: dict[date, Decimal] = {}
        with self._db.transaction():
            for d in dates:
                inv = self._inv_repo.get_by_date(room_type_id, d)
                if inv is None or inv.is_stopped:
                    raise InsufficientInventoryError(f"{d.isoformat()} 房型已停售或未开放库存，无法预订")
                if not self._inv_repo.atomic_deduct(room_type_id, d, room_count):
                    raise InsufficientInventoryError(f"{d.isoformat()} 剩余库存不足，整单预订失败")
                prices[d] = inv.price
        return prices

    def release_nights(self, room_type_id: int, dates: list[date], room_count: int) -> None:
        if not dates or room_count <= 0:
            return
        with self._db.transaction():
            for d in dates:
                self._inv_repo.atomic_release(room_type_id, d, room_count)

    def submit_modify_request(
        self,
        actor: Account,
        *,
        room_type_id: int,
        request_type: str,
        target_start_date: date,
        target_end_date: date,
        proposed_price: Decimal | None = None,
        proposed_available: int | None = None,
        content: str = "",
        order_no: str | None = None,
    ) -> ModifyRequest:
        if not isinstance(actor, Receptionist):
            raise AuthorizationError("只有酒店前台需要提交价格/库存修改申请")
        rt = self._hotel_repo.get_room_type(room_type_id)
        if rt is None:
            raise NotFoundError("房型不存在")
        if rt.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限为其他酒店房型提交修改申请")
        if target_end_date < target_start_date:
            raise ValidationError("结束日期不能早于开始日期")
        if request_type not in {"PRICE", "INVENTORY", "BOTH"}:
            raise ValidationError("申请类型仅支持 PRICE、INVENTORY 或 BOTH")
        if proposed_price is None and proposed_available is None:
            raise ValidationError("请填写拟修改的价格或可售数量")
        if proposed_price is not None and proposed_price <= Decimal("0"):
            raise ValidationError("拟修改价格必须大于 0")
        if proposed_available is not None and proposed_available < 0:
            raise ValidationError("拟修改可售数量不能小于 0")

        assert actor.account_id is not None and actor.hotel_id is not None
        saved = self._req_repo.create(
            ModifyRequest(
                None, actor.hotel_id, room_type_id, actor.account_id, request_type,
                target_start_date, target_end_date, proposed_price, proposed_available,
                content.strip() or "前台提交价格/库存调整申请", ReviewStatus.PENDING,
                order_no=order_no, created_at=self._now(),
            )
        )
        self._audit.record(
            operator=actor, operation_type="MODIFY_REQUEST_SUBMIT", target_type="MODIFY_REQUEST",
            target_id=str(saved.request_id), hotel_id=actor.hotel_id, after_value=saved.to_dict(),
        )
        self._msg.notify_hotel_staff(
            actor.hotel_id, "新的价格/库存修改申请待审核",
            f"前台 {actor.name} 提交了房型「{rt.name}」（{target_start_date} 至 {target_end_date}）的修改申请。",
            managers_only=True,
        )
        return saved

    def review_modify_request(
        self, actor: Account, request_id: int, *, approved: bool, comment: str = ""
    ) -> ModifyRequest:
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以审核修改申请")
        req = self._req_repo.get_by_id(request_id)
        if req is None:
            raise NotFoundError("修改申请不存在")
        if req.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限审核其他酒店的修改申请")

        before = req.to_dict()
        assert actor.account_id is not None
        with self._db.transaction():
            req.review(approved, comment, actor.account_id, self._now())
            if approved:
                self._apply_changes(
                    actor, req.room_type_id, req.target_start_date, req.target_end_date,
                    available_count=req.proposed_available, price=req.proposed_price,
                    op_type="MODIFY_REQUEST_APPLY",
                )
            self._req_repo.update(req)
            self._audit.record(
                operator=actor,
                operation_type="MODIFY_REQUEST_APPROVE" if approved else "MODIFY_REQUEST_REJECT",
                target_type="MODIFY_REQUEST", target_id=str(req.request_id),
                hotel_id=req.hotel_id, before_value=before, after_value=req.to_dict(),
            )
        status_text = "已通过并生效" if approved else f"已驳回（原因：{req.review_comment}）"
        self._msg.send(req.applicant_id, "价格/库存修改申请审核结果", f"您提交的修改申请 #{req.request_id} {status_text}。")
        return req

    def list_modify_requests(self, actor: Account, *, status: ReviewStatus | None = None) -> list[ModifyRequest]:
        if not isinstance(actor, Staff) or actor.hotel_id is None:
            raise AuthorizationError("只有酒店工作人员可以查看修改申请")
        return self._req_repo.list_by_hotel(actor.hotel_id, status=status)
