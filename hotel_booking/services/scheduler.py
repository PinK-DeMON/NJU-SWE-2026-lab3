"""定时任务调度器（Scheduler / UC31, UC32, REQ-017）。"""

from __future__ import annotations

from datetime import timedelta
import threading
from typing import Any

from hotel_booking.config import (
    CLOSURE_HANDLE_HOURS, NowProvider, SCHEDULER_INTERVAL_SECONDS,
    beijing_now, cancel_cutoff_time, no_show_cutoff_time,
)
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import HotelRepository, OrderRepository
from hotel_booking.domain.enums import HotelStatus, OrderStatus
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.hotel_service import HotelService
from hotel_booking.services.inventory_service import InventoryService
from hotel_booking.services.message_service import MessageService


class TaskScheduler:
    """周期扫描超时待确认订单、未入住订单、停业超期订单与酒店停业状态同步。"""

    def __init__(
        self,
        db: DatabaseManager,
        hotel_repo: HotelRepository,
        order_repo: OrderRepository,
        hotel_service: HotelService,
        inventory_service: InventoryService,
        message_service: MessageService,
        audit_service: AuditService,
        now_provider: NowProvider = beijing_now,
    ) -> None:
        self._db = db
        self._hotel_repo = hotel_repo
        self._order_repo = order_repo
        self._hotel_svc = hotel_service
        self._inv = inventory_service
        self._msg = message_service
        self._audit = audit_service
        self._now = now_provider
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def run_pending_timeout_scan(self) -> list[str]:
        """UC31：取消超过 30 分钟的待确认订单并释放库存。"""
        now = self._now()
        cancelled: list[str] = []
        for order in self._order_repo.list_orders(status=OrderStatus.PENDING):
            if order.confirm_deadline is None or now < order.confirm_deadline:
                continue
            with self._db.transaction():
                fresh = self._order_repo.get_by_order_no(order.order_no)
                if fresh is None or fresh.status != OrderStatus.PENDING:
                    continue
                fresh.cancel("酒店超时未确认，系统自动取消", now)
                self._inv.release_nights(fresh.room_type_id, [n.stay_date for n in fresh.nights], fresh.room_count)
                self._order_repo.update(fresh)
                self._audit.record(
                    operator=None, operator_role="SYSTEM", operation_type="ORDER_TIMEOUT_AUTO_CANCEL",
                    target_type="ORDER", target_id=fresh.order_no, hotel_id=fresh.hotel_id,
                    before_value={"status": OrderStatus.PENDING.value}, after_value={"status": fresh.status.value},
                )
                cancelled.append(fresh.order_no)
            self._msg.send(
                order.customer_id, "订单超时未确认已自动取消",
                f"您的订单 {order.order_no} 超过 30 分钟酒店未处理，系统已自动取消并释放库存。",
                related_order_no=order.order_no,
            )
        return cancelled

    def run_no_show_scan(self) -> list[str]:
        """UC32：入住日次日 12:00 仍未入住则标记未入住并释放后续日期库存。"""
        now = self._now()
        marked: list[str] = []
        for order in self._order_repo.list_orders(status=OrderStatus.CONFIRMED):
            if now < no_show_cutoff_time(order.check_in_date):
                continue
            with self._db.transaction():
                fresh = self._order_repo.get_by_order_no(order.order_no)
                if fresh is None or fresh.status != OrderStatus.CONFIRMED:
                    continue
                fresh.validate_transition(OrderStatus.NO_SHOW, "标记未入住")
                fresh.status, fresh.updated_at = OrderStatus.NO_SHOW, now
                rem = [n.stay_date for n in fresh.nights if n.stay_date > fresh.check_in_date]
                if rem:
                    self._inv.release_nights(fresh.room_type_id, rem, fresh.room_count)
                self._order_repo.update(fresh)
                self._audit.record(
                    operator=None, operator_role="SYSTEM", operation_type="ORDER_NO_SHOW_AUTO_MARK",
                    target_type="ORDER", target_id=fresh.order_no, hotel_id=fresh.hotel_id,
                    before_value={"status": OrderStatus.CONFIRMED.value}, after_value={"status": fresh.status.value},
                )
                marked.append(fresh.order_no)
            self._msg.send(
                order.customer_id, "订单已标记为未入住",
                f"订单 {order.order_no} 在入住日次日 12:00 前未入住，已标记为未入住并释放后续日期库存。",
                related_order_no=order.order_no,
            )
        return marked

    def run_closure_scan(self) -> dict[str, Any]:
        """REQ-017：同步酒店停业状态并自动取消超期受影响订单。"""
        now, today = self._now(), self._now().date()
        auto_cancelled, synced = [], []
        for hotel in self._hotel_repo.list_hotels():
            if hotel.hotel_id is None or hotel.status in {HotelStatus.PENDING_REVIEW, HotelStatus.TAKEN_DOWN}:
                continue
            closed_today = any(c.covers(today) for c in hotel.closures)
            if closed_today and hotel.status == HotelStatus.OPEN:
                hotel.status = HotelStatus.TEMPORARILY_CLOSED
                self._hotel_repo.update_hotel(hotel)
                synced.append(hotel.hotel_id)
            elif not closed_today and hotel.status == HotelStatus.TEMPORARILY_CLOSED:
                hotel.status = HotelStatus.OPEN
                self._hotel_repo.update_hotel(hotel)
                synced.append(hotel.hotel_id)
            if not hotel.closures:
                continue
            for order in self._order_repo.list_orders(hotel_id=hotel.hotel_id, statuses=[OrderStatus.PENDING, OrderStatus.CONFIRMED]):
                matching = [c for c in hotel.closures if c.overlaps(order.check_in_date, order.check_out_date)]
                if not matching:
                    continue
                deadline = min(min(c.created_at + timedelta(hours=CLOSURE_HANDLE_HOURS), cancel_cutoff_time(order.check_in_date)) for c in matching)
                if now >= deadline:
                    with self._db.transaction():
                        fresh = self._order_repo.get_by_order_no(order.order_no)
                        if fresh and fresh.status in {OrderStatus.PENDING, OrderStatus.CONFIRMED}:
                            self._hotel_svc.auto_cancel_closure_order(fresh, hotel, now)
                            auto_cancelled.append(fresh.order_no)
        return {"auto_cancelled": auto_cancelled, "status_synced_hotels": synced}

    def run_all_once(self) -> dict[str, Any]:
        closure_res = self.run_closure_scan()
        return {
            "timeout_cancelled": self.run_pending_timeout_scan(),
            "no_show_marked": self.run_no_show_scan(),
            "closure_auto_cancelled": closure_res["auto_cancelled"],
            "status_synced_hotels": closure_res["status_synced_hotels"],
        }

    def start_background(self, interval_seconds: int = SCHEDULER_INTERVAL_SECONDS) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            while not self._stop_event.wait(interval_seconds):
                try:
                    self.run_all_once()
                except Exception:  # pylint: disable=broad-exception-caught
                    continue

        self._thread = threading.Thread(target=_loop, name="hotel-booking-scheduler", daemon=True)
        self._thread.start()

    def stop_background(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
