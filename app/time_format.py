"""Shared time and datetime formatting helpers respecting TIME_FORMAT (12h | 24h)."""

from __future__ import annotations

from datetime import datetime, time
from typing import Any

from flask import has_app_context

from app.timezone import ensure_karachi, now_karachi

VALID_TIME_FORMATS = ("12h", "24h")
DEFAULT_TIME_FORMAT = "12h"
_MONTHS_SHORT = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def normalize_time_format(value: Any, *, default: str = DEFAULT_TIME_FORMAT) -> str:
    """Return '12h' or '24h', falling back to default when empty or invalid."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in VALID_TIME_FORMATS:
            return cleaned
    return default


def get_time_format() -> str:
    """Read the effective TIME_FORMAT setting (12h or 24h)."""
    if has_app_context():
        from app.services.settings import get_setting

        return normalize_time_format(get_setting("TIME_FORMAT", DEFAULT_TIME_FORMAT))
    return DEFAULT_TIME_FORMAT


def _parse_clock_parts(value: datetime | time | str) -> tuple[int, int, int] | None:
    if isinstance(value, datetime):
        localized = ensure_karachi(value)
        assert localized is not None
        return localized.hour, localized.minute, localized.second
    if isinstance(value, time):
        return value.hour, value.minute, value.second
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed_time = time.fromisoformat(text)
            return parsed_time.hour, parsed_time.minute, parsed_time.second
        except ValueError:
            pass
        for fmt in ("%I:%M %p", "%I:%M:%S %p"):
            try:
                parsed_12 = datetime.strptime(text.upper(), fmt)
                return parsed_12.hour, parsed_12.minute, parsed_12.second
            except ValueError:
                continue
        try:
            parsed_dt = datetime.fromisoformat(text)
            localized = ensure_karachi(parsed_dt)
            assert localized is not None
            return localized.hour, localized.minute, localized.second
        except ValueError:
            return None
    return None


def _parse_karachi_datetime(value: datetime | str) -> datetime | None:
    if isinstance(value, datetime):
        return ensure_karachi(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return ensure_karachi(datetime.fromisoformat(text))
        except ValueError:
            return None
    return None


def format_time(
    value: datetime | time | str | None,
    *,
    time_format: str | None = None,
    include_seconds: bool = False,
    empty: str | None = None,
) -> str | None:
    """Format a datetime, time, or ISO/HH:MM string in 12h ('9:04 AM') or 24h ('09:04')."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return empty

    parts = _parse_clock_parts(value)
    if parts is None:
        return str(value)

    hour, minute, second = parts
    fmt = (
        normalize_time_format(time_format)
        if time_format is not None
        else get_time_format()
    )
    if fmt == "24h":
        if include_seconds:
            return f"{hour:02d}:{minute:02d}:{second:02d}"
        return f"{hour:02d}:{minute:02d}"

    period = "PM" if hour >= 12 else "AM"
    hour12 = 12 if hour % 12 == 0 else hour % 12
    if include_seconds:
        return f"{hour12}:{minute:02d}:{second:02d} {period}"
    return f"{hour12}:{minute:02d} {period}"


def format_datetime(
    value: datetime | str | None,
    *,
    time_format: str | None = None,
    include_seconds: bool = False,
    include_tz: bool = False,
    empty: str = "—",
) -> str:
    """Format a datetime as '7 Dec 2026, 10:44 AM' (or 24h) in Asia/Karachi."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return empty
    localized = _parse_karachi_datetime(value)
    if localized is None:
        return str(value)
    time_str = format_time(
        localized,
        time_format=time_format,
        include_seconds=include_seconds,
        empty="",
    )
    date_part = f"{localized.day} {_MONTHS_SHORT[localized.month - 1]} {localized.year}"
    suffix = " PKT" if include_tz else ""
    return f"{date_part}, {time_str}{suffix}"


def format_generated_at(
    value: datetime | str | None = None,
    *,
    time_format: str | None = None,
) -> str:
    """Format report generation timestamps, e.g. 'Generated: 7 Dec 2026, 10:44 AM PKT'."""
    target = now_karachi() if value is None else value
    return f"Generated: {format_datetime(target, time_format=time_format, include_tz=True)}"
