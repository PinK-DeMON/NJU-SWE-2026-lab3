"""用户与账号领域模型（UML: Account 继承体系）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import hmac
import secrets
from typing import Any

from hotel_booking.config import LOGIN_LOCK_MINUTES, LOGIN_MAX_FAILED_ATTEMPTS
from hotel_booking.domain import model_to_dict
from hotel_booking.domain.enums import AccountStatus, StaffRole

PBKDF2_ITERATIONS = 120_000


def hash_password(raw_password: str, salt: str | None = None) -> str:
    """使用 PBKDF2-HMAC-SHA256 对密码加盐哈希（REQ-025）。"""
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", raw_password.encode(), s.encode(), PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${s}${dk.hex()}"


def verify_password_hash(raw_password: str, password_hash: str) -> bool:
    try:
        algo, iters, salt, expected = password_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", raw_password.encode(), salt.encode(), int(iters))
        return hmac.compare_digest(dk.hex(), expected)
    except ValueError:
        return False


@dataclass
class Account(ABC):
    account_id: int | None
    username: str
    password_hash: str
    status: AccountStatus = AccountStatus.ACTIVE
    failed_login_attempts: int = 0
    locked_until: datetime | None = None
    created_at: datetime | None = None

    @property
    @abstractmethod
    def account_type(self) -> str: ...

    @property
    @abstractmethod
    def display_name(self) -> str: ...

    def verify_password(self, raw_password: str) -> bool:
        return verify_password_hash(raw_password, self.password_hash)

    def enable(self) -> None:
        self.status = AccountStatus.ACTIVE

    def disable(self) -> None:
        self.status = AccountStatus.DISABLED

    def is_locked(self, now: datetime) -> bool:
        return self.locked_until is not None and now < self.locked_until

    def record_login_failure(self, now: datetime) -> bool:
        self.failed_login_attempts += 1
        if self.failed_login_attempts >= LOGIN_MAX_FAILED_ATTEMPTS:
            self.locked_until = now + timedelta(minutes=LOGIN_LOCK_MINUTES)
            return True
        return False

    def reset_login_failures(self) -> None:
        self.failed_login_attempts, self.locked_until = 0, None

    def to_dict(self) -> dict[str, Any]:
        return model_to_dict(
            self,
            exclude={"password_hash", "failed_login_attempts"},
            extra={"account_type": self.account_type, "display_name": self.display_name},
        )


@dataclass
class Customer(Account):
    name: str = ""
    phone: str = ""
    account_type = property(lambda self: "CUSTOMER")
    display_name = property(lambda self: self.name or self.phone)


@dataclass
class Staff(Account, ABC):
    name: str = ""
    phone: str = ""
    role: StaffRole = StaffRole.RECEPTIONIST
    hotel_id: int | None = None
    display_name = property(lambda self: self.name or self.username)


@dataclass
class Manager(Staff):
    role: StaffRole = StaffRole.MANAGER
    account_type = property(lambda self: "MANAGER")


@dataclass
class Receptionist(Staff):
    role: StaffRole = StaffRole.RECEPTIONIST
    account_type = property(lambda self: "RECEPTIONIST")


@dataclass
class PlatformAdmin(Account):
    name: str = "平台管理员"
    account_type = property(lambda self: "PLATFORM_ADMIN")
    display_name = property(lambda self: self.name or self.username)
