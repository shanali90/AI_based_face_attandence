"""Counts-only summaries for previous working days."""

from __future__ import annotations

import smtplib
from datetime import date, timedelta
from email.message import EmailMessage
from typing import Any

from flask import current_app
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.attendance import AttendanceRecord
from app.models.daily_summary import DailySummary
from app.services.attendance import is_holiday_or_non_working, parse_working_days
from app.services.settings import get_setting
from app.timezone import now_karachi, today_karachi


def previous_working_day(reference_date: date | None = None) -> date:
    """Find the most recent configured working day before the reference date."""
    working_days = parse_working_days(get_setting("WORKING_DAYS", "0,1,2,3,4"))
    if not working_days:
        raise ValueError("WORKING_DAYS must include at least one weekday.")

    candidate = (reference_date or today_karachi()) - timedelta(days=1)
    while True:
        is_day_off, _reason = is_holiday_or_non_working(candidate)
        if not is_day_off:
            return candidate
        candidate -= timedelta(days=1)


def create_previous_working_day_summary() -> tuple[DailySummary, bool]:
    """Create one aggregate row, returning the row and whether it was new."""
    target_date = previous_working_day()
    existing = DailySummary.query.filter_by(date=target_date).one_or_none()
    if existing is not None:
        return existing, False

    status_counts = dict(
        db.session.query(AttendanceRecord.status, func.count(AttendanceRecord.id))
        .filter(AttendanceRecord.date == target_date)
        .group_by(AttendanceRecord.status)
        .all()
    )
    summary = DailySummary(
        date=target_date,
        present_count=status_counts.get("present", 0) + status_counts.get("manual", 0),
        late_count=status_counts.get("late", 0),
        absent_count=status_counts.get("absent", 0),
    )
    db.session.add(summary)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        concurrent_summary = DailySummary.query.filter_by(date=target_date).one_or_none()
        if concurrent_summary is None:
            raise
        return concurrent_summary, False
    return summary, True


def send_daily_summary_email(summary: DailySummary) -> bool:
    """Send only date and aggregate counts when SMTP alerts are configured."""
    host = str(current_app.config.get("SMTP_HOST", "")).strip()
    recipients = [
        address.strip()
        for address in str(current_app.config.get("ADMIN_ALERT_EMAILS", "")).split(",")
        if address.strip()
    ]
    if not host or not recipients:
        return False

    username = str(current_app.config.get("SMTP_USERNAME", "")).strip()
    password = str(current_app.config.get("SMTP_PASSWORD", ""))
    if bool(username) != bool(password):
        raise ValueError("SMTP_USERNAME and SMTP_PASSWORD must both be set or both be empty.")
    sender = str(current_app.config.get("SMTP_FROM", "")).strip() or username
    if not sender:
        raise ValueError("SMTP_FROM is required when SMTP alerts are enabled.")

    message = EmailMessage()
    message["Subject"] = f"Presence daily summary - {summary.date.isoformat()}"
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message.set_content(
        "\n".join(
            (
                f"Attendance summary for {summary.date.isoformat()} (Asia/Karachi)",
                f"Present: {summary.present_count}",
                f"Late: {summary.late_count}",
                f"Absent: {summary.absent_count}",
            )
        )
    )

    with smtplib.SMTP(
        host,
        int(current_app.config.get("SMTP_PORT", 587)),
        timeout=10,
    ) as server:
        if current_app.config.get("SMTP_USE_TLS", True):
            server.starttls()
        if username:
            server.login(username, password)
        refused: dict[str, Any] | None = server.send_message(message)
    if refused:
        raise smtplib.SMTPRecipientsRefused(refused)
    return True


def serialize_daily_summary(summary: DailySummary) -> dict[str, Any]:
    """Return only the summary date and aggregate attendance counts."""
    return {
        "date": summary.date.isoformat(),
        "present": summary.present_count,
        "late": summary.late_count,
        "absent": summary.absent_count,
    }


def mark_summary_email_sent(summary: DailySummary) -> None:
    """Persist successful email delivery for retry-safe cron requests."""
    summary.email_sent_at = now_karachi()
    db.session.commit()
