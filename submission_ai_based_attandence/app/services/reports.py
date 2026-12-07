"""Pure attendance report builders; database access stays in the API layer."""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from app.time_format import format_time, get_time_format, normalize_time_format

KARACHI_TZ = ZoneInfo("Asia/Karachi")


def build_daily_report(
    report_date: date,
    *,
    users: Iterable[object],
    attendance_records: Iterable[object],
    holidays: set[date],
    working_days: set[int],
    generated_at: datetime | None = None,
    time_format: str | None = None,
) -> dict:
    """Build a daily report from supplied records without querying or mutating state."""
    resolved_format = (
        normalize_time_format(time_format) if time_format is not None else get_time_format()
    )
    records = list(attendance_records)
    all_users = {
        user.id: user
        for user in users
        if _created_date(user) <= report_date
    }
    user_rows = {
        user.id: user
        for user in all_users.values()
        if bool(user.active) and not _is_removed_user(user)
    }
    records_by_user = {
        record.user_id: record
        for record in records
        if record.user_id is not None and record.date == report_date
    }
    rows = [
        _daily_user_row(
            user,
            records_by_user.get(user_id),
            report_date,
            holidays,
            working_days,
            time_format=resolved_format,
        )
        for user_id, user in user_rows.items()
    ]

    for record in records:
        if record.date == report_date and (
            record.user_id is None
            or (
                record.user_id in all_users
                and _is_removed_user(all_users[record.user_id])
            )
        ):
            rows.append(_daily_removed_row(record, time_format=resolved_format))

    rows.sort(key=lambda row: (row["name"].casefold(), row.get("employee_id") or ""))
    expected_users = (
        sum(
            bool(user.active) and not _is_removed_user(user)
            for user in user_rows.values()
        )
        if report_date.weekday() in working_days and report_date not in holidays
        else 0
    )
    present = sum(row["status"] == "present" for row in rows)
    late = sum(row["status"] == "late" for row in rows)
    absent = sum(row["status"] == "absent" for row in rows)
    numerator = sum(
        row["status"] in {"present", "late"}
        for row in rows
        if row.get("employee_id") is not None
    )
    denominator = expected_users
    report = {
        "type": "daily",
        "date": report_date.isoformat(),
        "timezone": "Asia/Karachi",
        "time_format": resolved_format,
        "summary": {
            "present": present,
            "late": late,
            "absent": absent,
            "expected_users": denominator,
            "attendance_percent": (
                round(numerator * 100 / denominator, 2) if denominator else "N/A"
            ),
        },
        "rows": rows,
    }
    if generated_at is not None:
        report["generated_at"] = _karachi_datetime(generated_at).isoformat()
    return report


def build_monthly_report(
    month: date,
    *,
    users: Iterable[object],
    attendance_records: Iterable[object],
    holidays: set[date],
    working_days: set[int],
    generated_at: datetime | None = None,
    time_format: str | None = None,
) -> dict:
    """Build per-user monthly attendance totals and accessible day-strip values."""
    resolved_format = (
        normalize_time_format(time_format) if time_format is not None else get_time_format()
    )
    month_start = month.replace(day=1)
    days_in_month = calendar.monthrange(month.year, month.month)[1]
    month_dates = [date(month.year, month.month, day) for day in range(1, days_in_month + 1)]
    month_date_set = set(month_dates)
    user_map = {
        user.id: user
        for user in users
        if _created_date(user) <= month_dates[-1]
    }
    records_by_user: dict[int, list[object]] = {}
    orphan_records: list[object] = []
    for record in attendance_records:
        if record.date not in month_date_set:
            continue
        if record.user_id is None:
            orphan_records.append(record)
        elif record.user_id in user_map:
            records_by_user.setdefault(record.user_id, []).append(record)

    rows = [
        _monthly_user_row(
            user,
            records_by_user.get(user_id, []),
            month_dates,
            holidays,
            working_days,
            _created_date(user),
            time_format=resolved_format,
        )
        for user_id, user in user_map.items()
    ]
    rows.extend(
        _monthly_orphan_row(record, month_dates, time_format=resolved_format)
        for record in orphan_records
    )
    rows.sort(
        key=lambda row: (
            row["attendance_percent"] == "N/A",
            -(row["attendance_percent"] if isinstance(row["attendance_percent"], (int, float)) else 0),
            row["name"].casefold(),
        )
    )

    total_expected = sum(row["expected_working_days"] for row in rows)
    total_attended = sum(row["_expected_attended_days"] for row in rows)
    summary = {
        "days_present": sum(row["days_present"] for row in rows),
        "days_late": sum(row["days_late"] for row in rows),
        "days_absent": sum(row["days_absent"] for row in rows),
        "manual_entries": sum(row["manual_entries"] for row in rows),
        "total_worked_hours": round(sum(row["total_worked_hours"] for row in rows), 2),
        "expected_working_days": total_expected,
        "attendance_percent": (
            round(total_attended * 100 / total_expected, 2) if total_expected else "N/A"
        ),
    }
    for row in rows:
        row.pop("_expected_attended_days", None)

    report = {
        "type": "monthly",
        "month": month_start.strftime("%Y-%m"),
        "timezone": "Asia/Karachi",
        "time_format": resolved_format,
        "summary": summary,
        "rows": rows,
    }
    if generated_at is not None:
        report["generated_at"] = _karachi_datetime(generated_at).isoformat()
    return report


