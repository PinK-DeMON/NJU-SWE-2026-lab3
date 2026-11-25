"""账号与权限模块（AuthMod / REQ-001, 002, 025, 027）。"""

from __future__ import annotations

from datetime import timedelta
import re
import secrets

from hotel_booking.config import (
    LOGIN_LOCK_MINUTES, LOGIN_MAX_FAILED_ATTEMPTS, NowProvider, SESSION_TTL_HOURS, beijing_now,
)
from hotel_booking.data_access.repositories import AccountRepository, HotelRepository, SessionRepository
from hotel_booking.domain.account import (
    Account, Customer, Manager, PlatformAdmin, Receptionist, Staff, hash_password,
)
from hotel_booking.domain.enums import AccountStatus, HotelStatus, StaffRole
from hotel_booking.exceptions import (
    AuthenticationError, AuthorizationError, ConflictError, NotFoundError, ValidationError,
)
from hotel_booking.services.audit_service import AuditService
from hotel_booking.services.message_service import MessageService

PHONE_PATTERN = re.compile(r"^1\d{10}$")


class AuthService:
    """顾客注册、防暴力登录、会话鉴权、工作人员账号创建与启停服务。"""

    def __init__(
        self,
        account_repo: AccountRepository,
        session_repo: SessionRepository,
        hotel_repo: HotelRepository,
        message_service: MessageService,
        audit_service: AuditService,
        now_provider: NowProvider = beijing_now,
    ) -> None:
        self._acc_repo = account_repo
        self._sess_repo = session_repo
        self._hotel_repo = hotel_repo
        self._msg = message_service
        self._audit = audit_service
        self._now = now_provider

    @staticmethod
    def _validate_phone(phone: str) -> str:
        s = phone.strip()
        if not PHONE_PATTERN.match(s):
            raise ValidationError("请输入有效的 11 位中国大陆手机号")
        return s

    @staticmethod
    def _validate_password(password: str) -> None:
        if len(password) < 6:
            raise ValidationError("密码长度不能少于 6 位")

    def register_customer(self, phone: str, name: str, password: str) -> Customer:
        cleaned_phone = self._validate_phone(phone)
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValidationError("姓名不能为空")
        self._validate_password(password)
        if self._acc_repo.get_by_phone(cleaned_phone) or self._acc_repo.get_by_username(cleaned_phone):
            raise ConflictError("该手机号已注册")

        saved = self._acc_repo.create(
            Customer(None, cleaned_phone, hash_password(password), AccountStatus.ACTIVE, created_at=self._now(),
                     name=cleaned_name, phone=cleaned_phone)
        )
        assert isinstance(saved, Customer)
        self._audit.record(
            operator=saved, operation_type="CUSTOMER_REGISTER", target_type="ACCOUNT",
            target_id=str(saved.account_id), after_value={"phone": cleaned_phone, "name": cleaned_name},
        )
        return saved

    def login(self, username: str, password: str) -> tuple[str, Account]:
        now = self._now()
        user = username.strip()
        acc = self._acc_repo.get_by_username(user) or (self._acc_repo.get_by_phone(user) if PHONE_PATTERN.match(user) else None)
        if acc is None:
            raise AuthenticationError("账号或密码错误")
        if acc.status == AccountStatus.DISABLED:
            raise AuthenticationError("该账号已被禁用，请联系管理员")
        if acc.is_locked(now):
            assert acc.locked_until is not None
            mins = max(1, int((acc.locked_until - now).total_seconds() // 60) + 1)
            raise AuthenticationError(f"登录失败次数过多，账号已锁定，请约 {mins} 分钟后重试")

        if acc.locked_until is not None and now >= acc.locked_until:
            acc.reset_login_failures()
            self._acc_repo.update_security_state(acc)

        if not acc.verify_password(password):
            locked_now = acc.record_login_failure(now)
            self._acc_repo.update_security_state(acc)
            if locked_now:
                raise AuthenticationError(f"连续登录失败 {LOGIN_MAX_FAILED_ATTEMPTS} 次，账号已锁定 {LOGIN_LOCK_MINUTES} 分钟")
            raise AuthenticationError(f"账号或密码错误，还可尝试 {LOGIN_MAX_FAILED_ATTEMPTS - acc.failed_login_attempts} 次")

        acc.reset_login_failures()
        self._acc_repo.update_security_state(acc)
        token = secrets.token_urlsafe(32)
        assert acc.account_id is not None
        self._sess_repo.create(token, acc.account_id, now + timedelta(hours=SESSION_TTL_HOURS), now)
        self._audit.record(
            operator=acc, operation_type="LOGIN", target_type="ACCOUNT", target_id=str(acc.account_id),
            hotel_id=acc.hotel_id if isinstance(acc, Staff) else None, after_value={"username": acc.username},
        )
        return token, acc

    def logout(self, token: str) -> None:
        self._sess_repo.delete(token)

    def authenticate_token(self, token: str | None) -> Account:
        if not token:
            raise AuthenticationError("请先登录")
        sess = self._sess_repo.get(token)
        if sess is None:
            raise AuthenticationError("登录会话无效或已退出")
        account_id, expires_at = sess
        if self._now() >= expires_at:
            self._sess_repo.delete(token)
            raise AuthenticationError("登录会话已过期，请重新登录")
        acc = self._acc_repo.get_by_id(account_id)
        if acc is None:
            raise AuthenticationError("账号不存在")
        if acc.status == AccountStatus.DISABLED:
            raise AuthenticationError("账号已被禁用")
        return acc

    def create_staff_account(
        self, actor: Account, *, hotel_id: int, username: str, name: str, phone: str, password: str, role: StaffRole
    ) -> Staff:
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

        u, n = username.strip(), name.strip()
        p = self._validate_phone(phone) if phone.strip() else ""
        if not u or not n:
            raise ValidationError("登录名和姓名不能为空")
        self._validate_password(password)
        if self._acc_repo.get_by_username(u):
            raise ConflictError(f"登录名「{u}」已存在")
        if p and self._acc_repo.get_by_phone(p):
            raise ConflictError(f"手机号「{p}」已被其他账号使用")

        cls = Manager if role == StaffRole.MANAGER else Receptionist
        saved = self._acc_repo.create(
            cls(None, u, hash_password(password), AccountStatus.ACTIVE, created_at=self._now(),
                name=n, phone=p, role=role, hotel_id=hotel_id)
        )
        assert isinstance(saved, Staff)
        self._audit.record(
            operator=actor, operation_type="STAFF_CREATE", target_type="ACCOUNT",
            target_id=str(saved.account_id), hotel_id=hotel_id,
            after_value={"username": u, "name": n, "role": role.value, "hotel_id": hotel_id},
        )
        if isinstance(actor, Manager):
            self._msg.notify_platform_admins(
                "酒店新增工作人员通知",
                f"酒店「{hotel.name}」店长 {actor.name} 新增工作人员：{n}（职位：{role.value}，登录名：{u}）。",
            )
        return saved

    def set_account_status(self, actor: Account, target_account_id: int, enabled: bool) -> Account:
        if not isinstance(actor, PlatformAdmin):
            raise AuthorizationError("只有平台管理员可以启用或禁用账号")
        target = self._acc_repo.get_by_id(target_account_id)
        if target is None:
            raise NotFoundError("目标账号不存在")
        if target.account_id == actor.account_id and not enabled:
            raise ValidationError("不能禁用当前登录的管理员账号")

        before = target.status.value
        if enabled:
            target.enable()
        else:
            target.disable()
            assert target.account_id is not None
            self._sess_repo.delete_for_account(target.account_id)
        self._acc_repo.update_security_state(target)
        self._audit.record(
            operator=actor, operation_type="ACCOUNT_ENABLE" if enabled else "ACCOUNT_DISABLE",
            target_type="ACCOUNT", target_id=str(target.account_id),
            hotel_id=target.hotel_id if isinstance(target, Staff) else None,
            before_value={"status": before}, after_value={"status": target.status.value},
        )
        return target

    def list_accounts(
        self, actor: Account, *, account_type: str | None = None, hotel_id: int | None = None
    ) -> list[Account]:
        if isinstance(actor, PlatformAdmin):
            return self._acc_repo.list_all(account_type=account_type, hotel_id=hotel_id)
        if isinstance(actor, Manager) and actor.hotel_id is not None:
            return list(self._acc_repo.list_by_hotel(actor.hotel_id))
        raise AuthorizationError("无权限查看账号列表")
