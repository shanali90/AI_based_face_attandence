"""Idempotently seed synthetic demo records without biometric data."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timedelta
from math import ceil, floor

from app.consent import CONSENT_VERSION
from app.extensions import db
from app.models.attendance import AttendanceRecord
from app.models.holiday import Holiday
from app.models.kiosk import Kiosk
from app.models.unknown_event import UnknownEvent
from app.models.user import User
from app.services.attendance import is_holiday_or_non_working
from app.services.audit import record_audit
from app.timezone import KARACHI_TZ, now_karachi, today_karachi

DEMO_PEOPLE = (
    "Ayesha Siddiqui", "Bilal Ahmed", "Hira Khan", "Omar Farooq", "Sana Noor",
    "Zain Ali", "Mariam Shah", "Hamza Malik", "Noor Fatima", "Daniyal Raza",
    "Amna Iqbal", "Saad Hussain", "Laiba Tariq", "Usman Qureshi", "Eman Akhtar",
    "Rayyan Javed", "Meher Abbas", "Adnan Sheikh", "Inaya Khalid", "Farhan Mirza",
    "Anaya Hassan", "Taha Siddiqui", "Zoya Nawaz", "Arham Butt", "Minaal Ahmed",
    "Ibrahim Aslam", "Areeba Yousaf", "Shayan Mahmood", "Mahnoor Rehman", "Dawood Khan",
    "Aiman Rauf", "Faris Anwar", "Aleena Saeed", "Sameer Haider", "Mishal Qazi",
    "Haroon Zafar", "Esha Bashir", "Rohan Mehmood", "Saira Nadeem", "Kashif Ilyas",
)


def _at_time(day: date, hour: int, minute: int) -> datetime:
    return datetime.combine(day, time(hour=hour), tzinfo=KARACHI_TZ) + timedelta(minutes=minute)


def seed_demo_data() -> dict[str, int]:
    """Create missing sample people, attendance, kiosks, holiday and unknown event."""
    now = now_karachi()
    today = today_karachi()
    users_by_employee_id: dict[str, User] = {}
    people_created = 0

    for index, name in enumerate(DEMO_PEOPLE, start=1):
        employee_id = f"DEMO-{index:03d}"
        user = User.query.filter_by(employee_id=employee_id).first()
        if user is None:
            user = User(
                name=name,
                employee_id=employee_id,
                consent_version=CONSENT_VERSION,
                consent_at=now - timedelta(days=90),
                active=index != len(DEMO_PEOPLE),
                created_at=now - timedelta(days=90),
            )
            db.session.add(user)
            people_created += 1
        elif user.created_at > now - timedelta(days=30):
            user.created_at = now - timedelta(days=90)
        users_by_employee_id[employee_id] = user
    db.session.flush()

    demo_holiday_date = today - timedelta(days=10)
    if Holiday.query.filter_by(date=demo_holiday_date).first() is None:
        db.session.add(
            Holiday(
                date=demo_holiday_date,
                name="Demo Founders Day",
                description="Synthetic holiday record for dashboard previews.",
            )
        )
        holidays_created = 1
    else:
        holidays_created = 0

    kiosk_created = 0
    kiosk_names = ("Main entrance", "Staff entrance")
    for index, name in enumerate(kiosk_names):
        kiosk = Kiosk.query.filter_by(name=name).first()
        if kiosk is None:
            now_offset = timedelta(seconds=35 if index == 0 else 240)
            digest = hashlib.sha256(f"presence-demo-kiosk-{index}".encode()).hexdigest()
            kiosk = Kiosk(
                name=name,
                token_hash=digest,
                token_prefix="prs_demo",
                active=True,
                last_seen=now - now_offset,
            )
            db.session.add(kiosk)
            kiosk_created += 1
        db.session.flush()

    current_month_start = today.replace(day=1)
    previous_month_start = (current_month_start - timedelta(days=1)).replace(day=1)
    seed_start = min(today - timedelta(days=29), previous_month_start)
    working_dates = []
    for day_offset in range((today - seed_start).days, -1, -1):
        day = today - timedelta(days=day_offset)
        skip, _ = is_holiday_or_non_working(day)
        if not skip:
            working_dates.append(day)

    attendance_plans = {}
    expected_count = len(working_dates)
    month_indices: dict[tuple[int, int], list[int]] = {}
    for day_index, workday in enumerate(working_dates):
        month_indices.setdefault((workday.year, workday.month), []).append(day_index)
    if expected_count:
        for person_index, user in enumerate(users_by_employee_id.values()):
            if person_index >= len(DEMO_PEOPLE) - 4:
                attendance_rate = (0.61, 0.66, 0.70, 0.74)[person_index - (len(DEMO_PEOPLE) - 4)]
                rate_minimum, rate_maximum = 0.60, 0.75
            else:
                attendance_rate = (0.85, 0.88, 0.91, 0.94, 0.96, 0.98)[person_index % 6]
                rate_minimum, rate_maximum = 0.85, 0.98
            absent_days = set()
            for indices in month_indices.values():
                month_expected = len(indices)
                minimum = ceil(month_expected * rate_minimum)
                maximum = floor(month_expected * rate_maximum)
                attended_count = min(
                    max(round(month_expected * attendance_rate), minimum),
                    max(minimum, maximum),
                )
                absence_count = month_expected - attended_count
                recent_indices = [
                    day_index
                    for day_index in indices
                    if working_dates[day_index] >= today - timedelta(days=29)
                ]
                older_indices = [day_index for day_index in indices if day_index not in recent_indices]
                recent_absences = round(absence_count * len(recent_indices) / month_expected)
                older_absences = absence_count - recent_absences

                def rank_day(day_index: int, *, person_idx: int = person_index) -> int:
                    return (
                        (day_index + 1) * 37
                        + (person_idx + 1) * 19
                        + (day_index + 1) * (person_idx + 1) * 13
                    ) % 997

                absent_days.update(
                    sorted(recent_indices, key=rank_day)[:recent_absences]
                )
                absent_days.update(
                    sorted(older_indices, key=rank_day)[:older_absences]
                )
            attended_days = [
                day_index
                for day_index in range(expected_count)
                if day_index not in absent_days
            ]
            manual_day = (
                attended_days[(person_index // 5) % len(attended_days)]
                if person_index % 5 == 0 and attended_days
                else None
            )
            late_candidates = [
                day_index
                for day_index in attended_days
                if day_index != manual_day
            ]
            late_candidates.sort(
                key=lambda day_index: (
                    (day_index + 1) * 53
                    + (person_index + 1) * 31
                    + (day_index + 1) * (person_index + 1) * 7
                )
                % 991
            )
            late_days = set(late_candidates[: min(len(late_candidates), 1 + (person_index % 3 == 0))])
            attendance_plans[user.id] = (absent_days, late_days, manual_day)

    attendance_created = 0
    attendance_updated = 0
    manual_audits_created = 0
    for day_index, day in enumerate(working_dates):
        for person_index, user in enumerate(users_by_employee_id.values()):
            existing = AttendanceRecord.query.filter_by(user_id=user.id, date=day).first()
            was_manual = bool(existing and existing.source == "manual" and existing.flagged)
            absent_days, late_days, manual_day = attendance_plans[user.id]
            check_in = None
            source = "auto"
            flagged = False
            notes = None
            if day_index in absent_days:
                status = "absent"
            elif day_index == manual_day:
                status = "present"
                source = "manual"
                flagged = True
                notes = "Synthetic demo correction."
                check_in = _at_time(day, 9, person_index % 12)
            elif day_index in late_days:
                status = "late"
                check_in = _at_time(day, 9, 18 + person_index % 35)
            else:
                status = "present"
                check_in = _at_time(day, 8, 42 + person_index % 28)

            if existing is None:
                record = AttendanceRecord(user_id=user.id, date=day)
                db.session.add(record)
                attendance_created += 1
            else:
                record = existing
                attendance_updated += 1
            record.check_in = check_in
            record.check_out = _at_time(day, 17, person_index % 25) if check_in else None
            record.status = status
            record.source = source
            record.flagged = flagged
            record.notes = notes
            db.session.flush()
            if (
                source == "manual"
                and not was_manual
                and manual_audits_created < 8
            ):
                snapshot = {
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
                record_audit(
                    actor="admin:demo",
                    action="attendance.manual_create",
                    target=f"user:{user.id}",
                    details={"reason": notes, "new": snapshot},
                )
                manual_audits_created += 1

    if (
        UnknownEvent.query.filter(
            UnknownEvent.timestamp >= _at_time(today, 0, 0),
            UnknownEvent.timestamp < _at_time(today + timedelta(days=1), 0, 0),
        ).first()
        is None
    ):
        kiosk = Kiosk.query.filter_by(name=kiosk_names[0]).first()
        db.session.add(
            UnknownEvent(
                kiosk_id=kiosk.id if kiosk else None,
                timestamp=now - timedelta(minutes=3),
                last_seen_at=now - timedelta(minutes=2),
                occurrence_count=3,
                best_score=0.0,
            )
        )
        unknown_events_created = 1
    else:
        unknown_events_created = 0

    db.session.commit()
    return {
        "people_created": people_created,
        "attendance_created": attendance_created,
        "attendance_updated": attendance_updated,
        "kiosks_created": kiosk_created,
        "holidays_created": holidays_created,
        "unknown_events_created": unknown_events_created,
    }
