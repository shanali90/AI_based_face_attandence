"""Phase 4 tests: kiosk summary endpoint, normalized bbox contract, and UI routes."""

from __future__ import annotations

from datetime import datetime

import cv2
import numpy as np

from app import create_app
from app.extensions import db
from app.models.attendance import AttendanceRecord
from app.models.face_encoding import FaceEncoding
from app.models.user import User
from app.services.encryption import encrypt_embedding
from app.services.gallery import invalidate_embedding_cache
from app.services.kiosk import create_kiosk
from app.services.recognizer import FaceDetection, MockRecognizer, l2_normalize
from app.services.seed import seed_first_admin
from app.timezone import KARACHI_TZ, now_karachi, today_karachi
from tests.conftest import HTTPSFlaskClient, fetch_csrf_token


def _basis(idx: int) -> np.ndarray:
    v = np.zeros(512, dtype=np.float32)
    v[idx] = 1.0
    return l2_normalize(v)


def _landmarks_for_yaw(score: float = 0.0) -> np.ndarray:
    return np.array(
        [
            [170.0, 100.0],
            [230.0, 100.0],
            [200.0 + score * 60.0, 135.0],
            [178.0, 160.0],
            [222.0, 160.0],
        ],
        dtype=np.float32,
    )


def _live_frame_bytes(seq: int, *, width: int = 400, height: int = 300) -> bytes:
    img = np.full((height, width, 3), 80, dtype=np.uint8)
    band = (seq * 25) % max(1, width - 40)
    img[:, band : band + 40] = 210
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def test_kiosk_summary_auth_and_aggregate_counts_only(app, client):
    with app.app_context():
        admin, _ = seed_first_admin("admin", "AdminPass!123", "superadmin")
        _, token = create_kiosk(name="Lobby-Summary", admin=admin)

        today = today_karachi()
        u_present = User(
            name="Ayesha Siddiqui",
            employee_id="EMP-01",
            consent_version="v1",
            consent_at=now_karachi(),
            active=True,
        )
        u_late = User(
            name="Bilal Ahmed",
            employee_id="EMP-02",
            consent_version="v1",
            consent_at=now_karachi(),
            active=True,
        )
        u_waiting = User(
            name="Hira Khan",
            employee_id="EMP-03",
            consent_version="v1",
            consent_at=now_karachi(),
            active=True,
        )
        u_inactive = User(
            name="Inactive Staff",
            employee_id="EMP-04",
            consent_version="v1",
            consent_at=now_karachi(),
            active=False,
        )
        db.session.add_all([u_present, u_late, u_waiting, u_inactive])
        db.session.flush()

        db.session.add_all(
            [
                AttendanceRecord(
                    user_id=u_present.id,
                    date=today,
                    check_in=datetime.combine(today, datetime.min.time(), tzinfo=KARACHI_TZ).replace(hour=8, minute=55),
                    status="present",
                    source="auto",
                    flagged=False,
                ),
                AttendanceRecord(
                    user_id=u_late.id,
                    date=today,
                    check_in=datetime.combine(today, datetime.min.time(), tzinfo=KARACHI_TZ).replace(hour=9, minute=25),
                    status="late",
                    source="auto",
                    flagged=False,
                ),
            ]
        )
        db.session.commit()

    # Missing or invalid kiosk token -> 401
    assert client.get("/api/kiosk/summary").status_code == 401
    assert client.get("/api/kiosk/summary", headers={"X-Kiosk-Token": "bad"}).status_code == 401

    resp = client.get("/api/kiosk/summary", headers={"X-Kiosk-Token": token})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data == {
        "date": today.isoformat(),
        "present": 1,
        "late": 1,
        "not_yet_in": 1,
        "total_active": 3,
    }
    raw_text = resp.get_data(as_text=True)
    for forbidden_name in ("Ayesha", "Bilal", "Hira", "Inactive", "EMP-"):
        assert forbidden_name not in raw_text


