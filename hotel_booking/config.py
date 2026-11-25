"""系统配置与北京时间工具。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable

BEIJING_TZ = timezone(timedelta(hours=8))
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "hotel_booking.db"

INVENTORY_OPEN_DAYS = 90
MAX_STAY_NIGHTS = 30
MIN_ROOMS_PER_ORDER = 1
MAX_ROOMS_PER_ORDER = 5
ORDER_CONFIRM_TIMEOUT_MINUTES = 30
CANCEL_MODIFY_CUTOFF_HOUR = 18
NO_SHOW_CUTOFF_HOUR = 12
CLOSURE_HANDLE_HOURS = 72
LOGIN_MAX_FAILED_ATTEMPTS = 5
LOGIN_LOCK_MINUTES = 15
SESSION_TTL_HOURS = 24
SCHEDULER_INTERVAL_SECONDS = 30

NowProvider = Callable[[], datetime]


def beijing_now() -> datetime:
    """返回当前北京时间（精确到秒）。"""
    return datetime.now(BEIJING_TZ).replace(microsecond=0)


def ensure_beijing_dt(value: datetime) -> datetime:
    return value.replace(tzinfo=BEIJING_TZ) if value.tzinfo is None else value.astimezone(BEIJING_TZ)


def format_dt(value: datetime | None) -> str | None:
    return None if value is None else ensure_beijing_dt(value).isoformat()


def parse_dt(value: str | None) -> datetime | None:
    return None if not value else ensure_beijing_dt(datetime.fromisoformat(value))


def parse_date(value: str | date) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value))


def date_range(start_date: date, end_exclusive: date) -> list[date]:
    """返回 [start_date, end_exclusive) 内的所有日期。"""
    return [start_date + timedelta(days=i) for i in range(max(0, (end_exclusive - start_date).days))]


def date_range_inclusive(start_date: date, end_date: date) -> list[date]:
    """返回 [start_date, end_date] 闭区间内的所有日期。"""
    return date_range(start_date, end_date + timedelta(days=1))


def cancel_cutoff_time(check_in_date: date) -> datetime:
    """入住日前一天 18:00（北京时间）。"""
    return datetime.combine(check_in_date - timedelta(days=1), time(CANCEL_MODIFY_CUTOFF_HOUR, 0), tzinfo=BEIJING_TZ)


def no_show_cutoff_time(check_in_date: date) -> datetime:
    """入住日次日 12:00（北京时间）。"""
    return datetime.combine(check_in_date + timedelta(days=1), time(NO_SHOW_CUTOFF_HOUR, 0), tzinfo=BEIJING_TZ)


def mask_phone(phone: str) -> str:
    """按 REQ-026 隐藏手机号中间四位。"""
    s = phone.strip()
    return f"{s[:3]}****{s[-4:]}" if len(s) >= 7 else s
