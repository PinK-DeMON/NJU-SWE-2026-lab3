"""库存与价格模块（UML 组件图: InventoryMod / REQ-005, REQ-006, REQ-007）。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from hotel_booking.config import (
    INVENTORY_OPEN_DAYS,
    NowProvider,
    beijing_now,
    date_range_inclusive,
)
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import (
    HotelRepository,
    InventoryRepository,
    ModifyRequestRepository,
)
from hotel_booking.domain.account import Account, Manager, Receptionist, Staff
from hotel_booking.domain.enums import ReviewStatus
from hotel_booking.domain.hotel import DailyInventory
from hotel_booking.domain.order import ModifyRequest
from hotel_booking.exceptions import (
    AuthorizationError,
    InsufficientInventoryError,
    NotFoundError,
    ValidationError,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.message_service import MessageService


class InventoryService:
    """每日库存与价格管理、原子扣减/释放及前台修改申请审批服务。"""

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
        self._inventory_repo = inventory_repo
        self._modify_req_repo = modify_req_repo
        self._message_service = message_service
        self._audit_service = audit_service
        self._now = now_provider

    def initialize_default_inventory(
        self,
        room_type_id: int,
        total_rooms: int,
        base_price: Decimal,
        *,
        days: int = INVENTORY_OPEN_DAYS,
    ) -> None:
        """为新房型初始化默认 90 天每日库存与价格（REQ-005）。"""
        today = self._now().date()
        items = [
            DailyInventory(
                inventory_id=None,
                room_type_id=room_type_id,
                inv_date=today + timedelta(days=offset),
                available_count=total_rooms,
                sold_count=0,
                price=base_price,
                is_stopped=False,
            )
            for offset in range(days)
        ]
        self._inventory_repo.upsert_many_if_missing(items)

    def get_inventory_calendar(
        self,
        actor: Account,
        room_type_id: int,
        start_date: date,
        end_date: date,
    ) -> list[DailyInventory]:
        """工作人员查看本酒店房型在日期段内的每日库存与价格（REQ-021）。"""
        if not isinstance(actor, Staff):
            raise AuthorizationError("只有酒店工作人员可以查看房型库存日历")
        room_type = self._hotel_repo.get_room_type(room_type_id)
        if room_type is None:
            raise NotFoundError("房型不存在")
        if room_type.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限查看其他酒店的库存数据")
        if end_date < start_date:
            raise ValidationError("结束日期不能早于开始日期")
        return self._inventory_repo.list_range(room_type_id, start_date, end_date)

    def _apply_inventory_changes(
        self,
        actor: Account,
        room_type_id: int,
        start_date: date,
        end_date: date,
        *,
        available_count: int | None = None,
        price: Decimal | None = None,
        is_stopped: bool | None = None,
        operation_type: str = "INVENTORY_UPDATE",
    ) -> list[DailyInventory]:
        """内部事务化更新每日库存、价格或停售标记，严格校验库存边界。"""
        room_type = self._hotel_repo.get_room_type(room_type_id)
        if room_type is None:
            raise NotFoundError("房型不存在")
        if end_date < start_date:
            raise ValidationError("结束日期不能早于开始日期")

        dates = date_range_inclusive(start_date, end_date)
        updated: list[DailyInventory] = []
        before_snapshot: list[dict[str, object]] = []
        after_snapshot: list[dict[str, object]] = []

        with self._db.transaction():
            for inv_date in dates:
                existing = self._inventory_repo.get_by_date(room_type_id, inv_date)
                if existing is None:
                    existing = DailyInventory(
                        inventory_id=None,
                        room_type_id=room_type_id,
                        inv_date=inv_date,
                        available_count=room_type.total_rooms,
                        sold_count=0,
                        price=room_type.base_price,
                        is_stopped=False,
                    )
                before_snapshot.append(
                    {
                        "date": inv_date.isoformat(),
                        "available": existing.available_count,
                        "sold": existing.sold_count,
                        "price": str(existing.price),
                        "is_stopped": existing.is_stopped,
                    }
                )
                new_available = (
                    existing.available_count
                    if available_count is None
                    else available_count
                )
                new_price = existing.price if price is None else price
                new_stopped = (
                    existing.is_stopped if is_stopped is None else is_stopped
                )

                candidate = DailyInventory(
                    inventory_id=existing.inventory_id,
                    room_type_id=room_type_id,
                    inv_date=inv_date,
                    available_count=new_available,
                    sold_count=existing.sold_count,
                    price=new_price,
                    is_stopped=new_stopped,
                )
                candidate.validate_bounds(room_type.total_rooms)
                saved = self._inventory_repo.upsert(candidate)
                updated.append(saved)
                after_snapshot.append(
                    {
                        "date": inv_date.isoformat(),
                        "available": saved.available_count,
                        "sold": saved.sold_count,
                        "price": str(saved.price),
                        "is_stopped": saved.is_stopped,
                    }
                )

            self._audit_service.record(
                operator=actor,
                operation_type=operation_type,
                target_type="DAILY_INVENTORY",
                target_id=f"room_type:{room_type_id}",
                hotel_id=room_type.hotel_id,
                before_value=before_snapshot,
                after_value=after_snapshot,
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
        """店长设置单日或日期段的每日可售数量与价格（UC16 / REQ-005）。"""
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以直接修改每日库存与价格，前台请提交修改申请")
        room_type = self._hotel_repo.get_room_type(room_type_id)
        if room_type is None:
            raise NotFoundError("房型不存在")
        if room_type.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限修改其他酒店的库存或价格")
        if available_count is None and price is None:
            raise ValidationError("请至少提供可售数量或价格之一")
        return self._apply_inventory_changes(
            actor,
            room_type_id,
            start_date,
            end_date,
            available_count=available_count,
            price=price,
            operation_type="INVENTORY_PRICE_SET",
        )

    def set_stop_sale(
        self,
        actor: Account,
        room_type_id: int,
        start_date: date,
        end_date: date,
        *,
        is_stopped: bool,
    ) -> list[DailyInventory]:
        """店长设置或取消房型指定日期的停售状态（UC19 / REQ-007）。"""
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以设置房型停售")
        room_type = self._hotel_repo.get_room_type(room_type_id)
        if room_type is None:
            raise NotFoundError("房型不存在")
        if room_type.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限操作其他酒店的房型停售")
        return self._apply_inventory_changes(
            actor,
            room_type_id,
            start_date,
            end_date,
            is_stopped=is_stopped,
            operation_type="STOP_SALE_SET" if is_stopped else "STOP_SALE_CLEAR",
        )

    def deduct_nights_atomic(
        self, room_type_id: int, dates: list[date], room_count: int
    ) -> dict[date, Decimal]:
        """整单原子扣减多晚库存，任一晚不足则全部回滚（UC07 / UML 时序图-提交预订）。"""
        if not dates or room_count <= 0:
            raise ValidationError("预订日期和间数无效")
        prices: dict[date, Decimal] = {}
        with self._db.transaction():
            for inv_date in dates:
                inv = self._inventory_repo.get_by_date(room_type_id, inv_date)
                if inv is None or inv.is_stopped:
                    raise InsufficientInventoryError(
                        f"{inv_date.isoformat()} 房型已停售或未开放库存，无法预订"
                    )
                if not self._inventory_repo.atomic_deduct(
                    room_type_id, inv_date, room_count
                ):
                    raise InsufficientInventoryError(
                        f"{inv_date.isoformat()} 剩余库存不足，整单预订失败"
                    )
                prices[inv_date] = inv.price
        return prices

    def release_nights(
        self, room_type_id: int, dates: list[date], room_count: int
    ) -> None:
        """释放指定日期的已占用库存（UC08）。"""
        if not dates or room_count <= 0:
            return
        with self._db.transaction():
            for inv_date in dates:
                self._inventory_repo.atomic_release(room_type_id, inv_date, room_count)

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
        """前台提交价格/库存修改申请（UC17 / REQ-006）。"""
        if not isinstance(actor, Receptionist):
            raise AuthorizationError("只有酒店前台需要提交价格/库存修改申请")
        room_type = self._hotel_repo.get_room_type(room_type_id)
        if room_type is None:
            raise NotFoundError("房型不存在")
        if room_type.hotel_id != actor.hotel_id:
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
        req = ModifyRequest(
            request_id=None,
            hotel_id=actor.hotel_id,
            room_type_id=room_type_id,
            applicant_id=actor.account_id,
            order_no=order_no,
            request_type=request_type,
            target_start_date=target_start_date,
            target_end_date=target_end_date,
            proposed_price=proposed_price,
            proposed_available=proposed_available,
            content=content.strip() or "前台提交价格/库存调整申请",
            review_status=ReviewStatus.PENDING,
            created_at=self._now(),
        )
        saved = self._modify_req_repo.create(req)
        self._audit_service.record(
            operator=actor,
            operation_type="MODIFY_REQUEST_SUBMIT",
            target_type="MODIFY_REQUEST",
            target_id=str(saved.request_id),
            hotel_id=actor.hotel_id,
            after_value=saved.to_dict(),
        )
        self._message_service.notify_hotel_staff(
            actor.hotel_id,
            title="新的价格/库存修改申请待审核",
            content=(
                f"前台 {actor.name} 提交了房型「{room_type.name}」"
                f"（{target_start_date} 至 {target_end_date}）的修改申请，请及时审核。"
            ),
            managers_only=True,
        )
        return saved

    def review_modify_request(
        self,
        actor: Account,
        request_id: int,
        *,
        approved: bool,
        comment: str = "",
    ) -> ModifyRequest:
        """店长审核前台的修改申请（UC18 / REQ-006）。"""
        if not isinstance(actor, Manager):
            raise AuthorizationError("只有酒店店长可以审核修改申请")
        req = self._modify_req_repo.get_by_id(request_id)
        if req is None:
            raise NotFoundError("修改申请不存在")
        if req.hotel_id != actor.hotel_id:
            raise AuthorizationError("无权限审核其他酒店的修改申请")

        before_state = req.to_dict()
        now = self._now()
        assert actor.account_id is not None

        with self._db.transaction():
            req.review(approved, comment, actor.account_id, now)
            if approved:
                self._apply_inventory_changes(
                    actor,
                    req.room_type_id,
                    req.target_start_date,
                    req.target_end_date,
                    available_count=req.proposed_available,
                    price=req.proposed_price,
                    operation_type="MODIFY_REQUEST_APPLY",
                )
            self._modify_req_repo.update(req)
            self._audit_service.record(
                operator=actor,
                operation_type=(
                    "MODIFY_REQUEST_APPROVE" if approved else "MODIFY_REQUEST_REJECT"
                ),
                target_type="MODIFY_REQUEST",
                target_id=str(req.request_id),
                hotel_id=req.hotel_id,
                before_value=before_state,
                after_value=req.to_dict(),
            )

        status_text = "已通过并生效" if approved else f"已驳回（原因：{req.review_comment}）"
        self._message_service.send(
            req.applicant_id,
            title="价格/库存修改申请审核结果",
            content=f"您提交的修改申请 #{req.request_id} {status_text}。",
        )
        return req

    def list_modify_requests(
        self, actor: Account, *, status: ReviewStatus | None = None
    ) -> list[ModifyRequest]:
        """工作人员查询本酒店的价格/库存修改申请列表。"""
        if not isinstance(actor, Staff) or actor.hotel_id is None:
            raise AuthorizationError("只有酒店工作人员可以查看修改申请")
        return self._modify_req_repo.list_by_hotel(actor.hotel_id, status=status)
