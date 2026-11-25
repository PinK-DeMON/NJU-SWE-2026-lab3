"""业务模块装配容器：组装 UML 组件图中的 7 个业务模块、调度器与数据访问层。"""

from __future__ import annotations

from pathlib import Path

from hotel_booking.config import NowProvider, beijing_now
from hotel_booking.data_access.database import DatabaseManager
from hotel_booking.data_access.repositories import (
    AccountRepository, HotelRepository, InventoryRepository, MessageRepository,
    ModifyRequestRepository, OperationLogRepository, OrderRepository, SessionRepository,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.auth_service import AuthService
from hotel_booking.services.booking_service import BookingService
from hotel_booking.services.hotel_service import HotelService
from hotel_booking.services.inventory_service import InventoryService
from hotel_booking.services.message_service import MessageService
from hotel_booking.services.scheduler import TaskScheduler
from hotel_booking.services.stay_service import StayService


class BookingApplication:
    """单体后端应用门面。"""

    def __init__(self, db_path: str | Path = ":memory:", *, now_provider: NowProvider = beijing_now) -> None:
        self.now_provider = now_provider
        self.db = DatabaseManager(db_path)

        self.account_repo = AccountRepository(self.db)
        self.session_repo = SessionRepository(self.db)
        self.hotel_repo = HotelRepository(self.db)
        self.inventory_repo = InventoryRepository(self.db)
        self.order_repo = OrderRepository(self.db)
        self.modify_req_repo = ModifyRequestRepository(self.db)
        self.message_repo = MessageRepository(self.db)
        self.log_repo = OperationLogRepository(self.db)

        self.audit_service = AuditService(self.log_repo, now_provider=now_provider)
        self.message_service = MessageService(self.message_repo, self.account_repo, now_provider=now_provider)
        self.auth_service = AuthService(
            self.account_repo, self.session_repo, self.hotel_repo,
            self.message_service, self.audit_service, now_provider=now_provider,
        )
        self.inventory_service = InventoryService(
            self.db, self.hotel_repo, self.inventory_repo, self.modify_req_repo,
            self.message_service, self.audit_service, now_provider=now_provider,
        )
        self.hotel_service = HotelService(
            self.db, self.hotel_repo, self.order_repo, self.auth_service,
            self.inventory_service, self.message_service, self.audit_service, now_provider=now_provider,
        )
        self.booking_service = BookingService(
            self.db, self.hotel_repo, self.inventory_repo, self.order_repo,
            self.inventory_service, self.message_service, self.audit_service, now_provider=now_provider,
        )
        self.stay_service = StayService(
            self.db, self.hotel_repo, self.inventory_repo, self.order_repo,
            self.inventory_service, self.message_service, self.audit_service, now_provider=now_provider,
        )
        self.scheduler = TaskScheduler(
            self.db, self.hotel_repo, self.order_repo, self.hotel_service,
            self.inventory_service, self.message_service, self.audit_service, now_provider=now_provider,
        )

    def close(self) -> None:
        self.scheduler.stop_background()
        self.db.close()


__all__ = [
    "AuditService", "AuthService", "BookingApplication", "BookingService",
    "HotelService", "InventoryService", "MessageService", "StayService", "TaskScheduler",
]
