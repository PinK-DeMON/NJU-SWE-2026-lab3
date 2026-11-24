"""消息通知模块（UML 组件图: MessageMod / REQ-019）。"""

from __future__ import annotations

from hotel_booking.config import NowProvider, beijing_now
from hotel_booking.data_access.repositories import AccountRepository, MessageRepository
from hotel_booking.domain.account import Account
from hotel_booking.domain.audit import Message
from hotel_booking.exceptions import NotFoundError


class MessageService:
    """站内消息服务，负责向顾客、酒店工作人员及平台管理员推送通知。"""

    def __init__(
        self,
        message_repo: MessageRepository,
        account_repo: AccountRepository,
        now_provider: NowProvider = beijing_now,
    ) -> None:
        self._message_repo = message_repo
        self._account_repo = account_repo
        self._now = now_provider

    def send(
        self,
        receiver_id: int,
        title: str,
        content: str,
        *,
        related_order_no: str | None = None,
    ) -> Message:
        """发送单条站内消息。"""
        msg = Message(
            message_id=None,
            receiver_id=receiver_id,
            title=title,
            content=content,
            is_read=False,
            related_order_no=related_order_no,
            created_at=self._now(),
        )
        return self._message_repo.create(msg)

    def notify_hotel_staff(
        self,
        hotel_id: int,
        title: str,
        content: str,
        *,
        related_order_no: str | None = None,
        managers_only: bool = False,
    ) -> list[Message]:
        """向指定酒店的全部工作人员（或仅店长）发送站内通知。"""
        staff_list = self._account_repo.list_by_hotel(hotel_id)
        sent: list[Message] = []
        for staff in staff_list:
            if managers_only and staff.account_type != "MANAGER":
                continue
            if staff.account_id is not None:
                sent.append(
                    self.send(
                        staff.account_id,
                        title,
                        content,
                        related_order_no=related_order_no,
                    )
                )
        return sent

    def notify_platform_admins(
        self,
        title: str,
        content: str,
        *,
        related_order_no: str | None = None,
    ) -> list[Message]:
        """向全部平台管理员发送站内通知。"""
        admins = self._account_repo.list_admins()
        sent: list[Message] = []
        for admin in admins:
            if admin.account_id is not None:
                sent.append(
                    self.send(
                        admin.account_id,
                        title,
                        content,
                        related_order_no=related_order_no,
                    )
                )
        return sent

    def list_my_messages(
        self, actor: Account, *, unread_only: bool = False
    ) -> list[Message]:
        """查询当前登录用户的站内消息列表。"""
        assert actor.account_id is not None
        return self._message_repo.list_by_receiver(
            actor.account_id, unread_only=unread_only
        )

    def mark_read(self, actor: Account, message_id: int) -> None:
        """将当前用户的一条站内消息标记为已读。"""
        assert actor.account_id is not None
        if not self._message_repo.mark_read(message_id, actor.account_id):
            raise NotFoundError("站内消息不存在或无权限访问")
