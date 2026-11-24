"""系统配置与北京时间工具模块。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable

BEIJING_TZ = timezone(timedelta(hours=8))

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "hotel_booking.db"

# 业务规则常量（对应需求文档与状态图）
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
    """返回当前北京时间（去掉微秒以便存储和展示）。"""
    return datetime.now(BEIJING_TZ).replace(microsecond=0)


def ensure_beijing_dt(value: datetime) -> datetime:
    """将 datetime 标准化为北京时间。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=BEIJING_TZ)
    return value.astimezone(BEIJING_TZ)


def format_dt(value: datetime | None) -> str | None:
    """将 datetime 格式化为 ISO-8601 字符串。"""
    if value is None:
        return None
    return ensure_beijing_dt(value).isoformat()


def parse_dt(value: str | None) -> datetime | None:
    """从 ISO-8601 字符串解析为北京时间 datetime。"""
    if not value:
        return None
    return ensure_beijing_dt(datetime.fromisoformat(value))


def parse_date(value: str | date) -> date:
    """将 YYYY-MM-DD 字符串或 date 对象转为 date。"""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value))


def date_range(start_date: date, end_date_exclusive: date) -> list[date]:
    """返回 [start_date, end_date_exclusive) 范围内的所有日期。"""
    days = (end_date_exclusive - start_date).days
    return [start_date + timedelta(days=offset) for offset in range(max(0, days))]


def date_range_inclusive(start_date: date, end_date: date) -> list[date]:
    """返回 [start_date, end_date] 闭区间内的所有日期。"""
    days = (end_date - start_date).days + 1
    return [start_date + timedelta(days=offset) for offset in range(max(0, days))]


def cancel_cutoff_time(check_in_date: date) -> datetime:
    """计算入住日前一天 18:00（北京时间）的修改/免费取消截止时间。"""
    prev_day = check_in_date - timedelta(days=1)
    return datetime.combine(prev_day, time(CANCEL_MODIFY_CUTOFF_HOUR, 0), tzinfo=BEIJING_TZ)


def no_show_cutoff_time(check_in_date: date) -> datetime:
    """计算入住日次日 12:00（北京时间）的未入住判定时间。"""
    next_day = check_in_date + timedelta(days=1)
    return datetime.combine(next_day, time(NO_SHOW_CUTOFF_HOUR, 0), tzinfo=BEIJING_TZ)


def mask_phone(phone: str) -> str:
    """按 REQ-026 隐藏手机号中间四位，例如 138****1234。"""
    cleaned = phone.strip()
    if len(cleaned) >= 7:
        return f"{cleaned[:3]}****{cleaned[-4:]}"
    return cleaned