def _daily_user_row(
    user: object,
    record: object | None,
    report_date: date,
    holidays: set[date],
    working_days: set[int],
    *,
    time_format: str,
) -> dict:
    name, employee_id = _user_display_identity(user)
    if record is None:
        status = (
            "holiday"
            if report_date in holidays
            else "off-day"
            if report_date.weekday() not in working_days
            else "absent"
        )
        return {
            "user_id": user.id,
            "name": name,
            "employee_id": employee_id,
            "status": status,
            "check_in": None,
            "check_out": None,
            "worked_hours": None,
            "source": None,
            "flagged": False,
        }
    status = _normalized_status(record.status)
    return {
        "user_id": user.id,
        "name": name,
        "employee_id": employee_id,
        "status": status,
        "check_in": format_time(record.check_in, time_format=time_format),
        "check_out": format_time(record.check_out, time_format=time_format),
        "worked_hours": _worked_hours(record.check_in, record.check_out),
        "source": record.source,
        "flagged": bool(record.flagged),
    }


def _daily_removed_row(record: object, *, time_format: str) -> dict:
    return {
        "user_id": None,
        "name": "Removed user",
        "employee_id": None,
        "status": _normalized_status(record.status),
        "check_in": format_time(record.check_in, time_format=time_format),
        "check_out": format_time(record.check_out, time_format=time_format),
        "worked_hours": _worked_hours(record.check_in, record.check_out),
        "source": record.source,
        "flagged": bool(record.flagged),
    }


def _monthly_user_row(
    user: object,
    records: list[object],
    month_dates: list[date],
    holidays: set[date],
    working_days: set[int],
    created_date: date,
    *,
    time_format: str,
) -> dict:
    record_map = {record.date: record for record in records}
    expected_dates = {
        day
        for day in month_dates
        if day >= created_date and day.weekday() in working_days and day not in holidays
    }
    days: list[dict] = []
    days_present = days_late = days_absent = manual_entries = 0
    expected_attended_days = 0
    worked_hours = 0.0
    check_in_minutes: list[float] = []

    for day in month_dates:
        record = record_map.get(day)
        if record is None:
            status = "absent" if day in expected_dates else "off"
        else:
            status = _normalized_status(record.status)
            if record.source == "manual":
                manual_entries += 1
            hours = _worked_hours(record.check_in, record.check_out)
            if isinstance(hours, (int, float)):
                worked_hours += hours
            if record.check_in is not None:
                localized = _karachi_datetime(record.check_in)
                check_in_minutes.append(
                    localized.hour * 60 + localized.minute + localized.second / 60
                )

        if status in {"present", "late", "absent"}:
            days_present += status == "present"
            days_late += status == "late"
            days_absent += status == "absent"
            if day in expected_dates and status in {"present", "late"}:
                expected_attended_days += 1
        days.append(
            {
                "date": day.isoformat(),
                "status": "off" if day < created_date else status,
                "label": f"{day.strftime('%B')} {day.day}: "
                f"{'off day' if day < created_date or status == 'off' else status}",
            }
        )

    expected_count = len(expected_dates)
    percent = round(expected_attended_days * 100 / expected_count, 2) if expected_count else "N/A"
    average = _average_time(check_in_minutes, time_format=time_format)
    name, employee_id = _user_display_identity(user)
    return {
        "user_id": user.id,
        "name": name,
        "employee_id": employee_id,
        "days_present": days_present,
        "days_late": days_late,
        "days_absent": days_absent,
        "manual_entries": manual_entries,
        "total_worked_hours": round(worked_hours, 2),
        "average_check_in_time": average,
        "expected_working_days": expected_count,
        "attendance_percent": percent,
        "days": days,
        "_expected_attended_days": expected_attended_days,
    }


def _monthly_orphan_row(
    record: object,
    month_dates: list[date],
    *,
    time_format: str,
) -> dict:
    status = _normalized_status(record.status)
    days = [
        {
            "date": day.isoformat(),
            "status": status if day == record.date else "off",
            "label": f"{day.strftime('%B')} {day.day}: "
            f"{status if day == record.date else 'history unavailable'}",
        }
        for day in month_dates
    ]
    hours = _worked_hours(record.check_in, record.check_out)
    return {
        "user_id": None,
        "name": "Removed user",
        "employee_id": None,
        "days_present": int(status == "present"),
        "days_late": int(status == "late"),
        "days_absent": int(status == "absent"),
        "manual_entries": int(record.source == "manual"),
        "total_worked_hours": hours if isinstance(hours, (int, float)) else 0.0,
        "average_check_in_time": format_time(record.check_in, time_format=time_format),
        "expected_working_days": 0,
        "attendance_percent": "N/A",
        "days": days,
        "_expected_attended_days": 0,
    }


def _is_removed_user(user: object) -> bool:
    employee_id = str(getattr(user, "employee_id", "") or "").upper()
    name = str(getattr(user, "name", "") or "").casefold()
    return employee_id.startswith("ANON-") or name.startswith("deleted user")


def _user_display_identity(user: object) -> tuple[str, str | None]:
    if _is_removed_user(user):
        return "Removed user", None
    return str(user.name), str(user.employee_id)


def _created_date(user: object) -> date:
    created = user.created_at
    return created.date() if isinstance(created, datetime) else created


def _normalized_status(status: str) -> str:
    return "present" if status == "manual" else status


def _karachi_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=KARACHI_TZ)
    return value.astimezone(KARACHI_TZ)


def _worked_hours(check_in: datetime | None, check_out: datetime | None) -> float | str | None:
    if check_in is None:
        return None
    if check_out is None:
        return "No check-out"
    elapsed = (_karachi_datetime(check_out) - _karachi_datetime(check_in)).total_seconds()
    return round(max(0.0, elapsed / 3600), 2)


def _average_time(minutes_values: list[float], *, time_format: str) -> str | None:
    if not minutes_values:
        return None
    rounded = round(sum(minutes_values) / len(minutes_values))
    rounded %= 24 * 60
    return format_time(time(hour=rounded // 60, minute=rounded % 60), time_format=time_format)
