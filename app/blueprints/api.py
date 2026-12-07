"""API blueprint for health, consent, registration, kiosks, attendance, and recognition."""

from __future__ import annotations

import calendar
import hmac
import json
import re
from datetime import date, datetime, time, timedelta
from functools import wraps
from io import BytesIO

from flask import Blueprint, abort, current_app, g, jsonify, request, send_file
from sqlalchemy import func, or_
from sqlalchemy.orm import contains_eager

from app.consent import (
    CONSENT_INTRO,
    CONSENT_SECTIONS,
    CONSENT_TEXT,
    CONSENT_TITLE,
    CONSENT_VERSION,
)
from app.extensions import csrf, db
from app.models.attendance import AttendanceRecord
from app.models.audit_log import AuditLog
from app.models.daily_summary import DailySummary
from app.models.face_encoding import FaceEncoding
from app.models.holiday import Holiday
from app.models.kiosk import Kiosk
from app.models.unknown_event import UnknownEvent
from app.models.user import User
from app.services.attendance import (
    mark_absent_for_date,
    parse_working_days,
    upsert_manual_attendance,
)
from app.services.audit import get_client_ip, record_audit
from app.services.daily_summary import (
    create_previous_working_day_summary,
    mark_summary_email_sent,
    send_daily_summary_email,
    serialize_daily_summary,
)
from app.services.enrollment_integrity import get_enrollment_integrity_cache
from app.services.kiosk import authenticate_kiosk_token, create_kiosk, list_kiosks, revoke_kiosk
from app.services.model_loader import (
    get_model_status,
    get_model_status_rate_limiter,
    is_model_ready,
    retry_model_loader,
)
from app.services.pose_conventions import save_pose_calibration
from app.services.recognition_pipeline import process_recognize_request
from app.services.registration import (
    delete_user_biometric_data,
    finish_registration,
    preview_registration_pose,
    start_registration,
    submit_registration_frame,
)
from app.services.report_exports import EXPORT_TYPES, build_report_export
from app.services.reports import build_daily_report, build_monthly_report
from app.services.security import role_required
from app.services.settings import (
    EDITABLE_SETTING_KEYS,
    get_setting,
    reset_settings_group,
    save_settings,
    serialize_settings_payload,
)
from app.time_format import get_time_format
from app.timezone import KARACHI_TZ, KARACHI_TZ_NAME, ensure_karachi, now_karachi, today_karachi

api_bp = Blueprint("api", __name__, url_prefix="/api")


def _report_date(raw_value: str | None) -> tuple[date | None, tuple[dict, int] | None]:
    if not raw_value or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_value):
        return None, ({"error": "date must be a valid YYYY-MM-DD date."}, 400)
    try:
        value = date.fromisoformat(raw_value)
    except ValueError:
        return None, ({"error": "date must be a valid YYYY-MM-DD date."}, 400)
    if value > today_karachi():
        return None, ({"error": "Reports are not available for future dates."}, 400)
    return value, None


def _report_month(raw_value: str | None) -> tuple[date | None, tuple[dict, int] | None]:
    if not raw_value or not re.fullmatch(r"\d{4}-\d{2}", raw_value):
        return None, ({"error": "month must use the YYYY-MM format."}, 400)
    try:
        year, month = (int(part) for part in raw_value.split("-", 1))
        value = date(year, month, 1)
    except ValueError:
        return None, ({"error": "month must be a valid YYYY-MM month."}, 400)
    today = today_karachi()
    if (value.year, value.month) > (today.year, today.month):
        return None, ({"error": "Reports are not available for future months."}, 400)
    return value, None


def _build_daily_report_for_date(report_date: date) -> dict:
    users = User.query.order_by(User.id.asc()).all()
    records = AttendanceRecord.query.filter_by(date=report_date).order_by(
        AttendanceRecord.id.asc()
    ).all()
    holidays = {
        row[0]
        for row in db.session.query(Holiday.date).filter(Holiday.date == report_date).all()
    }
    return build_daily_report(
        report_date,
        users=users,
        attendance_records=records,
        holidays=holidays,
        working_days=parse_working_days(get_setting("WORKING_DAYS", "0,1,2,3,4")),
        generated_at=now_karachi(),
        time_format=get_time_format(),
    )


def _build_monthly_report_for_month(month: date) -> dict:
    month_end = date(
        month.year,
        month.month,
        calendar.monthrange(month.year, month.month)[1],
    )
    users = User.query.order_by(User.id.asc()).all()
    records = (
        AttendanceRecord.query.filter(
            AttendanceRecord.date >= month,
            AttendanceRecord.date <= month_end,
        )
        .order_by(AttendanceRecord.date.asc(), AttendanceRecord.id.asc())
        .all()
    )
    holidays = {
        row[0]
        for row in db.session.query(Holiday.date)
        .filter(Holiday.date >= month, Holiday.date <= month_end)
        .all()
    }
    return build_monthly_report(
        month,
        users=users,
        attendance_records=records,
        holidays=holidays,
        working_days=parse_working_days(get_setting("WORKING_DAYS", "0,1,2,3,4")),
        generated_at=now_karachi(),
        time_format=get_time_format(),
    )


