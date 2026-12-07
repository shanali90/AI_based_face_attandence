"""Tests for Phase 5 dashboard read APIs and role enforcement."""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.extensions import db
from app.models.admin import Admin
from app.models.attendance import AttendanceRecord
from app.models.audit_log import AuditLog
from app.models.face_encoding import FaceEncoding
from app.models.kiosk import Kiosk
from app.models.unknown_event import UnknownEvent
from app.models.user import User
from app.services.security import hash_password
from app.timezone import now_karachi, today_karachi
from tests.conftest import fetch_csrf_token


def _login(client, username: str, password: str) -> None:
    csrf_token = fetch_csrf_token(client)
    response = client.post(
        "/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert response.status_code == 200


def _assert_no_biometric_fields(response) -> None:
    body = response.get_data(as_text=True).lower()
    for forbidden in ("encrypted_blob", "embedding", "face_image", "raw_frame", "image_bytes"):
        assert forbidden not in body


def test_admin_read_endpoints_require_authentication(client):
    for path in (
        "/api/dashboard/today",
        "/api/attendance",
        "/api/users",
        "/api/audit",
        "/api/settings",
    ):
        assert client.get(path).status_code == 401


def test_admin_javascript_api_urls_match_registered_routes(app):
    static_js_dir = Path(__file__).parents[1] / "app" / "static" / "js"
    source = (static_js_dir / "admin.js").read_text(encoding="utf-8")
    api_urls = re.findall(r"""[`'"](/api/[^`'"]+)[`'"]""", source)
    assert api_urls

    model_loader_js = static_js_dir / "model_loader.js"
    if model_loader_js.is_file():
        model_loader_source = model_loader_js.read_text(encoding="utf-8")
        api_urls.extend(re.findall(r"""[`'"](/api/[^`'"]+)[`'"]""", model_loader_source))

    route_segments = [
        tuple(segment for segment in rule.rule.split("/") if segment)
        for rule in app.url_map.iter_rules()
        if rule.rule.startswith("/api/")
    ]

    def matches_route(path: str) -> bool:
        normalized = re.sub(r"\$\{[^}]+\}", "1", path).split("?", 1)[0].rstrip("/")
        segments = tuple(segment for segment in normalized.split("/") if segment)
        return any(
            len(segments) == len(route)
            and all(expected.startswith("<") or expected == actual for actual, expected in zip(segments, route, strict=True))
            for route in route_segments
        )

    assert matches_route("/api/model-status")
    assert matches_route("/api/model-retry")

    missing = [url for url in api_urls if not matches_route(url)]
    assert not missing, f"Admin JavaScript calls unregistered API routes: {missing}"

    capture_start = source.index("async function captureVideoFrame")
    capture_end = source.index("async function pollPosePreview", capture_start)
    capture_function = source[capture_start:capture_end]
    assert "context.drawImage(video" in capture_function
    assert "context.scale(" not in capture_function
    styles = (Path(__file__).parents[1] / "app" / "static" / "css" / "admin.css").read_text(
        encoding="utf-8"
    )
    assert "transform: scaleX(-1)" in styles
    assert "data-flip-axis=\"yaw\"" in source
    assert "data-flip-axis=\"pitch\"" in source
    assert "detectedDirection === targetDirection" in source
    assert "yaw_delta >=" not in source
    assert "pitch_delta <=" not in source


def test_pose_direction_logic_has_one_server_classifier():
    root = Path(__file__).parents[1] / "app"
    definitions = []
    for path in root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if "def classify_pose(" in source:
            definitions.append(path.name)
    assert definitions == ["pose_conventions.py"]


def test_viewer_can_read_lists_but_cannot_change_user_status(app, client, seeded_admin):
    with app.app_context():
        viewer = Admin(
            username="read-only",
            password_hash=hash_password("ViewerPass!123"),
            role="viewer",
            active=True,
        )
        db.session.add(viewer)
        db.session.add(User(name="Sana Noor", employee_id="EMP-100", active=True))
        db.session.commit()

    _login(client, "read-only", "ViewerPass!123")
    for path in (
        "/api/dashboard/today",
        "/api/attendance",
        "/api/users",
        "/api/audit",
        "/api/settings",
        "/api/kiosks",
        "/api/holidays",
        "/api/consent",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        if path != "/api/consent":
            _assert_no_biometric_fields(response)

    csrf_token = fetch_csrf_token(client)
    write_response = client.patch(
        "/api/users/1/status",
        json={"active": False},
        headers={"X-CSRFToken": csrf_token},
    )
    assert write_response.status_code == 403
    with app.app_context():
        assert User.query.filter_by(employee_id="EMP-100").one().active is True


def test_attendance_filters_pagination_and_safe_audit_details(app, client, seeded_admin):
    target_date = today_karachi()
    with app.app_context():
        users = [
            User(name=f"Person {index:02d}", employee_id=f"EMP-{index:03d}", active=True)
            for index in range(26)
        ]
        db.session.add_all(users)
        db.session.flush()
        records = []
        for index, user in enumerate(users):
            records.append(
                AttendanceRecord(
                    user_id=user.id,
                    date=target_date,
                    check_in=now_karachi(),
                    status="late" if index % 2 else "present",
                    source="manual" if index % 3 == 0 else "auto",
                    flagged=index % 3 == 0 or index == 1,
                    notes="approved correction" if index % 3 == 0 else None,
                )
            )
        db.session.add_all(records)
        db.session.flush()
        db.session.add(
            FaceEncoding(user_id=users[0].id, encrypted_blob=b"private test bytes")
        )
        db.session.add(
            Kiosk(
                name="Front desk",
                token_hash="hashed-token-for-test",
                token_prefix="prs_test",
                active=True,
                last_seen=now_karachi(),
            )
        )
        db.session.add(
            UnknownEvent(
                timestamp=now_karachi(),
                last_seen_at=now_karachi(),
                occurrence_count=3,
                best_score=0.99,
            )
        )
        manual_record = records[0]
        db.session.add(
            AuditLog(
                actor="admin:admin",
                action="attendance.manual_update",
                target=f"user:{manual_record.user_id}",
                details=json.dumps(
                    {
                        "reason": "corrected times",
                        "old": {
                            "id": manual_record.id,
                            "user_id": manual_record.user_id,
                            "date": target_date.isoformat(),
                            "status": "present",
                            "embedding": "must not escape",
                        },
                        "new": {
                            "id": manual_record.id,
                            "user_id": manual_record.user_id,
                            "date": target_date.isoformat(),
                            "status": "late",
                            "encrypted_blob": "must not escape",
                        },
                        "face_image": "must not escape",
                    }
                ),
                timestamp=now_karachi(),
            )
        )
        db.session.add(
            AuditLog(
                actor="admin:admin",
                action="registration.rejected",
                target="employee:EMP-999",
                details='{"embedding":"must not escape"}',
                timestamp=now_karachi(),
            )
        )
        db.session.commit()
        record_id = manual_record.id
        user_id = users[0].id

    _login(client, seeded_admin.username, seeded_admin.password)

    page_two = client.get("/api/attendance?page=2").get_json()
    assert page_two["pagination"] == {"page": 2, "per_page": 25, "total": 26, "pages": 2}
    assert len(page_two["items"]) == 1

    filtered = client.get(
        f"/api/attendance?from={target_date.isoformat()}&to={target_date.isoformat()}"
        "&status=late&source=auto&flagged=true&q=Person"
    )
    assert filtered.status_code == 200
    for row in filtered.get_json()["items"]:
        assert row["status"] == "late"
        assert row["source"] == "auto"
        assert row["flagged"] is True
    _assert_no_biometric_fields(filtered)

    people = client.get("/api/users?q=Person%2000").get_json()
    assert people["pagination"]["total"] == 1
    assert people["items"][0]["enrolled_poses"] == 1
    assert not any(key in people["items"][0] for key in ("embedding", "face_data", "image"))

    detail = client.get(f"/api/attendance/{record_id}")
    assert detail.status_code == 200
    detail_body = detail.get_json()
    assert detail_body["record"]["user_id"] == user_id
    assert detail_body["history"][0]["details"]["reason"] == "corrected times"
    assert "embedding" not in detail.get_data(as_text=True)
    assert "encrypted_blob" not in detail.get_data(as_text=True)
    assert "face_image" not in detail.get_data(as_text=True)

    audit = client.get("/api/audit").get_data(as_text=True)
    assert "corrected times" in audit
    assert "must not escape" not in audit

    dashboard = client.get("/api/dashboard/today")
    dashboard_body = dashboard.get_json()
    assert any(item["kind"] == "unknown" for item in dashboard_body["needs_attention"])
    assert "best_score" not in dashboard.get_data(as_text=True)
    assert dashboard_body["kiosks"][0]["status"] == "online"
    _assert_no_biometric_fields(dashboard)


def test_admin_can_change_user_status_with_csrf_and_audit(client, app, seeded_admin):
    with app.app_context():
        user = User(name="Amina Shah", employee_id="EMP-201", active=True)
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    _login(client, seeded_admin.username, seeded_admin.password)
    csrf_token = fetch_csrf_token(client)
    response = client.patch(
        f"/api/users/{user_id}/status",
        json={"active": False},
        headers={"X-CSRFToken": csrf_token},
    )
    assert response.status_code == 200
    assert response.get_json()["active"] is False
    with app.app_context():
        assert AuditLog.query.filter_by(
            action="user.deactivated", target=f"user:{user_id}"
        ).count() == 1

    bad_request = client.patch(
        f"/api/users/{user_id}/status",
        json={"active": "false"},
        headers={"X-CSRFToken": fetch_csrf_token(client)},
    )
    assert bad_request.status_code == 400