def test_recognize_returns_normalized_bbox_fractions(app, client):
    with app.app_context():
        admin, _ = seed_first_admin("admin", "AdminPass!123", "superadmin")
        _, token = create_kiosk(name="Lobby-BBox", admin=admin)

        emb = _basis(7)
        user = User(
            name="Sana Tariq",
            employee_id="EMP-77",
            consent_version="v1",
            consent_at=now_karachi(),
            active=True,
        )
        db.session.add(user)
        db.session.flush()
        db.session.add(FaceEncoding(user_id=user.id, encrypted_blob=encrypt_embedding(emb)))
        db.session.commit()
        invalidate_embedding_cache(app)

    csrf = fetch_csrf_token(client)
    app.config["LIVENESS_CHALLENGES"] = ("turn_left",)

    # Face bbox=(100, 60, 300, 240) on 400x300 frame -> x=0.25, y=0.20, w=0.50, h=0.60
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                bbox=(100, 60, 300, 240),
                det_score=0.99,
                embedding=emb,
                landmarks=_landmarks_for_yaw(),
                yaw=0.0,
            )
        ]
    )

    for seq in (1, 2):
        scan = client.post(
            "/api/recognize",
            data=_live_frame_bytes(seq, width=400, height=300),
            content_type="application/octet-stream",
            headers={"X-CSRFToken": csrf, "X-Kiosk-Token": token},
        ).get_json()
        assert scan["state"] == "scanning"
        assert scan["bbox"] == {"x": 0.25, "y": 0.2, "w": 0.5, "h": 0.6}

    chal = client.post(
        "/api/recognize",
        data=_live_frame_bytes(3, width=400, height=300),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf, "X-Kiosk-Token": token},
    ).get_json()
    assert chal["state"] == "challenge"
    assert chal["bbox"] == {"x": 0.25, "y": 0.2, "w": 0.5, "h": 0.6}

    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                bbox=(80, 60, 280, 240),
                det_score=0.99,
                embedding=emb,
                landmarks=_landmarks_for_yaw(0.3),
                yaw=-20.0,
            )
        ]
    )
    ver = client.post(
        "/api/recognize",
        data=_live_frame_bytes(4, width=400, height=300),
        content_type="application/octet-stream",
        headers={
            "X-CSRFToken": csrf,
            "X-Kiosk-Token": token,
            "X-Challenge-Nonce": chal["challenge"]["nonce"],
        },
    ).get_json()
    assert ver["state"] == "verified"
    assert ver["bbox"] == {"x": 0.2, "y": 0.2, "w": 0.5, "h": 0.6}

    # Unknown face also includes normalized bbox
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(bbox=(40, 30, 240, 210), det_score=0.99, embedding=_basis(8), yaw=0.0)
        ]
    )
    unk = client.post(
        "/api/recognize",
        data=_live_frame_bytes(5, width=400, height=300),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf, "X-Kiosk-Token": token},
    ).get_json()
    assert unk["state"] == "unknown"
    assert unk["bbox"] == {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.6}


def test_kiosk_and_design_system_routes_and_static_assets(app, client):
    # /kiosk renders HTML terminal with self-hosted assets
    kiosk_resp = client.get("/kiosk")
    assert kiosk_resp.status_code == 200
    html = kiosk_resp.get_data(as_text=True)
    assert "Connect this device" in html
    assert 'data-mock-mode="0"' in html
    assert "fraunces-latin.woff2" in html

    # Mock mode activates in testing/dev
    mock_resp = client.get("/kiosk?mock=1&state=challenge")
    assert mock_resp.status_code == 200
    mock_html = mock_resp.get_data(as_text=True)
    assert 'data-mock-mode="1"' in mock_html
    assert 'data-mock-state="challenge"' in mock_html

    # /_design serves in dev/testing
    ds_resp = client.get("/_design")
    assert ds_resp.status_code == 200
    assert "Editorial UI Foundations" in ds_resp.get_data(as_text=True)

    # Self-hosted font and CSS/JS files exist and return 200
    for asset_path in (
        "/static/css/tokens.css",
        "/static/css/base.css",
        "/static/css/components.css",
        "/static/css/kiosk.css",
        "/static/js/time_format.js",
        "/static/js/kiosk.js",
        "/static/js/design_system.js",
        "/static/fonts/fraunces-latin.woff2",
        "/static/fonts/inter-latin.woff2",
        "/static/fonts/jetbrains-mono-latin.woff2",
    ):
        r = client.get(asset_path)
        assert r.status_code == 200, f"Expected 200 for {asset_path}, got {r.status_code}"
        r.close()


def test_design_system_and_mock_mode_disabled_in_production(monkeypatch, fernet_key):
    monkeypatch.setenv("SECRET_KEY", "prod-test-secret-key-at-least-32-chars")
    monkeypatch.setenv("FERNET_KEY", fernet_key)
    prod_app = create_app(
        "production",
        config_overrides={"SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"},
    )
    prod_app.test_client_class = HTTPSFlaskClient
    prod_client = prod_app.test_client()

    assert prod_client.get("/_design").status_code == 404
    prod_kiosk = prod_client.get("/kiosk?mock=1")
    assert prod_kiosk.status_code == 200
    assert 'data-mock-mode="0"' in prod_kiosk.get_data(as_text=True)