@api_bp.get("/reports/daily")
@role_required("superadmin", "admin", "viewer")
def daily_report_endpoint():
    report_date, error = _report_date(request.args.get("date"))
    if error:
        return jsonify(error[0]), error[1]
    return jsonify(_build_daily_report_for_date(report_date))


@api_bp.get("/reports/monthly")
@role_required("superadmin", "admin", "viewer")
def monthly_report_endpoint():
    month, error = _report_month(request.args.get("month"))
    if error:
        return jsonify(error[0]), error[1]
    return jsonify(_build_monthly_report_for_month(month))


@api_bp.get("/reports/export")
@role_required("superadmin", "admin", "viewer")
def export_report_endpoint():
    report_type = request.args.get("type", "").strip().lower()
    export_format = request.args.get("format", "").strip().lower()
    if report_type not in {"daily", "monthly"}:
        return jsonify({"error": "type must be daily or monthly."}), 400
    if export_format not in EXPORT_TYPES:
        return jsonify({"error": "format must be csv, xlsx, or pdf."}), 400

    if report_type == "daily":
        report_date, error = _report_date(request.args.get("date"))
        if error:
            return jsonify(error[0]), error[1]
        report = _build_daily_report_for_date(report_date)
        period = report_date.isoformat()
    else:
        month, error = _report_month(request.args.get("month"))
        if error:
            return jsonify(error[0]), error[1]
        report = _build_monthly_report_for_month(month)
        period = month.strftime("%Y-%m")

    content = build_report_export(report, export_format)
    filename = f"presence-{report_type}-{period}.{export_format}"
    record_audit(
        actor=f"admin:{g.current_admin.username}",
        action="report.export",
        target=f"{report_type}:{period}",
        details={"type": report_type, "format": export_format, "period": period},
        commit=True,
    )
    return send_file(
        BytesIO(content),
        mimetype=EXPORT_TYPES[export_format],
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )


def _serialize_kiosk(kiosk: Kiosk) -> dict:
    return {
        "id": kiosk.id,
        "name": kiosk.name,
        "token_prefix": kiosk.token_prefix,
        "active": kiosk.active,
        "last_seen": kiosk.last_seen.isoformat() if kiosk.last_seen else None,
        "created_at": kiosk.created_at.isoformat() if kiosk.created_at else None,
        "revoked_at": kiosk.revoked_at.isoformat() if kiosk.revoked_at else None,
    }


def _parse_date_input(raw_date: object) -> date | None:
    if raw_date is None or raw_date == "":
        return None
    if not isinstance(raw_date, str):
        raise ValueError("date must be an ISO YYYY-MM-DD string.")
    try:
        return date.fromisoformat(raw_date.strip())
    except ValueError as exc:
        raise ValueError("date must be a valid YYYY-MM-DD date.") from exc


def _parse_datetime_or_time(raw_val: object, target_date: date) -> datetime | None:
    if raw_val is None or raw_val == "":
        return None
    if not isinstance(raw_val, str):
        raise ValueError("Timestamp must be an ISO datetime or HH:MM string.")
    cleaned = raw_val.strip()
    for fmt in ("%I:%M %p", "%I:%M:%S %p"):
        try:
            parsed_12 = datetime.strptime(cleaned.upper(), fmt).time()
            return datetime.combine(target_date, parsed_12, tzinfo=KARACHI_TZ)
        except ValueError:
            continue
    try:
        if "T" in cleaned or "+" in cleaned or (" " in cleaned and not cleaned.upper().endswith(("AM", "PM"))):
            return ensure_karachi(datetime.fromisoformat(cleaned))
        parsed_time = time.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError("Timestamp must use HH:MM, h:mm AM/PM, or ISO-8601 format.") from exc
    return datetime.combine(target_date, parsed_time, tzinfo=KARACHI_TZ)


def _query_page() -> tuple[int, tuple[dict, int] | None]:
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        return 0, ({"error": "page must be a positive integer."}, 400)
    if page < 1:
        return 0, ({"error": "page must be a positive integer."}, 400)
    return page, None


def _serialize_attendance_record(record: AttendanceRecord) -> dict:
    user = record.user
    return {
        "id": record.id,
        "user_id": record.user_id,
        "name": user.name if user else None,
        "employee_id": user.employee_id if user else None,
        "date": record.date.isoformat(),
        "check_in": record.check_in.isoformat() if record.check_in else None,
        "check_out": record.check_out.isoformat() if record.check_out else None,
        "status": record.status,
        "source": record.source,
        "flagged": record.flagged,
        "notes": record.notes,
    }


