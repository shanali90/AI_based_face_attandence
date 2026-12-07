"""Attendance business logic, kiosk rules, holidays, auto-absent, and manual overrides."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any

from flask import has_app_context
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.admin import Admin
from app.models.attendance import VALID_ATTENDANCE_STATUSES, AttendanceRecord
from app.models.holiday import Holiday
from app.models.user import User
from app.services.audit import record_audit
from app.services.settings import get_setting
from app.timezone import ensure_karachi, now_karachi, today_karachi

VALID_KIOSK_MODES = ("auto", "check_in", "check_out")
_DAY_NAME_MAP = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}


def _cfg(key: str, default: Any) -> Any:
    if has_app_context():
        return get_setting(key, default)
    return default


def parse_working_days(spec: str | Sequence[int] | None) -> set[int]:
    """Parse WORKING_DAYS config (e.g. '0,1,2,3,4' or 'mon,tue,wed,thu,fri')."""
    if spec is None:
        return {0, 1, 2, 3, 4}
    if not isinstance(spec, str):
        return {int(d) for d in spec if 0 <= int(d) <= 6}

    days: set[int] = set()
    for token in spec.split(","):
        cleaned = token.strip().lower()
        if not cleaned:
            continue
        if cleaned.isdigit():
            val = int(cleaned)
            if 0 <= val <= 6:
                days.add(val)
        elif cleaned in _DAY_NAME_MAP:
            days.add(_DAY_NAME_MAP[cleaned])
        else:
            raise ValueError(f"Invalid working day token: {token!r}")
    return days


def is_holiday_or_non_working(target_date: date) -> tuple[bool, str | None]:
    """Return (True, reason) if target_date is a configured Holiday or non-working day."""
    if Holiday.query.filter_by(date=target_date).first() is not None:
        return True, "holiday"
    working_days = parse_working_days(_cfg("WORKING_DAYS", "0,1,2,3,4"))
    if target_date.weekday() not in working_days:
        return True, "non_working_day"
    return False, None


def _compute_auto_status(check_in_dt: datetime) -> str:
    """Determine 'present' vs 'late' in Asia/Karachi using WORK_START and LATE_AFTER."""
    start_str = str(_cfg("WORK_START", _cfg("WORKDAY_START_TIME", "09:00")))
    late_after_minutes = int(_cfg("LATE_AFTER", _cfg("LATE_AFTER_MINUTES", 15)))
    hour_str, minute_str = start_str.split(":", 1)
    start_dt = datetime.combine(
        check_in_dt.date(),
        time(hour=int(hour_str), minute=int(minute_str)),
        tzinfo=check_in_dt.tzinfo,
    )
    cutoff_dt = start_dt + timedelta(minutes=late_after_minutes)
    return "late" if check_in_dt > cutoff_dt else "present"


def _serialize_attendance(record: AttendanceRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "user_id": record.user_id,
        "date": record.date.isoformat(),
        "check_in": record.check_in.isoformat() if record.check_in else None,
        "check_out": record.check_out.isoformat() if record.check_out else None,
        "status": record.status,
        "source": record.source,
        "flagged": record.flagged,
        "notes": record.notes,
    }


def mark_auto_attendance(
    user_id: int,
    timestamp: datetime | None = None,
    ip: str | None = None,
    actor: str = "kiosk:auto",
) -> tuple[AttendanceRecord, bool]:
    """Record daily automatic check-in for a user if not already marked today.

    Returns (record, created) where created=False indicates an existing record
    for (user_id, date) prevented a duplicate entry.
    """
    user = db.session.get(User, user_id)
    if user is None or not user.active:
        raise ValueError(f"Active user {user_id} not found.")

    ts = ensure_karachi(timestamp) if timestamp is not None else now_karachi()
    assert ts is not None
    attendance_date = ts.date()

    existing = AttendanceRecord.query.filter_by(
        user_id=user_id,
        date=attendance_date,
    ).first()
    if existing is not None:
        return existing, False

    status = _compute_auto_status(ts)
    record = AttendanceRecord(
        user_id=user_id,
        date=attendance_date,
        check_in=ts,
        status=status,
        source="auto",
        flagged=False,
    )
    db.session.add(record)

    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        concurrent_existing = AttendanceRecord.query.filter_by(
            user_id=user_id,
            date=attendance_date,
        ).one()
        return concurrent_existing, False

    record_audit(
        actor=actor,
        action="attendance.checkin",
        target=f"user:{user_id}",
        ip=ip,
        details={
            "date": attendance_date.isoformat(),
            "status": status,
            "source": "auto",
        },
    )
    db.session.commit()
    return record, True


def process_verified_attendance(
    *,
    user_id: int,
    kiosk_name: str,
    timestamp: datetime | None = None,
    ip: str | None = None,
) -> dict[str, Any]:
    """Apply check-in / check-out / already_marked rules for a liveness-verified user."""
    mode = str(_cfg("KIOSK_MODE", "auto")).strip().lower()
    if mode not in VALID_KIOSK_MODES:
        raise ValueError(f"Unsupported KIOSK_MODE: {mode!r}")

    min_gap_minutes = int(_cfg("MIN_CHECKOUT_GAP_MINUTES", 60))
    ts = ensure_karachi(timestamp) if timestamp is not None else now_karachi()
    assert ts is not None
    att_date = ts.date()
    actor = f"kiosk:{kiosk_name}"

    existing = AttendanceRecord.query.filter_by(user_id=user_id, date=att_date).first()
    if existing is None:
        if mode == "check_out":
            return {
                "state": "already_marked",
                "reason": "no_checkin_for_checkout",
                "date": att_date.isoformat(),
                "status": None,
                "check_in": None,
                "check_out": None,
            }

        record, created = mark_auto_attendance(
            user_id=user_id,
            timestamp=ts,
            ip=ip,
            actor=actor,
        )
        if not created:
            return {
                "state": "already_marked",
                "date": record.date.isoformat(),
                "status": record.status,
                "check_in": record.check_in.isoformat() if record.check_in else None,
                "check_out": record.check_out.isoformat() if record.check_out else None,
            }

        return {
            "state": "verified",
            "action": "check_in",
            "date": record.date.isoformat(),
            "status": record.status,
            "time": record.check_in.isoformat() if record.check_in else ts.isoformat(),
            "check_in": record.check_in.isoformat() if record.check_in else None,
            "check_out": None,
        }

    # Existing record found for (user_id, att_date) -> never insert a second row.
    if existing.check_out is not None or mode == "check_in" or existing.check_in is None:
        return {
            "state": "already_marked",
            "date": existing.date.isoformat(),
            "status": existing.status,
            "check_in": existing.check_in.isoformat() if existing.check_in else None,
            "check_out": existing.check_out.isoformat() if existing.check_out else None,
        }

    elapsed_minutes = (ts - existing.check_in).total_seconds() / 60.0
    if elapsed_minutes < min_gap_minutes:
        return {
            "state": "already_marked",
            "reason": "min_checkout_gap_not_met",
            "date": existing.date.isoformat(),
            "status": existing.status,
            "check_in": existing.check_in.isoformat(),
            "check_out": None,
        }

    existing.check_out = ts
    record_audit(
        actor=actor,
        action="attendance.checkout",
        target=f"user:{user_id}",
        ip=ip,
        details={
            "date": existing.date.isoformat(),
            "check_out": ts.isoformat(),
            "status": existing.status,
        },
    )
    db.session.commit()

    return {
        "state": "verified",
        "action": "check_out",
        "date": existing.date.isoformat(),
        "status": existing.status,
        "time": existing.check_out.isoformat(),
        "check_in": existing.check_in.isoformat(),
        "check_out": existing.check_out.isoformat(),
    }


def mark_absent_for_date(
    target_date: date | None = None,
    *,
    actor: str = "cron:mark_absent",
    ip: str | None = None,
) -> dict[str, Any]:
    """Idempotently mark active users with no record as absent, skipping holidays/weekends."""
    resolved_date = target_date or today_karachi()
    skip, reason = is_holiday_or_non_working(resolved_date)
    if skip:
        record_audit(
            actor=actor,
            action="attendance.mark_absent_skipped",
            target=f"date:{resolved_date.isoformat()}",
            ip=ip,
            details={"reason": reason},
            commit=True,
        )
        return {
            "status": "skipped",
            "reason": reason,
            "date": resolved_date.isoformat(),
            "marked_count": 0,
        }

    active_users = User.query.filter_by(active=True).order_by(User.id.asc()).all()
    existing_user_ids = {
        uid
        for (uid,) in db.session.query(AttendanceRecord.user_id)
        .filter(AttendanceRecord.date == resolved_date, AttendanceRecord.user_id.isnot(None))
        .all()
    }

    marked_count = 0
    for user in active_users:
        if user.id in existing_user_ids:
            continue
        record = AttendanceRecord(
            user_id=user.id,
            date=resolved_date,
            check_in=None,
            check_out=None,
            status="absent",
            source="auto",
            flagged=False,
        )
        db.session.add(record)
        try:
            db.session.flush()
            marked_count += 1
        except IntegrityError:
            db.session.rollback()

    record_audit(
        actor=actor,
        action="attendance.mark_absent",
        target=f"date:{resolved_date.isoformat()}",
        ip=ip,
        details={"marked_count": marked_count},
    )
    db.session.commit()
    return {
        "status": "completed",
        "date": resolved_date.isoformat(),
        "marked_count": marked_count,
    }


def mark_manual_attendance(
    user_id: int,
    actor: str,
    target_date: date | None = None,
    status: str = "manual",
    flagged: bool = True,
    notes: str | None = None,
    check_in: datetime | None = None,
    check_out: datetime | None = None,
    ip: str | None = None,
) -> tuple[AttendanceRecord, bool]:
    """Create a manual attendance entry if none exists for (user_id, date)."""
    user = db.session.get(User, user_id)
    if user is None:
        raise ValueError(f"User {user_id} not found.")

    now = now_karachi()
    attendance_date = target_date or now.date()

    existing = AttendanceRecord.query.filter_by(
        user_id=user_id,
        date=attendance_date,
    ).first()
    if existing is not None:
        return existing, False

    resolved_check_in = (
        ensure_karachi(check_in)
        if check_in is not None
        else (None if status == "absent" else now)
    )
    resolved_check_out = ensure_karachi(check_out) if check_out is not None else None

    record = AttendanceRecord(
        user_id=user_id,
        date=attendance_date,
        check_in=resolved_check_in,
        check_out=resolved_check_out,
        status=status,
        source="manual",
        flagged=flagged,
        notes=notes,
    )
    db.session.add(record)

    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        concurrent_existing = AttendanceRecord.query.filter_by(
            user_id=user_id,
            date=attendance_date,
        ).one()
        return concurrent_existing, False

    record_audit(
        actor=actor,
        action="attendance.manual_create",
        target=f"user:{user_id}",
        ip=ip,
        details={
            "date": attendance_date.isoformat(),
            "status": status,
            "flagged": flagged,
            "notes": notes,
        },
    )
    db.session.commit()
    return record, True


def upsert_manual_attendance(
    *,
    user_id: int,
    target_date: date,
    status: str,
    reason: str,
    admin: Admin,
    check_in: datetime | None = None,
    check_out: datetime | None = None,
    ip: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Create or edit a manual attendance record, preserving prior values in AuditLog."""
    actor = f"admin:{admin.username}"
    clean_reason = reason.strip() if isinstance(reason, str) else ""
    if not clean_reason:
        return {"error": "A non-empty reason is required for manual attendance."}, 400

    clean_status = status.strip().lower() if isinstance(status, str) else ""
    if clean_status not in VALID_ATTENDANCE_STATUSES:
        return {
            "error": f"Invalid status {status!r}; expected one of {VALID_ATTENDANCE_STATUSES}."
        }, 400

    user = db.session.get(User, user_id)
    if user is None:
        return {"error": "User not found."}, 404

    norm_in = ensure_karachi(check_in) if check_in is not None else None
    norm_out = ensure_karachi(check_out) if check_out is not None else None

    existing = AttendanceRecord.query.filter_by(user_id=user_id, date=target_date).first()
    if existing is None:
        resolved_in = norm_in if norm_in is not None else (
            None if clean_status == "absent" else now_karachi()
        )
        if resolved_in is not None and norm_out is not None and norm_out < resolved_in:
            return {"error": "check_out cannot be earlier than check_in."}, 400

        record = AttendanceRecord(
            user_id=user.id,
            date=target_date,
            check_in=resolved_in,
            check_out=norm_out,
            status=clean_status,
            source="manual",
            flagged=True,
            notes=clean_reason,
        )
        db.session.add(record)
        db.session.flush()
        record_audit(
            actor=actor,
            action="attendance.manual_create",
            target=f"user:{user.id}",
            ip=ip,
            details={
                "reason": clean_reason,
                "new": _serialize_attendance(record),
            },
        )
        db.session.commit()
        return {"updated": False, "record": _serialize_attendance(record)}, 201

    old_snapshot = _serialize_attendance(existing)
    final_in = norm_in if check_in is not None else existing.check_in
    final_out = norm_out if check_out is not None else existing.check_out
    if final_in is not None and final_out is not None and final_out < final_in:
        return {"error": "check_out cannot be earlier than check_in."}, 400

    existing.check_in = final_in
    existing.check_out = final_out
    existing.status = clean_status
    existing.source = "manual"
    existing.flagged = True
    existing.notes = clean_reason

    new_snapshot = _serialize_attendance(existing)
    record_audit(
        actor=actor,
        action="attendance.manual_update",
        target=f"user:{user.id}",
        ip=ip,
        details={
            "reason": clean_reason,
            "old": old_snapshot,
            "new": new_snapshot,
        },
    )
    db.session.commit()
    return {"updated": True, "record": new_snapshot}, 200
