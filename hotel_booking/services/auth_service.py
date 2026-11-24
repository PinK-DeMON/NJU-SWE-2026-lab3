"""账号与权限模块（UML 组件图: AuthMod / REQ-001, REQ-002, REQ-025, REQ-027）。"""

from __future__ import annotations

from datetime import timedelta
import re
import secrets

from hotel_booking.config import (
    LOGIN_LOCK_MINUTES,
    LOGIN_MAX_FAILED_ATTEMPTS,
    NowProvider,
    SESSION_TTL_HOURS,
    beijing_now,
)
from hotel_booking.data_access.repositories import (
    AccountRepository,
    HotelRepository,
    SessionRepository,
)
from hotel_booking.domain.account import (
    Account,
    Customer,
    Manager,
    PlatformAdmin,
    Receptionist,
    Staff,
    hash_password,
)
from hotel_booking.domain.enums import AccountStatus, HotelStatus, StaffRole
from hotel_booking.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.message_service import MessageService

PHONE_PATTERN = re.compile(r"^1\d{10}$")


class AuthService:
    """账号注册、安全登录、会话鉴权、工作人员创建与账号启停服务。"""

    def __init__(
        self,
        account_repo: AccountRepository,
        session_repo: SessionRepository,
        hotel_repo: HotelRepository,
        message_service: MessageService,
        audit_service: AuditService,
        now_provider: NowProvider = beijing_now,
    ) -> None:
        self._account_repo = account_repo
        self._session_repo = session_repo
        self._hotel_repo = hotel_repo
        self._message_service = message_service
        self._audit_service = audit_service
        self._now = now_provider

    @staticmethod
    def _validate_phone(phone: str) -> str:
        cleaned = phone.strip()
        if not PHONE_PATTERN.match(cleaned):
            raise ValidationError("请输入有效的 11 位中国大陆手机号")
        return cleaned

    @staticmethod
    def _validate_password(password: str) -> None:
        if len(password) < 6:
            raise ValidationError("密码长度不能少于 6 位")

    def register_customer(self, phone: str, name: str, password: str) -> Customer:
        """顾客使用手机号、姓名与密码注册账号（REQ-027）。"""
        cleaned_phone = self._validate_phone(phone)
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValidationError("姓名不能为空")
        self._validate_password(password)

        if (
            self._account_repo.get_by_phone(cleaned_phone) is not None
            or self._account_repo.get_by_username(cleaned_phone) is not None
        ):
            raise ConflictError("该手机号已注册")

        customer = Customer(
            account_id=None,
            username=cleaned_phone,
            password_hash=hash_password(password),
            status=AccountStatus.ACTIVE,
            created_at=self._now(),
            name=cleaned_name,
            phone=cleaned_phone,
        )
        saved = self._account_repo.create(customer)
        assert isinstance(saved, Customer)
        self._audit_service.record(
            operator=saved,
            operation_type="CUSTOMER_REGISTER",
            target_type="ACCOUNT",
            target_id=str(saved.account_id),
            after_value={"phone": cleaned_phone, "name": cleaned_name},
        )
        return saved

    def login(self, username: str, password: str) -> tuple[str, Account]:
        """用户登录：校验密码、禁用状态及连续失败 5 次锁定 15 分钟规则（REQ-025）。"""
        now = self._now()
        cleaned_user = username.strip()
        account = self._account_repo.get_by_username(cleaned_user)
        if account is None and PHONE_PATTERN.match(cleaned_user):
            account = self._account_repo.get_by_phone(cleaned_user)
        if account is None:
            raise AuthenticationError("账号或密码错误")

        if account.status == AccountStatus.DISABLED:
            raise AuthenticationError("该账号已被禁用，请联系管理员")

        if account.is_locked(now):
            assert account.locked_until is not None
            remaining_min = max(
                1, int((account.locked_until - now).total_seconds() // 60) + 1
            )
            raise AuthenticationError(
                f"登录失败次数过多，账号已锁定，请约 {remaining_min} 分钟后重试"
            )

        # 锁定期已过时先重置历史失败计数
        if account.locked_until is not None and now >= account.locked_until:
            account.reset_login_failures()
            self._account_repo.update_security_state(account)

        if not account.verify_password(password):
            locked_now = account.record_login_failure(now)
            self._account_repo.update_security_state(account)
            if locked_now:
                raise AuthenticationError(
                    f"连续登录失败 {LOGIN_MAX_FAILED_ATTEMPTS} 次，"
                    f"账号已锁定 {LOGIN_LOCK_MINUTES} 分钟"
                )
            remaining = LOGIN_MAX_FAILED_ATTEMPTS - account.failed_login_attempts
            raise AuthenticationError(f"账号或密码错误，还可尝试 {remaining} 次")

        account.reset_login_failures()
        self._account_repo.update_security_state(account)

        token = secrets.token_urlsafe(32)
        expires_at = now + timedelta(hours=SESSION_TTL_HOURS)
        assert account.account_id is not None
        self._session_repo.create(token, account.account_id, expires_at, now)

        hotel_id = account.hotel_id if isinstance(account, Staff) else None
        self._audit_service.record(
            operator=account,
            operation_type="LOGIN",
            target_type="ACCOUNT",
            target_id=str(account.account_id),
            hotel_id=hotel_id,
            after_value={"username": account.username},
        )
        return token, account

    def logout(self, token: str) -> None:
        """注销当前会话令牌。"""
        self._session_repo.delete(token)

    def authenticate_token(self, token: str | None) -> Account:
        """根据会话令牌解析并校验当前登录用户。"""
        if not token:
            raise AuthenticationError("请先登录")
        session = self._session_repo.get(token)
        if session is None:
            raise AuthenticationError("登录会话无效或已退出")
        account_id, expires_at = session
        if self._now() >= expires_at:
            self._session_repo.delete(token)
            raise AuthenticationError("登录会话已过期，请重新登录")
        account = self._account_repo.get_by_id(account_id)
        if account is None:
            raise AuthenticationError("账号不存在")
        if account.status == AccountStatus.DISABLED:
            raise AuthenticationError("账号已被禁用")
        return account

    def create_staff_account(
        self,
        actor: Account,
        *,
        hotel_id: int,
        username: str,
        name: str,
        phone: str,
        password: str,
        role: StaffRole,
    ) -> Staff:
        """创建工作人员账号（REQ-002）。

        - 平台管理员可在入驻审核后创建店长账号；
        - 店长只能为本酒店创建工作人员账号，并自动通知平台管理员。
        """
        if isinstance(actor, Manager):
            if actor.hotel_id != hotel_id:
                raise AuthorizationError("店长只能为本酒店创建工作人员账号")
        elif not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("无权限创建工作人员账号")

        hotel = self._hotel_repo.get_hotel(hotel_id)
        if hotel is None:
            raise NotFoundError("所属酒店不存在")
        if hotel.status == HotelStatus.PENDING_REVIEW:
            raise ValidationError("待审核酒店不能创建工作人员账号")

        cleaned_username = username.strip()
        cleaned_name = name.strip()
        cleaned_phone = self._validate_phone(phone) if phone.strip() else ""
        if not cleaned_username or not cleaned_name:
            raise ValidationError("登录名和姓名不能为空")
        self._validate_password(password)

        if self._account_repo.get_by_username(cleaned_username) is not None:
            raise ConflictError(f"登录名「{cleaned_username}」已存在")
        if cleaned_phone and self._account_repo.get_by_phone(cleaned_phone) is not None:
            raise ConflictError(f"手机号「{cleaned_phone}」已被其他账号使用")

        staff_cls = Manager if role == StaffRole.MANAGER else Receptionist
        staff = staff_cls(
            account_id=None,
            username=cleaned_username,
            password_hash=hash_password(password),
            status=AccountStatus.ACTIVE,
            created_at=self._now(),
            name=cleaned_name,
            phone=cleaned_phone,
            role=role,
            hotel_id=hotel_id,
        )
        saved = self._account_repo.create(staff)
        assert isinstance(saved, Staff)

        self._audit_service.record(
            operator=actor,
            operation_type="STAFF_CREATE",
            target_type="ACCOUNT",
            target_id=str(saved.account_id),
            hotel_id=hotel_id,
            after_value={
                "username": saved.username,
                "name": saved.name,
                "role": saved.role.value,
                "hotel_id": hotel_id,
            },
        )

        # REQ-002 & REQ-019：店长新增工作人员时通知平台管理员
        if isinstance(actor, Manager):
            self._message_service.notify_platform_admins(
                title="酒店新增工作人员通知",
                content=(
                    f"酒店「{hotel.name}」店长 {actor.name} 新增工作人员："
                    f"{saved.name}（职位：{saved.role.value}，登录名：{saved.username}）。"
                ),
            )

        return saved

    def set_account_status(
        self, actor: Account, target_account_id: int, enabled: bool
    ) -> Account:
        """平台管理员启用或禁用任意账号（UC23 / REQ-002）。"""
        if not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("只有平台管理员可以启用或禁用账号")
        target = self._account_repo.get_by_id(target_account_id)
        if target is None:
            raise NotFoundError("目标账号不存在")
        if target.account_id == actor.account_id and not enabled:
            raise ValidationError("不能禁用当前登录的管理员账号")

        before_status = target.status.value
        if enabled:
            target.enable()
        else:
            target.disable()
            assert target.account_id is not None
            self._session_repo.delete_for_account(target.account_id)
        self._account_repo.update_security_state(target)

        hotel_id = target.hotel_id if isinstance(target, Staff) else None
        self._audit_service.record(
            operator=actor,
            operation_type="ACCOUNT_ENABLE" if enabled else "ACCOUNT_DISABLE",
            target_type="ACCOUNT",
            target_id=str(target.account_id),
            hotel_id=hotel_id,
            before_value={"status": before_status},
            after_value={"status": target.status.value},
        )
        return target

    def list_accounts(
        self,
        actor: Account,
        *,
        account_type: str | None = None,
        hotel_id: int | None = None,
    ) -> list[Account]:
        """列出账号：管理员可查全平台，店长可查本酒店工作人员。"""
        if isinstance(actor, PlatformAdmin):
            return self._account_repo.list_all(
                account_type=account_type, hotel_id=hotel_id
            )
        if isinstance(actor, Manager):
            assert actor.hotel_id is not None
            return list(self._account_repo.list_by_hotel(actor.hotel_id))
        raise AuthorizationError("无权限查看账号列表")
