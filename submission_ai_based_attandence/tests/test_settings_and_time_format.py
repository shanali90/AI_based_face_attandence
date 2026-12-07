"""Tests for shared 12h/24h time formatting and editable Settings API."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time

import pytest
from cryptography.fernet import Fernet

from app import create_app
from app.extensions import db
from app.models.admin import Admin
from app.models.attendance import AttendanceRecord
from app.models.audit_log import AuditLog
from app.models.setting import Setting
from app.models.user import User
from app.services.attendance import process_verified_attendance
from app.services.security import hash_password
from app.services.seed import seed_first_admin
from app.services.settings import get_setting
from app.time_format import format_datetime, format_generated_at, format_time, get_time_format
from app.timezone import KARACHI_TZ
from tests.conftest import HTTPSFlaskClient, fetch_csrf_token


def _login(client, username: str, password: str) -> str:
    csrf = fetch_csrf_token(client)
    resp = client.post(
        "/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRFToken": csrf},
    )
    assert resp.status_code == 200
    return fetch_csrf_token(client)


@pytest.mark.parametrize(
    ("value", "expected_12h", "expected_24h"),
    [
        (time(0, 0), "12:00 AM", "00:00"),
        (time(0, 5), "12:05 AM", "00:05"),
        (time(9, 4), "9:04 AM", "09:04"),
        (time(11, 59), "11:59 AM", "11:59"),
        (time(12, 0), "12:00 PM", "12:00"),
        (time(12, 30), "12:30 PM", "12:30"),
        (time(17, 30), "5:30 PM", "17:30"),
        (time(23, 59), "11:59 PM", "23:59"),
        ("00:00", "12:00 AM", "00:00"),
        ("12:00", "12:00 PM", "12:00"),
        ("09:04", "9:04 AM", "09:04"),
        ("17:30", "5:30 PM", "17:30"),
        (datetime(2026, 12, 7, 0, 0, tzinfo=KARACHI_TZ), "12:00 AM", "00:00"),
        (datetime(2026, 12, 7, 12, 0, tzinfo=KARACHI_TZ), "12:00 PM", "12:00"),
        (datetime(2026, 12, 7, 7, 0, tzinfo=UTC), "12:00 PM", "12:00"),
        (datetime(2026, 12, 6, 19, 0, tzinfo=UTC), "12:00 AM", "00:00"),
    ],
)
def test_shared_python_time_formatter_12h_and_24h_edge_cases(value, expected_12h, expected_24h):
    assert format_time(value, time_format="12h") == expected_12h
    assert format_time(value, time_format="24h") == expected_24h


def test_shared_python_formatter_seconds_datetime_and_generated_at(app):
    dt_midnight = datetime(2026, 12, 7, 0, 0, 5, tzinfo=KARACHI_TZ)
    dt_noon = datetime(2026, 12, 7, 12, 0, 9, tzinfo=KARACHI_TZ)
    dt_gen = datetime(2026, 12, 7, 10, 44, 59, tzinfo=KARACHI_TZ)

    assert format_time(dt_midnight, time_format="12h", include_seconds=True) == "12:00:05 AM"
    assert format_time(dt_midnight, time_format="24h", include_seconds=True) == "00:00:05"
    assert format_time(dt_noon, time_format="12h", include_seconds=True) == "12:00:09 PM"
    assert format_time(dt_noon, time_format="24h", include_seconds=True) == "12:00:09"
    assert format_time(None, empty="—") == "—"

    assert format_datetime(dt_gen, time_format="12h", include_tz=True) == "7 Dec 2026, 10:44 AM PKT"
    assert format_datetime(dt_gen, time_format="24h", include_tz=True) == "7 Dec 2026, 10:44 PKT"
    assert format_generated_at(dt_gen, time_format="12h") == "Generated: 7 Dec 2026, 10:44 AM PKT"
    assert format_generated_at(dt_gen, time_format="24h") == "Generated: 7 Dec 2026, 10:44 PKT"

    with app.app_context():
        assert get_time_format() == "12h"


def test_settings_api_auth_roles_validation_and_secrets_protection(app, client, seeded_admin):
    app.config["SECRET_KEY"] = "super-secret-value-never-exposed-123456"
    app.config["CRON_SECRET"] = "cron-secret-value-never-exposed"
    app.config["SMTP_PASSWORD"] = "smtp-password-never-exposed"

    # Anonymous -> 401
    assert client.get("/api/settings").status_code == 401
    csrf = fetch_csrf_token(client)
    assert client.put("/api/settings", json={"TIME_FORMAT": "24h"}, headers={"X-CSRFToken": csrf}).status_code == 401
    assert client.post("/api/settings/reset", json={"group": "display"}, headers={"X-CSRFToken": csrf}).status_code == 401

    # Viewer -> 200 read-only on GET, 403 on PUT/PATCH/reset
    with app.app_context():
        db.session.add(
            Admin(
                username="settings-viewer",
                password_hash=hash_password("ViewerPass!123"),
                role="viewer",
                active=True,
            )
        )
        db.session.commit()

    viewer_csrf = _login(client, "settings-viewer", "ViewerPass!123")
    viewer_get = client.get("/api/settings")
    assert viewer_get.status_code == 200
    assert viewer_get.get_json()["read_only"] is True
    assert viewer_get.get_json()["editable"] is False

    assert client.put(
        "/api/settings",
        json={"TIME_FORMAT": "24h"},
        headers={"X-CSRFToken": viewer_csrf},
    ).status_code == 403
    assert client.patch(
        "/api/settings",
        json={"TIME_FORMAT": "24h"},
        headers={"X-CSRFToken": viewer_csrf},
    ).status_code == 403
    assert client.post(
        "/api/settings/reset",
        json={"group": "display"},
        headers={"X-CSRFToken": viewer_csrf},
    ).status_code == 403

    # Admin login; missing CSRF -> 400
    admin_csrf = _login(client, seeded_admin.username, seeded_admin.password)
    assert client.put("/api/settings", json={"TIME_FORMAT": "24h"}).status_code == 400
    assert client.post("/api/settings/reset", json={"group": "display"}).status_code == 400

    # Secrets and non-editable thresholds/liveness settings must never be exposed or editable
    admin_get = client.get("/api/settings")
    assert admin_get.status_code == 200
    raw_get = admin_get.get_data(as_text=True)
    for forbidden in (
        "SECRET_KEY",
        "FERNET_KEY",
        "CRON_SECRET",
        "SMTP_PASSWORD",
        "super-secret-value-never-exposed-123456",
        "cron-secret-value-never-exposed",
        "smtp-password-never-exposed",
    ):
        assert forbidden not in raw_get

    forbidden_keys = [
        {"SECRET_KEY": "hacked"},
        {"FERNET_KEY": "hacked"},
        {"CRON_SECRET": "hacked"},
        {"SMTP_PASSWORD": "hacked"},
        {"LIVENESS_TIMEOUT_SECONDS": 2.0},
        {"LIVENESS_BLINK_EAR_THRESHOLD": 0.1},
        {"LIVENESS_MATCH_THRESHOLD": 0.2},
        {"MATCH_THRESHOLD": 0.2},
        {"MATCH_MARGIN": 0.01},
        {"SAME_PERSON_THRESHOLD": 0.1},
    ]
    for bad_payload in forbidden_keys:
        resp = client.put("/api/settings", json=bad_payload, headers={"X-CSRFToken": admin_csrf})
        assert resp.status_code == 400, bad_payload
        assert "cannot be modified" in resp.get_json()["error"].lower()

    # Validation errors return plain-language 400 errors
    invalid_payloads = [
        {"TIME_FORMAT": "48h"},
        {"WORK_START": "25:00"},
        {"WORK_END": "invalid"},
        {"WORK_START": "18:00", "WORK_END": "17:00"},
        {"LATE_AFTER": -1},
        {"LATE_AFTER": 999},
        {"LATE_AFTER": True},
        {"MIN_CHECKOUT_GAP_MINUTES": -5},
        {"MIN_CHECKOUT_GAP_MINUTES": 1000},
        {"WORKING_DAYS": []},
        {"WORKING_DAYS": "9"},
        {"KIOSK_MODE": "manual_only"},
    ]
    for bad_payload in invalid_payloads:
        resp = client.put("/api/settings", json=bad_payload, headers={"X-CSRFToken": admin_csrf})
        assert resp.status_code == 400, bad_payload
        assert resp.get_json().get("error")


def test_settings_save_audit_cache_immediate_effect_and_reset(app, client, seeded_admin):
    csrf = _login(client, seeded_admin.username, seeded_admin.password)

    with app.app_context():
        user = User(name="Policy User", employee_id="EMP-SET-01", active=True)
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    # Save valid changes across all 3 groups
    save_resp = client.put(
        "/api/settings",
        json={
            "WORK_START": "10:00",
            "LATE_AFTER": 10,
            "WORK_END": "18:00",
            "WORKING_DAYS": [0, 1, 2, 3, 4, 5],
            "KIOSK_MODE": "check_in",
            "MIN_CHECKOUT_GAP_MINUTES": 30,
            "TIME_FORMAT": "24h",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert save_resp.status_code == 200
    saved = save_resp.get_json()
    assert saved["time_format"] == "24h"
    assert saved["work_start"] == "10:00"
    assert saved["work_start_display"] == "10:00"
    assert saved["work_end_display"] == "18:00"
    assert saved["late_cutoff_display"] == "10:10"
    assert saved["kiosk_mode"] == "check_in"
    assert saved["min_checkout_gap_minutes"] == 30
    assert saved["working_day_indices"] == [0, 1, 2, 3, 4, 5]

    # Audit log recorded old and new values without secrets
    with app.app_context():
        assert Setting.query.count() == 7
        audit = AuditLog.query.filter_by(action="settings.updated").one()
        details = json.loads(audit.details or "{}")
        assert details["changes"]["TIME_FORMAT"] == {"old": "12h", "new": "24h"}
        assert details["changes"]["WORK_START"] == {"old": "09:00", "new": "10:00"}
        assert "SECRET_KEY" not in (audit.details or "")

    # Next requests immediately reflect the new settings without restart:
    # 1. Attendance policy: 10:05 is present (<= 10:10), check_out ignored because KIOSK_MODE=check_in
    with app.app_context():
        res_in = process_verified_attendance(
            user_id=user_id,
            kiosk_name="K1",
            timestamp=datetime(2026, 12, 7, 10, 5, tzinfo=KARACHI_TZ),
        )
        assert res_in["status"] == "present"
        res_second = process_verified_attendance(
            user_id=user_id,
            kiosk_name="K1",
            timestamp=datetime(2026, 12, 7, 18, 0, tzinfo=KARACHI_TZ),
        )
        assert res_second["state"] == "already_marked"
        assert res_second["check_out"] is None

    # 2. Today, Kiosk HTML, Reports JSON & Export reflect TIME_FORMAT="24h" immediately
    today_api = client.get("/api/dashboard/today")
    assert today_api.get_json()["time_format"] == "24h"
    assert 'data-time-format="24h"' in client.get("/admin/today").get_data(as_text=True)
    assert 'data-time-format="24h"' in client.get("/kiosk").get_data(as_text=True)

    daily_report = client.get("/api/reports/daily?date=2026-12-07").get_json()
    assert daily_report["time_format"] == "24h"
    assert daily_report["rows"][0]["check_in"] == "10:05"

    csv_export = client.get("/api/reports/export?type=daily&date=2026-12-07&format=csv")
    csv_text = csv_export.data.decode("utf-8-sig")
    assert "10:05" in csv_text
    assert "AM" not in csv_text

    # 3. Reset display group back to default ('12h') -> immediate effect
    reset_resp = client.post(
        "/api/settings/reset",
        json={"group": "display"},
        headers={"X-CSRFToken": csrf},
    )
    assert reset_resp.status_code == 200
    assert reset_resp.get_json()["time_format"] == "12h"
    assert 'data-time-format="12h"' in client.get("/kiosk").get_data(as_text=True)

    daily_report_12 = client.get("/api/reports/daily?date=2026-12-07").get_json()
    assert daily_report_12["rows"][0]["check_in"] == "10:05 AM"
    with app.app_context():
        assert AuditLog.query.filter_by(action="settings.reset").count() == 1


def test_settings_overrides_survive_app_restart(tmp_path):
    key = Fernet.generate_key().decode("ascii")
    db_path = tmp_path / "settings-restart.db"
    uri = "sqlite:///" + str(db_path).replace("\\", "/")

    app1 = create_app(
        "testing",
        config_overrides={"SQLALCHEMY_DATABASE_URI": uri, "FERNET_KEY": key},
    )
    app1.test_client_class = HTTPSFlaskClient
    with app1.app_context():
        db.create_all()
        seed_first_admin("admin", "AdminPass!123", "superadmin")
    c1 = app1.test_client()
    csrf1 = _login(c1, "admin", "AdminPass!123")
    resp = c1.put("/api/settings", json={"TIME_FORMAT": "24h", "WORK_START": "08:30"}, headers={"X-CSRFToken": csrf1})
    assert resp.status_code == 200
    with app1.app_context():
        db.session.remove()
        db.engine.dispose()

    app2 = create_app(
        "testing",
        config_overrides={"SQLALCHEMY_DATABASE_URI": uri, "FERNET_KEY": key},
    )
    with app2.app_context():
        assert get_setting("TIME_FORMAT") == "24h"
        assert get_setting("WORK_START") == "08:30"
        assert get_time_format() == "24h"
        db.session.remove()
        db.engine.dispose()


def test_manual_attendance_endpoint_accepts_12h_time_strings(app, client, seeded_admin):
    csrf = _login(client, seeded_admin.username, seeded_admin.password)
    with app.app_context():
        user = User(name="Twelve Hour User", employee_id="EMP-12H", active=True)
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    resp = client.post(
        "/api/attendance/manual",
        json={
            "user_id": user_id,
            "date": "2026-12-04",
            "status": "present",
            "check_in": "12:00 AM",
            "check_out": "12:00 PM",
            "reason": "12-hour input test",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert resp.status_code == 201
    with app.app_context():
        rec = AttendanceRecord.query.filter_by(user_id=user_id, date=date(2026, 12, 4)).one()
        assert rec.check_in.hour == 0 and rec.check_in.minute == 0
        assert rec.check_out.hour == 12 and rec.check_out.minute == 0