def _safe_attendance_snapshot(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    allowed = {
        "id",
        "user_id",
        "date",
        "check_in",
        "check_out",
        "status",
        "source",
        "flagged",
        "notes",
    }
    return {key: value[key] for key in allowed if key in value}


def _safe_audit_details(entry: AuditLog) -> dict | None:
    """Expose only safe allowlisted snapshots from audit details."""
    if entry.action in {"settings.updated", "settings.reset"}:
        try:
            details = json.loads(entry.details or "{}")
        except (TypeError, ValueError):
            return None
        if not isinstance(details, dict):
            return None
        safe_details: dict = {}
        group = details.get("group")
        if isinstance(group, str):
            safe_details["group"] = group
        raw_changes = details.get("changes")
        if isinstance(raw_changes, dict):
            safe_changes = {
                key: {
                    k: val[k]
                    for k in ("old", "new")
                    if k in val
                }
                for key, val in raw_changes.items()
                if key in EDITABLE_SETTING_KEYS and isinstance(val, dict)
            }
            if safe_changes:
                safe_details["changes"] = safe_changes
        return safe_details or None

    if entry.action not in {"attendance.manual_create", "attendance.manual_update"}:
        return None
    try:
        details = json.loads(entry.details or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(details, dict):
        return None
    safe_details: dict = {}
    reason = details.get("reason")
    if isinstance(reason, str):
        safe_details["reason"] = reason
    for key in ("old", "new"):
        snapshot = _safe_attendance_snapshot(details.get(key))
        if snapshot is not None:
            safe_details[key] = snapshot
    return safe_details


def _serialize_audit_entry(entry: AuditLog) -> dict:
    return {
        "id": entry.id,
        "actor": entry.actor,
        "action": entry.action,
        "target": entry.target,
        "timestamp": entry.timestamp.isoformat(),
        "details": _safe_audit_details(entry),
    }


def _model_not_ready_response():
    status = get_model_status()
    return jsonify({"state": status["state"], "message": "Face model is still loading"}), 503


def _require_model_ready(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not is_model_ready():
            return _model_not_ready_response()
        return view(*args, **kwargs)

    return wrapped


@api_bp.get("/health")
def health_check():
    """Public liveness response without operational or biometric details."""
    model_ready = bool(current_app.extensions.get("model_ready", False))
    return jsonify({"status": "ok" if model_ready else "degraded", "model_ready": model_ready}), 200


@api_bp.get("/model-status")
def model_status_endpoint():
    """Return non-sensitive face model loading progress with light IP rate limiting."""
    limiter = get_model_status_rate_limiter()
    max_requests = int(current_app.config.get("MODEL_STATUS_RATE_LIMIT_MAX_REQUESTS", 60))
    window_seconds = float(
        current_app.config.get("MODEL_STATUS_RATE_LIMIT_WINDOW_SECONDS", 10.0)
    )
    client_ip = get_client_ip() or "unknown"
    allowed, retry_after = limiter.allow(
        client_ip,
        max_requests=max_requests,
        window_seconds=window_seconds,
    )
    if not allowed:
        response = jsonify(
            {
                "error": "Too many status requests. Please wait a moment.",
                "retry_after": retry_after,
            }
        )
        response.headers["Retry-After"] = str(retry_after)
        return response, 429
    return jsonify(get_model_status()), 200


@api_bp.post("/model-retry")
@role_required("superadmin", "admin")
def model_retry_endpoint():
    """Trigger a retry for face model preparation when in error state."""
    started = retry_model_loader(current_app._get_current_object())
    status_payload = get_model_status()
    record_audit(
        actor=f"admin:{g.current_admin.username}",
        action="model.retry",
        target="model:face_recognition",
        details={"started": started, "state": status_payload["state"]},
        commit=True,
    )
    return jsonify({**status_payload, "retrying": started}), 202 if started else 200


@api_bp.get("/consent")
def get_consent_notice():
    """Return the current versioned biometric consent text."""
    return (
        jsonify(
            {
                "version": CONSENT_VERSION,
                "title": CONSENT_TITLE,
                "intro": CONSENT_INTRO,
                "sections": CONSENT_SECTIONS,
                "full_text": CONSENT_TEXT,
                "text": CONSENT_TEXT,
            }
        ),
        200,
    )


# --- Admin Dashboard & Read APIs ---


@api_bp.get("/dashboard/today")
@role_required("superadmin", "admin", "viewer")
def dashboard_today():
    """Return safe today metrics, arrivals, attention rows, and kiosk health."""
    try:
        target_date = _parse_date_input(request.args.get("date")) or today_karachi()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    active_user_ids = {
        user_id
        for (user_id,) in db.session.query(User.id).filter_by(active=True).all()
    }

    def day_records(day: date) -> list[AttendanceRecord]:
        return (
            AttendanceRecord.query.join(User)
            .options(contains_eager(AttendanceRecord.user))
            .filter(AttendanceRecord.date == day, User.active.is_(True))
            .all()
        )

    records = day_records(target_date)
    previous_records = day_records(target_date - timedelta(days=1))

    def metrics(day_records_list: list[AttendanceRecord]) -> dict[str, int]:
        checked_ids = {
            record.user_id
            for record in day_records_list
            if record.user_id is not None
        }
        return {
            "present": sum(record.status in ("present", "manual") for record in day_records_list),
            "late": sum(record.status == "late" for record in day_records_list),
            "absent": sum(record.status == "absent" for record in day_records_list),
            "not_yet_in": max(0, len(active_user_ids - checked_ids)),
        }

    current_metrics = metrics(records)
    previous_metrics = metrics(previous_records)
    checked_in = sorted(
        (record for record in records if record.check_in is not None),
        key=lambda record: record.check_in,
        reverse=True,
    )
    attention: list[dict] = []
    for record in records:
        if record.status == "late":
            attention.append(
                {
                    "kind": "late",
                    "name": record.user.name if record.user else None,
                    "employee_id": record.user.employee_id if record.user else None,
                    "time": record.check_in.isoformat() if record.check_in else None,
                }
            )
        if record.flagged:
            attention.append(
                {
                    "kind": "manual",
                    "name": record.user.name if record.user else None,
                    "employee_id": record.user.employee_id if record.user else None,
                    "time": record.check_in.isoformat() if record.check_in else None,
                }
            )

    day_start = datetime.combine(target_date, time.min, tzinfo=KARACHI_TZ)
    next_day = day_start + timedelta(days=1)
    unknown_events = (
        UnknownEvent.query.filter(
            UnknownEvent.timestamp >= day_start,
            UnknownEvent.timestamp < next_day,
        )
        .order_by(UnknownEvent.last_seen_at.desc())
        .limit(20)
        .all()
    )
    attention.extend(
        {
            "kind": "unknown",
            "count": event.occurrence_count,
            "time": event.last_seen_at.isoformat(),
        }
        for event in unknown_events
    )
    attention.sort(key=lambda item: item.get("time") or "", reverse=True)

    now = now_karachi()
    kiosk_rows = []
    for kiosk in list_kiosks():
        online = bool(
            kiosk.active
            and kiosk.last_seen is not None
            and (now - kiosk.last_seen).total_seconds() < 120
        )
        kiosk_rows.append(
            {
                "id": kiosk.id,
                "name": kiosk.name,
                "active": kiosk.active,
                "status": "online" if online else "offline",
                "last_seen": kiosk.last_seen.isoformat() if kiosk.last_seen else None,
            }
        )

    return (
        jsonify(
            {
                "date": target_date.isoformat(),
                "timezone": KARACHI_TZ_NAME,
                "time_format": get_time_format(),
                "metrics": {
                    key: {"value": value, "delta": value - previous_metrics[key]}
                    for key, value in current_metrics.items()
                },
                "arrivals": [_serialize_attendance_record(record) for record in checked_in],
                "needs_attention": attention[:30],
                "kiosks": kiosk_rows,
                "recent_days": [
                    serialize_daily_summary(summary)
                    for summary in DailySummary.query.filter(
                        DailySummary.date <= target_date
                    )
                    .order_by(DailySummary.date.desc())
                    .limit(5)
                    .all()
                ],
                "updated_at": now.isoformat(),
            }
        ),
        200,
    )


@api_bp.get("/attendance")
@role_required("superadmin", "admin", "viewer")
def list_attendance_endpoint():
    """Return filtered attendance rows with fixed-size server-side pagination."""
    page, page_error = _query_page()
    if page_error:
        return jsonify(page_error[0]), page_error[1]
    try:
        date_from = _parse_date_input(request.args.get("from"))
        date_to = _parse_date_input(request.args.get("to"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if date_from and date_to and date_from > date_to:
        return jsonify({"error": "from must not be later than to."}), 400

    query = AttendanceRecord.query.outerjoin(User).options(
        contains_eager(AttendanceRecord.user)
    )
    if date_from:
        query = query.filter(AttendanceRecord.date >= date_from)
    if date_to:
        query = query.filter(AttendanceRecord.date <= date_to)

    search = request.args.get("q", "").strip()
    if search:
        pattern = f"%{search}%"
        query = query.filter(or_(User.name.ilike(pattern), User.employee_id.ilike(pattern)))

    status_filter = request.args.get("status", "").strip().lower()
    if status_filter:
        if status_filter not in {"present", "late", "absent", "manual"}:
            return jsonify({"error": "Invalid attendance status filter."}), 400
        query = query.filter(AttendanceRecord.status == status_filter)

    source_filter = request.args.get("source", "").strip().lower()
    if source_filter:
        if source_filter not in {"auto", "manual"}:
            return jsonify({"error": "Invalid attendance source filter."}), 400
        query = query.filter(AttendanceRecord.source == source_filter)

    if request.args.get("flagged", "").strip().lower() in {"1", "true", "yes"}:
        query = query.filter(AttendanceRecord.flagged.is_(True))

    sort_key = request.args.get("sort", "date").strip().lower()
    sort_columns = {
        "date": AttendanceRecord.date,
        "name": User.name,
        "employee_id": User.employee_id,
        "check_in": AttendanceRecord.check_in,
        "check_out": AttendanceRecord.check_out,
        "status": AttendanceRecord.status,
        "source": AttendanceRecord.source,
    }
    if sort_key not in sort_columns:
        return jsonify({"error": "Invalid attendance sort field."}), 400
    sort_order = request.args.get("order", "desc").strip().lower()
    if sort_order not in {"asc", "desc"}:
        return jsonify({"error": "order must be 'asc' or 'desc'."}), 400
    sort_column = sort_columns[sort_key]
    query = query.order_by(
        sort_column.asc() if sort_order == "asc" else sort_column.desc(),
        AttendanceRecord.id.desc(),
    )

    total = query.order_by(None).count()
    items = query.offset((page - 1) * 25).limit(25).all()
    return (
        jsonify(
            {
                "items": [_serialize_attendance_record(record) for record in items],
                "pagination": {
                    "page": page,
                    "per_page": 25,
                    "total": total,
                    "pages": (total + 24) // 25,
                },
            }
        ),
        200,
    )


@api_bp.get("/attendance/<int:record_id>")
@role_required("superadmin", "admin", "viewer")
def attendance_detail_endpoint(record_id: int):
    """Return one attendance record and its safe manual-edit audit history."""
    record = db.session.get(AttendanceRecord, record_id)
    if record is None:
        return jsonify({"error": "Attendance record not found."}), 404

    history = []
    if record.user_id is not None:
        entries = (
            AuditLog.query.filter(
                AuditLog.target == f"user:{record.user_id}",
                AuditLog.action.in_(
                    ("attendance.manual_create", "attendance.manual_update")
                ),
            )
            .order_by(AuditLog.timestamp.desc())
            .limit(100)
            .all()
        )
        for entry in entries:
            details = _safe_audit_details(entry) or {}
            snapshots = [details.get("old"), details.get("new")]
            if any(
                isinstance(snapshot, dict) and snapshot.get("date") == record.date.isoformat()
                for snapshot in snapshots
            ):
                history.append(_serialize_audit_entry(entry))

    return (
        jsonify(
            {
                "record": _serialize_attendance_record(record),
                "history": history,
            }
        ),
        200,
    )


@api_bp.get("/users")
@role_required("superadmin", "admin", "viewer")
def list_users_endpoint():
    """Return searchable people metadata and enrolled-pose counts only."""
    page, page_error = _query_page()
    if page_error:
        return jsonify(page_error[0]), page_error[1]
    query = User.query
    search = request.args.get("q", "").strip()
    if search:
        pattern = f"%{search}%"
        query = query.filter(or_(User.name.ilike(pattern), User.employee_id.ilike(pattern)))

    active_filter = request.args.get("active", "").strip().lower()
    if active_filter in {"true", "1"}:
        query = query.filter(User.active.is_(True))
    elif active_filter in {"false", "0"}:
        query = query.filter(User.active.is_(False))
    elif active_filter not in {"", "all"}:
        return jsonify({"error": "active must be true, false, or all."}), 400

    total = query.count()
    users = query.order_by(User.name.asc(), User.id.asc()).offset((page - 1) * 25).limit(25).all()
    user_ids = [user.id for user in users]
    pose_counts = {}
    if user_ids:
        pose_counts = dict(
            db.session.query(FaceEncoding.user_id, func.count(FaceEncoding.id))
            .filter(FaceEncoding.user_id.in_(user_ids))
            .group_by(FaceEncoding.user_id)
            .all()
        )
    include_integrity = g.current_admin.role in {"superadmin", "admin"}
    integrity_map = (
        get_enrollment_integrity_cache().get_statuses_for_users(user_ids)
        if include_integrity and user_ids
        else {}
    )

    items = []
    for user in users:
        item = {
            "id": user.id,
            "name": user.name,
            "employee_id": user.employee_id,
            "active": user.active,
            "consent_version": user.consent_version,
            "consent_at": user.consent_at.isoformat() if user.consent_at else None,
            "enrolled_poses": pose_counts.get(user.id, 0),
        }
        if include_integrity:
            status = integrity_map.get(user.id)
            item["enrollment_status"] = status.status if status is not None else "OK"
            item["needs_reenrollment"] = bool(status.is_mixed) if status is not None else False
        items.append(item)

    return (
        jsonify(
            {
                "items": items,
                "pagination": {
                    "page": page,
                    "per_page": 25,
                    "total": total,
                    "pages": (total + 24) // 25,
                },
            }
        ),
        200,
    )


@api_bp.patch("/users/<int:user_id>/status")
@role_required("superadmin", "admin")
def update_user_status_endpoint(user_id: int):
    """Activate or deactivate a user, recording the change in the audit log."""
    payload = request.get_json(silent=True) or {}
    active = payload.get("active")
    if not isinstance(active, bool):
        return jsonify({"error": "active must be a boolean."}), 400
    user = db.session.get(User, user_id)
    if user is None:
        return jsonify({"error": "User not found."}), 404

    changed = user.active is not active
    if changed:
        user.active = active
        record_audit(
            actor=f"admin:{g.current_admin.username}",
            action="user.activated" if active else "user.deactivated",
            target=f"user:{user.id}",
            details={"active": active},
        )
        db.session.commit()
    return jsonify({"user_id": user.id, "active": user.active, "updated": changed}), 200


@api_bp.get("/audit")
@role_required("superadmin", "admin", "viewer")
def list_audit_endpoint():
    """Return filterable audit metadata, exposing details only for manual attendance."""
    page, page_error = _query_page()
    if page_error:
        return jsonify(page_error[0]), page_error[1]
    try:
        date_from = _parse_date_input(request.args.get("from"))
        date_to = _parse_date_input(request.args.get("to"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if date_from and date_to and date_from > date_to:
        return jsonify({"error": "from must not be later than to."}), 400

    query = AuditLog.query
    actor = request.args.get("actor", "").strip()
    action = request.args.get("action", "").strip()
    if actor:
        query = query.filter(AuditLog.actor.ilike(f"%{actor}%"))
    if action:
        query = query.filter(AuditLog.action.ilike(f"%{action}%"))
    if date_from:
        query = query.filter(
            AuditLog.timestamp >= datetime.combine(date_from, time.min, tzinfo=KARACHI_TZ)
        )
    if date_to:
        query = query.filter(
            AuditLog.timestamp
            < datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=KARACHI_TZ)
        )

    total = query.count()
    entries = (
        query.order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
        .offset((page - 1) * 25)
        .limit(25)
        .all()
    )
    return (
        jsonify(
            {
                "items": [_serialize_audit_entry(entry) for entry in entries],
                "pagination": {
                    "page": page,
                    "per_page": 25,
                    "total": total,
                    "pages": (total + 24) // 25,
                },
            }
        ),
        200,
    )


@api_bp.get("/settings")
@role_required("superadmin", "admin", "viewer")
def effective_settings_endpoint():
    """Expose effective attendance and display settings without secrets."""
    try:
        payload = serialize_settings_payload(admin=g.current_admin)
    except ValueError:
        current_app.logger.exception("Invalid effective settings configuration")
        return jsonify({"error": "Unable to load settings configuration."}), 500
    return jsonify(payload), 200


@api_bp.put("/settings")
@api_bp.patch("/settings")
@role_required("superadmin", "admin")
def update_settings_endpoint():
    """Validate and save runtime-editable setting overrides (admin only)."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON object with settings is required."}), 400
    response_payload, status_code = save_settings(
        payload,
        admin=g.current_admin,
        ip=get_client_ip(),
    )
    return jsonify(response_payload), status_code


@api_bp.post("/settings/reset")
@role_required("superadmin", "admin")
def reset_settings_endpoint():
    """Reset one settings group back to config defaults (admin only)."""
    payload = request.get_json(silent=True) or {}
    group = payload.get("group") if isinstance(payload, dict) else ""
    response_payload, status_code = reset_settings_group(
        str(group or ""),
        admin=g.current_admin,
        ip=get_client_ip(),
    )
    return jsonify(response_payload), status_code


# --- Registration & Data Rights (Admin + CSRF) ---


@api_bp.post("/register/start")
@role_required("superadmin", "admin")
@_require_model_ready
def register_start():
    """Start a temporary server-side registration session after validating consent."""
    payload = request.get_json(silent=True)
    strict_bool = payload is not None
    if payload is None:
        payload = request.form

    result = start_registration(
        name=payload.get("name"),
        employee_id=payload.get("employee_id"),
        consent=payload.get("consent"),
        consent_version=payload.get("consent_version"),
        admin=g.current_admin,
        strict_consent_bool=strict_bool,
    )
    return jsonify(result.payload), result.status_code


@api_bp.post("/register/frame")
@role_required("superadmin", "admin")
@_require_model_ready
def register_frame():
    """Evaluate a single registration frame for quality and requested head pose."""
    frame_file = request.files.get("frame")
    image_bytes = frame_file.read() if frame_file is not None else request.get_data(cache=False)

    session_id = (
        request.form.get("session_id")
        or request.headers.get("X-Registration-Session")
        or request.args.get("session_id")
        or ""
    )
    pose = (
        request.form.get("pose")
        or request.headers.get("X-Pose")
        or request.args.get("pose")
        or ""
    )

    result = submit_registration_frame(
        session_id=session_id,
        pose=pose,
        image_bytes=image_bytes,
        admin=g.current_admin,
    )
    return jsonify(result.payload), result.status_code


@api_bp.post("/register/pose-preview")
@role_required("superadmin", "admin")
@_require_model_ready
def register_pose_preview():
    """Return transient pose guidance without recognition, persistence, or audit logging."""
    max_bytes = int(current_app.config.get("REGISTRATION_MAX_FRAME_BYTES", 2 * 1024 * 1024))
    image_bytes = request.stream.read(max_bytes + 1)
    result = preview_registration_pose(
        session_id=request.headers.get("X-Registration-Session") or "",
        pose=request.headers.get("X-Pose") or "",
        image_bytes=image_bytes,
        admin=g.current_admin,
    )
    return jsonify(result.payload), result.status_code


@api_bp.post("/debug/pose-calibration")
def update_pose_calibration():
    """Flip one calibrated landmark sign while running in debug mode only."""
    if not current_app.debug:
        abort(404)
    return update_pose_calibration_for_admin()


@role_required("superadmin", "admin")
def update_pose_calibration_for_admin():
    """Persist a pose-direction calibration change for an administrator."""
    payload = request.get_json(silent=True) or {}
    axis = payload.get("axis")
    config_key = {"yaw": "YAW_SIGN", "pitch": "PITCH_SIGN"}.get(axis)
    if config_key is None:
        return jsonify({"error": "Choose yaw or pitch calibration."}), 400
    current_app.config[config_key] = -int(current_app.config[config_key])
    try:
        save_pose_calibration(current_app._get_current_object())
    except OSError:
        current_app.logger.exception("Unable to persist pose calibration")
        return jsonify({"error": "Could not save pose calibration."}), 500
    return jsonify(
        {
            "yaw_sign": current_app.config["YAW_SIGN"],
            "pitch_sign": current_app.config["PITCH_SIGN"],
        }
    )


@api_bp.post("/register/finish")
@role_required("superadmin", "admin")
@_require_model_ready
def register_finish():
    """Verify minimum poses & duplicate faces, then persist User and FaceEncodings."""
    try:
        payload = request.get_json(silent=True)
        if payload is None:
            payload = request.form

        raw_sid = payload.get("session_id")
        session_id = raw_sid.strip() if isinstance(raw_sid, str) else ""
        result = finish_registration(session_id=session_id, admin=g.current_admin)
        return jsonify(result.payload), result.status_code
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Unhandled exception while finishing registration")
        return jsonify({"error": "Server error, check the terminal."}), 500


@api_bp.delete("/users/<int:user_id>/data")
@role_required("superadmin", "admin")
def delete_user_data(user_id: int):
    """Hard-delete biometric encodings and anonymize or delete user after password check."""
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form

    raw_password = payload.get("password")
    password = raw_password if isinstance(raw_password, str) else ""
    result = delete_user_biometric_data(
        user_id=user_id,
        password=password,
        admin=g.current_admin,
    )
    return jsonify(result.payload), result.status_code


# --- Kiosk Management (Admin + CSRF) ---


@api_bp.post("/kiosks")
@role_required("superadmin", "admin")
def create_kiosk_endpoint():
    """Create a kiosk terminal and return its plain token once."""
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form

    raw_name = payload.get("name")
    name = raw_name if isinstance(raw_name, str) else ""
    try:
        kiosk, plain_token = create_kiosk(name=name, admin=g.current_admin)
    except ValueError as exc:
        status_code = 409 if "already exists" in str(exc) else 400
        return jsonify({"error": str(exc)}), status_code

    return jsonify({"kiosk": _serialize_kiosk(kiosk), "token": plain_token}), 201


@api_bp.get("/kiosks")
@role_required("superadmin", "admin", "viewer")
def list_kiosks_endpoint():
    """List registered kiosk terminals without exposing secret tokens."""
    return jsonify({"kiosks": [_serialize_kiosk(k) for k in list_kiosks()]}), 200


@api_bp.post("/kiosks/<int:kiosk_id>/revoke")
@api_bp.delete("/kiosks/<int:kiosk_id>")
@role_required("superadmin", "admin")
def revoke_kiosk_endpoint(kiosk_id: int):
    """Revoke an active kiosk terminal token."""
    kiosk = revoke_kiosk(kiosk_id=kiosk_id, admin=g.current_admin)
    if kiosk is None:
        return jsonify({"error": "Kiosk not found."}), 404
    return jsonify({"kiosk": _serialize_kiosk(kiosk)}), 200


# --- Holidays & Attendance Overrides (Admin + CSRF) ---


@api_bp.get("/holidays")
@role_required("superadmin", "admin", "viewer")
def list_holidays_endpoint():
    """List configured calendar holidays."""
    holidays = Holiday.query.order_by(Holiday.date.asc()).all()
    return (
        jsonify(
            {
                "holidays": [
                    {
                        "id": h.id,
                        "date": h.date.isoformat(),
                        "name": h.name,
                        "description": h.description,
                    }
                    for h in holidays
                ]
            }
        ),
        200,
    )


@api_bp.post("/holidays")
@role_required("superadmin", "admin")
def create_holiday_endpoint():
    """Register a holiday date excluded from auto-absent marking."""
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form

    try:
        target_date = _parse_date_input(payload.get("date"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    raw_name = payload.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if target_date is None or not name:
        return jsonify({"error": "Both date (YYYY-MM-DD) and name are required."}), 400

    if Holiday.query.filter_by(date=target_date).first() is not None:
        return jsonify({"error": f"Holiday already exists for {target_date.isoformat()}."}), 409

    raw_desc = payload.get("description")
    desc = raw_desc.strip() if isinstance(raw_desc, str) and raw_desc.strip() else None

    holiday = Holiday(date=target_date, name=name, description=desc)
    db.session.add(holiday)
    db.session.flush()
    record_audit(
        actor=f"admin:{g.current_admin.username}",
        action="holiday.created",
        target=f"holiday:{holiday.date.isoformat()}",
        details={"name": holiday.name},
    )
    db.session.commit()
    return (
        jsonify(
            {
                "holiday": {
                    "id": holiday.id,
                    "date": holiday.date.isoformat(),
                    "name": holiday.name,
                    "description": holiday.description,
                }
            }
        ),
        201,
    )


@api_bp.delete("/holidays/<int:holiday_id>")
@role_required("superadmin", "admin")
def delete_holiday_endpoint(holiday_id: int):
    """Remove a holiday entry."""
    holiday = db.session.get(Holiday, holiday_id)
    if holiday is None:
        return jsonify({"error": "Holiday not found."}), 404

    date_iso = holiday.date.isoformat()
    db.session.delete(holiday)
    record_audit(
        actor=f"admin:{g.current_admin.username}",
        action="holiday.deleted",
        target=f"holiday:{date_iso}",
    )
    db.session.commit()
    return jsonify({"deleted": True, "date": date_iso}), 200


@api_bp.post("/attendance/manual")
@role_required("superadmin", "admin")
def manual_attendance_endpoint():
    """Create or edit a flagged manual attendance record with required audit reason."""
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form

    raw_uid = payload.get("user_id")
    try:
        user_id = int(raw_uid)
    except (TypeError, ValueError):
        return jsonify({"error": "Valid integer user_id is required."}), 400

    try:
        parsed_date = _parse_date_input(payload.get("date"))
        target_date = parsed_date or now_karachi().date()
        check_in_dt = _parse_datetime_or_time(payload.get("check_in"), target_date)
        check_out_dt = _parse_datetime_or_time(payload.get("check_out"), target_date)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    raw_status = payload.get("status")
    status = raw_status if isinstance(raw_status, str) else ""
    raw_reason = payload.get("reason")
    reason = raw_reason if isinstance(raw_reason, str) else ""

    response_payload, status_code = upsert_manual_attendance(
        user_id=user_id,
        target_date=target_date,
        status=status,
        reason=reason,
        admin=g.current_admin,
        check_in=check_in_dt,
        check_out=check_out_dt,
    )
    return jsonify(response_payload), status_code


# --- Cron Auto-Absent (Bearer CRON_SECRET) ---


def _cron_authorization_error() -> tuple[dict, int] | None:
    configured_secret = str(current_app.config.get("CRON_SECRET", "")).strip()
    if not configured_secret or configured_secret.startswith("replace-with-"):
        return {"error": "CRON_SECRET is not configured."}, 503

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return {"error": "Bearer token required."}, 401

    provided_token = auth_header[7:].strip()
    if not provided_token or not hmac.compare_digest(provided_token, configured_secret):
        return {"error": "Invalid cron bearer token."}, 401
    return None


@api_bp.post("/cron/mark-absent")
@csrf.exempt
def cron_mark_absent():
    """Idempotently mark absent users for a date using Bearer CRON_SECRET auth."""
    auth_error = _cron_authorization_error()
    if auth_error:
        return jsonify(auth_error[0]), auth_error[1]

    payload = request.get_json(silent=True) or {}
    raw_date = payload.get("date") or request.args.get("date")
    try:
        target_date = _parse_date_input(raw_date)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    result = mark_absent_for_date(target_date=target_date, actor="cron:api")
    return jsonify(result), 200


@api_bp.post("/cron/daily-summary")
@csrf.exempt
def cron_daily_summary():
    """Persist counts for the previous working day using Bearer CRON_SECRET auth."""
    auth_error = _cron_authorization_error()
    if auth_error:
        return jsonify(auth_error[0]), auth_error[1]

    summary, created = create_previous_working_day_summary()
    email_sent = False
    if summary.email_sent_at is None:
        email_sent = send_daily_summary_email(summary)
        if email_sent:
            mark_summary_email_sent(summary)

    return (
        jsonify(
            {
                "summary": serialize_daily_summary(summary),
                "created": created,
                "email_sent": email_sent,
            }
        ),
        201 if created else 200,
    )


# --- Kiosk Recognition Pipeline ---


@api_bp.get("/kiosk/summary")
def kiosk_today_summary():
    """Return today's aggregate attendance counts (no names) for an authenticated kiosk."""
    kiosk = authenticate_kiosk_token(request.headers.get("X-Kiosk-Token"))
    if kiosk is None:
        return jsonify({"error": "Valid kiosk token is required."}), 401

    now = now_karachi()
    kiosk.last_seen = now
    today = today_karachi()

    active_user_ids = {
        uid for (uid,) in db.session.query(User.id).filter_by(active=True).all()
    }
    records = AttendanceRecord.query.filter_by(date=today).all()

    present_count = 0
    late_count = 0
    checked_in_active_ids: set[int] = set()
    for rec in records:
        if rec.status == "present":
            present_count += 1
        elif rec.status == "late":
            late_count += 1
        if (
            rec.user_id is not None
            and rec.user_id in active_user_ids
            and rec.status in ("present", "late", "manual")
        ):
            checked_in_active_ids.add(rec.user_id)

    not_yet_in = max(0, len(active_user_ids) - len(checked_in_active_ids))
    db.session.commit()
    response = jsonify(
        {
            "date": today.isoformat(),
            "present": present_count,
            "late": late_count,
            "not_yet_in": not_yet_in,
            "total_active": len(active_user_ids),
        }
    )
    response.headers["X-Time-Format"] = get_time_format()
    return response, 200


@api_bp.post("/recognize")
def recognize_frame():
    """Evaluate a kiosk webcam frame with temporal streak, liveness, and attendance rules."""
    kiosk_token = request.headers.get("X-Kiosk-Token")
    if not is_model_ready():
        if authenticate_kiosk_token(kiosk_token) is None:
            return jsonify({"error": "Valid kiosk token is required."}), 401
        return _model_not_ready_response()

    frame_file = request.files.get("frame")
    image_bytes = frame_file.read() if frame_file is not None else request.get_data(cache=False)

    kiosk_session_id = (
        request.headers.get("X-Kiosk-Session")
        or request.form.get("session_id")
        or request.args.get("session_id")
    )
    challenge_nonce = (
        request.headers.get("X-Challenge-Nonce")
        or request.form.get("challenge_nonce")
        or request.args.get("challenge_nonce")
    )

    payload, status_code, extra_headers = process_recognize_request(
        kiosk_token=kiosk_token,
        kiosk_session_id=kiosk_session_id,
        challenge_nonce=challenge_nonce,
        image_bytes=image_bytes,
    )
    response = jsonify(payload)
    for key, val in extra_headers.items():
        response.headers[key] = val
    return response, status_code
