"""用户与账号领域模型，对应 UML 类图中的“用户与账号”包。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import hmac
import secrets
from typing import Any

from hotel_booking.config import LOGIN_LOCK_MINUTES, LOGIN_MAX_FAILED_ATTEMPTS, format_dt
from hotel_booking.domain.enums import AccountStatus, StaffRole

PBKDF2_ITERATIONS = 120_000


def hash_password(raw_password: str, salt: str | None = None) -> str:
    """使用 PBKDF2-HMAC-SHA256 对密码进行加盐哈希（REQ-025）。"""
    used_salt = salt or secrets.token_hex(16)
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        raw_password.encode("utf-8"),
        used_salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${used_salt}${derived.hex()}"


def verify_password_hash(raw_password: str, password_hash: str) -> bool:
    """以常量时间比对校验明文密码与存储哈希是否匹配。"""
    try:
        algorithm, iter_str, salt, expected_hex = password_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
    except ValueError:
        return False

    derived = hashlib.pbkdf2_hmac(
        "sha256",
        raw_password.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    )
    return hmac.compare_digest(derived.hex(), expected_hex)


@dataclass
class Account(ABC):
    """账号抽象基类（UML: Account）。"""

    account_id: int | None
    username: str
    password_hash: str
    status: AccountStatus = AccountStatus.ACTIVE
    failed_login_attempts: int = 0
    locked_until: datetime | None = None
    created_at: datetime | None = None

    @property
    @abstractmethod
    def account_type(self) -> str:
        """返回账号角色标识：CUSTOMER / MANAGER / RECEPTIONIST / PLATFORM_ADMIN。"""

    @property
    @abstractmethod
    def display_name(self) -> str:
        """返回面向界面展示的名称。"""

    def verify_password(self, raw_password: str) -> bool:
        """校验密码（UML: +校验密码(密码): boolean）。"""
        return verify_password_hash(raw_password, self.password_hash)

    def enable(self) -> None:
        """启用账号（UML: +启用账号(): void）。"""
        self.status = AccountStatus.ACTIVE

    def disable(self) -> None:
        """禁用账号（UML: +禁用账号(): void）。"""
        self.status = AccountStatus.DISABLED

    def is_locked(self, now: datetime) -> bool:
        """判断账号当前是否处于连续登录失败锁定期（REQ-025）。"""
        return self.locked_until is not None and now < self.locked_until

    def record_login_failure(self, now: datetime) -> bool:
        """记录一次登录失败；达到阈值则锁定 15 分钟并返回 True。"""
        self.failed_login_attempts += 1
        if self.failed_login_attempts >= LOGIN_MAX_FAILED_ATTEMPTS:
            self.locked_until = now + timedelta(minutes=LOGIN_LOCK_MINUTES)
            return True
        return False

    def reset_login_failures(self) -> None:
        """登录成功后重置失败次数与锁定状态。"""
        self.failed_login_attempts = 0
        self.locked_until = None

    def to_dict(self) -> dict[str, Any]:
        """序列化为安全字典（不含密码哈希）。"""
        return {
            "account_id": self.account_id,
            "username": self.username,
            "account_type": self.account_type,
            "display_name": self.display_name,
            "status": self.status.value,
            "locked_until": format_dt(self.locked_until),
            "created_at": format_dt(self.created_at),
        }


@dataclass
class Customer(Account):
    """顾客账号（UML: Customer）。"""

    name: str = ""
    phone: str = ""

    @property
    def account_type(self) -> str:
        return "CUSTOMER"

    @property
    def display_name(self) -> str:
        return self.name or self.phone

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update({"name": self.name, "phone": self.phone})
        return data


@dataclass
class Staff(Account, ABC):
    """酒店工作人员抽象类（UML: Staff）。"""

    name: str = ""
    phone: str = ""
    role: StaffRole = StaffRole.RECEPTIONIST
    hotel_id: int | None = None

    @property
    def display_name(self) -> str:
        return self.name or self.username

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update(
            {
                "name": self.name,
                "phone": self.phone,
                "role": self.role.value,
                "hotel_id": self.hotel_id,
            }
        )
        return data


@dataclass
class Manager(Staff):
    """酒店店长（UML: Manager）。"""

    role: StaffRole = StaffRole.MANAGER

    @property
    def account_type(self) -> str:
        return "MANAGER"


@dataclass
class Receptionist(Staff):
    """酒店前台（UML: Receptionist）。"""

    role: StaffRole = StaffRole.RECEPTIONIST

    @property
    def account_type(self) -> str:
        return "RECEPTIONIST"


@dataclass
class PlatformAdmin(Account):
    """平台管理员（UML: PlatformAdmin）。"""

    name: str = "平台管理员"

    @property
    def account_type(self) -> str:
        return "PLATFORM_ADMIN"

    @property
    def display_name(self) -> str:
        return self.name or self.username

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update({"name": self.name})
        return data
