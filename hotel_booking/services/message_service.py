"""消息通知模块（MessageMod / REQ-019）。"""

from __future__ import annotations

from hotel_booking.config import NowProvider, beijing_now
from hotel_booking.data_access.repositories import AccountRepository, MessageRepository
from hotel_booking.domain.account import Account
from hotel_booking.domain.audit import Message
from hotel_booking.exceptions import NotFoundError


class MessageService:
    """站内消息推送与已读管理服务。"""

    def __init__(
        self, message_repo: MessageRepository, account_repo: AccountRepository, now_provider: NowProvider = beijing_now
    ) -> None:
        self._msg_repo = message_repo
        self._acc_repo = account_repo
        self._now = now_provider

    def send(self, receiver_id: int, title: str, content: str, *, related_order_no: str | None = None) -> Message:
        return self._msg_repo.create(
            Message(None, receiver_id, title, content, False, related_order_no, self._now())
        )

    def notify_hotel_staff(
        self, hotel_id: int, title: str, content: str, *, related_order_no: str | None = None, managers_only: bool = False
    ) -> list[Message]:
        return [
            self.send(s.account_id, title, content, related_order_no=related_order_no)
            for s in self._acc_repo.list_by_hotel(hotel_id)
            if s.account_id is not None and (not managers_only or s.account_type == "MANAGER")
        ]

    def notify_platform_admins(self, title: str, content: str, *, related_order_no: str | None = None) -> list[Message]:
        return [
            self.send(a.account_id, title, content, related_order_no=related_order_no)
            for a in self._acc_repo.list_admins()
            if a.account_id is not None
        ]

    def list_my_messages(self, actor: Account, *, unread_only: bool = False) -> list[Message]:
        assert actor.account_id is not None
        return self._msg_repo.list_by_receiver(actor.account_id, unread_only=unread_only)

    def mark_read(self, actor: Account, message_id: int) -> None:
        assert actor.account_id is not None
        if not self._msg_repo.mark_read(message_id, actor.account_id):
            raise NotFoundError("站内消息不存在或无权限访问")
