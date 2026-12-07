"""Admin blueprint for protected dashboard pages and status probes."""

from __future__ import annotations

from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from app.extensions import db
from app.models.admin import Admin
from app.models.daily_summary import DailySummary
from app.models.kiosk import Kiosk
from app.services.security import admin_required
from app.time_format import get_time_format
from app.timezone import KARACHI_TZ_NAME, now_karachi

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def _render_page(page: str, title: str):
    admin_id = session.get("admin_id")
    if not admin_id:
        return redirect(url_for("admin.login_page", expired="1"))

    admin = db.session.get(Admin, admin_id)
    if admin is None or not admin.active:
        session.clear()
        return redirect(url_for("admin.login_page", expired="1"))

    if page == "registration" and admin.role == "viewer":
        return redirect(url_for("admin.people_page"))

    g.current_admin = admin
    return render_template(
        "admin/app.html",
        page=page,
        title=title,
        current_admin=admin,
        read_only=admin.role == "viewer",
        debug=current_app.debug,
        time_format=get_time_format(),
    )


@admin_bp.get("/login")
def login_page():
    """Render the public admin login screen."""
    admin_id = session.get("admin_id")
    if admin_id:
        admin = db.session.get(Admin, admin_id)
        if admin is not None and admin.active:
            return redirect(url_for("admin.dashboard_page"))
        session.clear()
    return render_template(
        "admin/login.html",
        expired=request.args.get("expired") == "1",
        logged_out=request.args.get("logged_out") == "1",
    )


@admin_bp.get("", strict_slashes=False)
@admin_bp.get("/today")
def dashboard_page():
    return _render_page("today", "Today")


@admin_bp.get("/attendance")
def attendance_page():
    return _render_page("attendance", "Attendance")


@admin_bp.get("/people")
def people_page():
    return _render_page("people", "People")


@admin_bp.get("/people/register")
def registration_page():
    return _render_page("registration", "Register a person")


@admin_bp.get("/kiosks")
def kiosks_page():
    return _render_page("kiosks", "Kiosks")


@admin_bp.get("/holidays")
def holidays_page():
    return _render_page("holidays", "Holidays")


@admin_bp.get("/audit")
def audit_page():
    return _render_page("audit", "Audit log")


@admin_bp.get("/reports")
def reports_page():
    return _render_page("reports", "Reports")


@admin_bp.get("/settings")
def settings_page():
    return _render_page("settings", "Settings")


@admin_bp.get("/status")
@admin_required
def admin_status():
    """Authenticated health/status probe for the admin control plane."""
    admin = g.current_admin
    return (
        jsonify(
            {
                "service": "admin",
                "status": "ok",
                "admin": {
                    "id": admin.id,
                    "username": admin.username,
                    "role": admin.role,
                },
                "timezone": KARACHI_TZ_NAME,
                "server_time": now_karachi().isoformat(),
            }
        ),
        200,
    )


@admin_bp.get("/health")
@admin_required
def admin_health():
    """Return operational health details to authenticated administrators only."""
    database_size = None
    database_path = db.engine.url.database
    if database_path and database_path != ":memory:":
        path = Path(database_path)
        if path.is_file():
            database_size = path.stat().st_size
    last_kiosk_seen = db.session.query(db.func.max(Kiosk.last_seen)).scalar()
    latest_summary = DailySummary.query.order_by(DailySummary.date.desc()).first()
    return jsonify(
        {
            "model_ready": bool(current_app.extensions.get("model_ready", False)),
            "database_size_bytes": database_size,
            "last_kiosk_heartbeat": last_kiosk_seen.isoformat() if last_kiosk_seen else None,
            "latest_cron_run": (
                {
                    "date": latest_summary.date.isoformat(),
                    "created_at": latest_summary.created_at.isoformat(),
                }
                if latest_summary
                else None
            ),
        }
    )
