"""定时任务调度器（UML 组件图: Scheduler / UC31, UC32, REQ-017）。"""

from __future__ import annotations

from datetime import timedelta
import threading
from typing import Any

from hotel_booking.config import (
    CLOSURE_HANDLE_HOURS,
    NowProvider,
    SCHEDULER_INTERVAL_SECONDS,
    beijing_now,
    cancel_cutoff_time,
    no_show_cutoff_time,
)
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import HotelRepository, OrderRepository
from hotel_booking.domain.enums import HotelStatus, OrderStatus
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.inventory_service import InventoryService
from hotel_booking.services.message_service import MessageService


class TaskScheduler:
    """周期扫描超时未确认订单、未入住订单、停业超期订单及酒店停业状态自动切换。"""

    def __init__(
        self,
        db: DatabaseManager,
        hotel_repo: HotelRepository,
        order_repo: OrderRepository,
        inventory_service: InventoryService,
        message_service: MessageService,
        audit_service: AuditService,
        now_provider: NowProvider = beijing_now,
    ) -> None:
        self._db = db
        self._hotel_repo = hotel_repo
        self._order_repo = order_repo
        self._inventory_service = inventory_service
        self._message_service = message_service
        self._audit_service = audit_service
        self._now = now_provider
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def run_pending_timeout_scan(self) -> list[str]:
        """UC31：扫描超过 30 分钟的待确认订单，同事务释放库存并取消，通知顾客。"""
        now = self._now()
        cancelled_orders: list[str] = []
        pending_orders = self._order_repo.list_orders(status=OrderStatus.PENDING)

        for order in pending_orders:
            if order.confirm_deadline is None or now < order.confirm_deadline:
                continue
            with self._db.transaction():
                fresh = self._order_repo.get_by_order_no(order.order_no)
                if fresh is None or fresh.status != OrderStatus.PENDING:
                    continue
                fresh.cancel("酒店超时未确认，系统自动取消", now)
                stay_dates = [night.stay_date for night in fresh.nights]
                self._inventory_service.release_nights(
                    fresh.room_type_id, stay_dates, fresh.room_count
                )
                self._order_repo.update(fresh)
                self._audit_service.record(
                    operator=None,
                    operator_role="SYSTEM",
                    operation_type="ORDER_TIMEOUT_AUTO_CANCEL",
                    target_type="ORDER",
                    target_id=fresh.order_no,
                    hotel_id=fresh.hotel_id,
                    before_value={"status": OrderStatus.PENDING.value},
                    after_value={"status": fresh.status.value},
                )
                cancelled_orders.append(fresh.order_no)

            self._message_service.send(
                order.customer_id,
                title="订单超时未确认已自动取消",
                content=(
                    f"您的订单 {order.order_no} 提交后超过 30 分钟酒店未处理，"
                    f"系统已自动取消并释放房间库存。"
                ),
                related_order_no=order.order_no,
            )
        return cancelled_orders

    def run_no_show_scan(self) -> list[str]:
        """UC32 / REQ-013：扫描入住日次日 12:00 仍未入住的已确认订单，标记未入住并释放剩余库存。"""
        now = self._now()
        marked_orders: list[str] = []
        confirmed_orders = self._order_repo.list_orders(status=OrderStatus.CONFIRMED)

        for order in confirmed_orders:
            if now < no_show_cutoff_time(order.check_in_date):
                continue
            with self._db.transaction():
                fresh = self._order_repo.get_by_order_no(order.order_no)
                if fresh is None or fresh.status != OrderStatus.CONFIRMED:
                    continue
                fresh.validate_transition(OrderStatus.NO_SHOW, "标记未入住")
                fresh.status = OrderStatus.NO_SHOW
                fresh.updated_at = now
                remaining_dates = [
                    night.stay_date
                    for night in fresh.nights
                    if night.stay_date > fresh.check_in_date
                ]
                if remaining_dates:
                    self._inventory_service.release_nights(
                        fresh.room_type_id, remaining_dates, fresh.room_count
                    )
                self._order_repo.update(fresh)
                self._audit_service.record(
                    operator=None,
                    operator_role="SYSTEM",
                    operation_type="ORDER_NO_SHOW_AUTO_MARK",
                    target_type="ORDER",
                    target_id=fresh.order_no,
                    hotel_id=fresh.hotel_id,
                    before_value={"status": OrderStatus.CONFIRMED.value},
                    after_value={
                        "status": fresh.status.value,
                        "released_dates": [d.isoformat() for d in remaining_dates],
                    },
                )
                marked_orders.append(fresh.order_no)

            self._message_service.send(
                order.customer_id,
                title="订单已标记为未入住",
                content=(
                    f"您的订单 {order.order_no} 在入住日次日 12:00 前未办理入住，"
                    f"系统已自动标记为未入住并释放后续日期库存。"
                ),
                related_order_no=order.order_no,
            )
        return marked_orders

    def run_closure_scan(self) -> dict[str, Any]:
        """REQ-017：自动同步酒店临时停业状态，并自动取消超过处理期限的停业受影响订单。"""
        now = self._now()
        today = now.date()
        auto_cancelled: list[str] = []
        status_synced: list[int] = []

        hotels = self._hotel_repo.list_hotels()
        for hotel in hotels:
            if hotel.hotel_id is None:
                continue
            if hotel.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN}:
                continue

            is_closed_today = any(
                closure.covers(today) for closure in hotel.closures
            )
            if is_closed_today and hotel.status == HotelStatus.OPEN:
                hotel.status = HotelStatus.TEMPORARILY_CLOSED
                self._hotel_repo.update_hotel(hotel)
                status_synced.append(hotel.hotel_id)
            elif not is_closed_today and hotel.status == HotelStatus.TEMPORARILY_CLOSED:
                hotel.status = HotelStatus.OPEN
                self._hotel_repo.update_hotel(hotel)
                status_synced.append(hotel.hotel_id)

            if not hotel.closures:
                continue

            active_orders = self._order_repo.list_orders(
                hotel_id=hotel.hotel_id,
                statuses=[OrderStatus.PENDING, OrderStatus.CONFIRMED],
            )
            for order in active_orders:
                matching = [
                    c
                    for c in hotel.closures
                    if c.overlaps(order.check_in_date, order.check_out_date)
                ]
                if not matching:
                    continue
                earliest_deadline = min(
                    min(
                        c.created_at + timedelta(hours=CLOSURE_HANDLE_HOURS),
                        cancel_cutoff_time(order.check_in_date),
                    )
                    for c in matching
                )
                if now < earliest_deadline:
                    continue

                with self._db.transaction():
                    fresh = self._order_repo.get_by_order_no(order.order_no)
                    if fresh is None or fresh.status not in {
                        OrderStatus.PENDING,
                        OrderStatus.CONFIRMED,
                    }:
                        continue
                    before_status = fresh.status.value
                    fresh.cancel("酒店临时停业", now)
                    stay_dates = [night.stay_date for night in fresh.nights]
                    self._inventory_service.release_nights(
                        fresh.room_type_id, stay_dates, fresh.room_count
                    )
                    self._order_repo.update(fresh)
                    self._audit_service.record(
                        operator=None,
                        operator_role="SYSTEM",
                        operation_type="ORDER_CLOSURE_AUTO_CANCEL",
                        target_type="ORDER",
                        target_id=fresh.order_no,
                        hotel_id=fresh.hotel_id,
                        before_value={"status": before_status},
                        after_value={
                            "status": fresh.status.value,
                            "reason": "酒店临时停业",
                        },
                    )
                    auto_cancelled.append(fresh.order_no)

                notice = (
                    f"酒店「{hotel.name}」停业受影响订单 {order.order_no} 超期未处理，"
                    f"系统已自动取消并释放库存。"
                )
                self._message_service.send(
                    order.customer_id,
                    title="订单因酒店临时停业自动取消",
                    content=notice,
                    related_order_no=order.order_no,
                )
                self._message_service.notify_hotel_staff(
                    order.hotel_id,
                    title="停业订单超期自动取消通知",
                    content=notice,
                    related_order_no=order.order_no,
                )
                self._message_service.notify_platform_admins(
                    title="停业酒店超期订单自动取消通知",
                    content=notice,
                    related_order_no=order.order_no,
                )

        return {
            "auto_cancelled": auto_cancelled,
            "status_synced_hotels": status_synced,
        }

    def run_all_once(self) -> dict[str, Any]:
        """同步执行一次全部定时扫描任务（便于测试与手动触发）。"""
        timeout_cancelled = self.run_pending_timeout_scan()
        no_show_marked = self.run_no_show_scan()
        closure_result = self.run_closure_scan()
        return {
            "timeout_cancelled": timeout_cancelled,
            "no_show_marked": no_show_marked,
            "closure_auto_cancelled": closure_result["auto_cancelled"],
            "status_synced_hotels": closure_result["status_synced_hotels"],
        }

    def start_background(
        self, interval_seconds: int = SCHEDULER_INTERVAL_SECONDS
    ) -> None:
        """启动后台守护线程周期运行定时任务。"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            while not self._stop_event.wait(interval_seconds):
                try:
                    self.run_all_once()
                except Exception:  # pylint: disable=broad-exception-caught
                    continue

        self._thread = threading.Thread(
            target=_loop, name="hotel-booking-scheduler", daemon=True
        )
        self._thread.start()

    def stop_background(self) -> None:
        """停止后台定时任务线程。"""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
