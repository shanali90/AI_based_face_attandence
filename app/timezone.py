"""Timezone utilities enforcing Asia/Karachi across the application."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

KARACHI_TZ_NAME = "Asia/Karachi"
KARACHI_TZ = ZoneInfo(KARACHI_TZ_NAME)


def now_karachi() -> datetime:
    """Return the current timezone-aware datetime in Asia/Karachi."""
    return datetime.now(KARACHI_TZ)


def today_karachi() -> date:
    """Return the current calendar date in Asia/Karachi."""
    return now_karachi().date()


def ensure_karachi(dt: datetime | None) -> datetime | None:
    """Normalize a datetime to timezone-aware Asia/Karachi.

    Naive datetimes are assumed to already represent Asia/Karachi wall time.
    """
    if dt is None:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=KARACHI_TZ)
    return dt.astimezone(KARACHI_TZ)
