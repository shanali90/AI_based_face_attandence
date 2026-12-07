"""Tests for attendance duplicate prevention, unique constraint, and Asia/Karachi timezone."""

from __future__ import annotations

from datetime import UTC, date, datetime

import cv2
import numpy as np
import pytest
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.attendance import AttendanceRecord
from app.models.face_encoding import FaceEncoding
from app.models.user import User
from app.services.attendance import mark_auto_attendance, mark_manual_attendance
from app.services.encryption import encrypt_embedding
from app.services.gallery import invalidate_embedding_cache
from app.services.kiosk import create_kiosk
from app.services.recognizer import FaceDetection, MockRecognizer, l2_normalize
from app.services.seed import seed_first_admin
from app.timezone import KARACHI_TZ
from tests.conftest import fetch_csrf_token


def _make_user(
    employee_id: str = "EMP-001",
    name: str = "Ayesha Khan",
    *,
    consented: bool = True,
    active: bool = True,
) -> User:
    user = User(
        name=name,
        employee_id=employee_id,
        consent_version="v1" if consented else None,
        consent_at=datetime(2026, 12, 1, 9, 0, tzinfo=KARACHI_TZ) if consented else None,
        active=active,
    )
    db.session.add(user)
    db.session.commit()
    return user


def _make_png_bytes(seq: int = 0) -> bytes:
    image = np.full((120, 120, 3), 40, dtype=np.uint8)
    # Paint a full-height band shifted by seq so each live frame is genuinely distinct
    band_start = (seq * 13) % 100
    image[:, band_start : band_start + 20] = 220
    ok, buf = cv2.imencode(".png", image)
    assert ok
    return buf.tobytes()


def _landmarks_for_yaw(score: float = 0.0) -> np.ndarray:
    return np.array(
        [
            [90.0, 100.0],
            [150.0, 100.0],
            [120.0 + score * 60.0, 135.0],
            [98.0, 160.0],
            [142.0, 160.0],
        ],
        dtype=np.float32,
    )


def test_database_unique_constraint_prevents_duplicate_user_date(app):
    with app.app_context():
        user = _make_user("EMP-100", "Bilal Ahmed")
        target_date = date(2026, 12, 4)

        first = AttendanceRecord(
            user_id=user.id,
            date=target_date,
            check_in=datetime(2026, 12, 4, 8, 55, tzinfo=KARACHI_TZ),
            status="present",
            source="auto",
            flagged=False,
        )
        db.session.add(first)
        db.session.commit()

        duplicate = AttendanceRecord(
            user_id=user.id,
            date=target_date,
            check_in=datetime(2026, 12, 4, 9, 5, tzinfo=KARACHI_TZ),
            status="present",
            source="auto",
            flagged=False,
        )
        db.session.add(duplicate)
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()

        # Different date for same user is permitted
        next_day = AttendanceRecord(
            user_id=user.id,
            date=date(2026, 12, 5),
            check_in=datetime(2026, 12, 5, 8, 50, tzinfo=KARACHI_TZ),
            status="present",
            source="auto",
            flagged=False,
        )
        db.session.add(next_day)
        db.session.commit()
        assert AttendanceRecord.query.filter_by(user_id=user.id).count() == 2


def test_mark_auto_attendance_prevents_duplicates_and_enforces_karachi_tz(app):
    with app.app_context():
        user = _make_user("EMP-101", "Zara Tariq")

        # 08:55 PKT -> present
        t1 = datetime(2026, 12, 4, 8, 55, tzinfo=KARACHI_TZ)
        rec_1, created_1 = mark_auto_attendance(user.id, timestamp=t1)
        # Second detection 200ms later (5 fps) -> duplicate prevented
        t2 = datetime(2026, 12, 4, 8, 55, 1, tzinfo=KARACHI_TZ)
        rec_2, created_2 = mark_auto_attendance(user.id, timestamp=t2)

        assert created_1 is True
        assert created_2 is False
        assert rec_1.id == rec_2.id
        assert rec_1.status == "present"
        assert rec_1.source == "auto"
        assert rec_1.flagged is False
        assert AttendanceRecord.query.filter_by(user_id=user.id).count() == 1

        # Verify SQLite roundtrip returns Asia/Karachi timezone-aware datetime
        fetched = db.session.get(AttendanceRecord, rec_1.id)
        assert fetched is not None
        assert fetched.check_in is not None
        assert fetched.check_in.tzinfo == KARACHI_TZ
        assert fetched.check_in.hour == 8
        assert fetched.check_in.minute == 55


def test_utc_inputs_roll_over_on_asia_karachi_date_boundary(app):
    with app.app_context():
        user = _make_user("EMP-102", "Hamza Raza")

        # 2026-12-04 18:30 UTC == 2026-12-04 23:30 Asia/Karachi
        utc_before_pkt_midnight = datetime(2026, 12, 4, 18, 30, tzinfo=UTC)
        rec_dec4, created_dec4 = mark_auto_attendance(user.id, timestamp=utc_before_pkt_midnight)
        assert created_dec4 is True
        assert rec_dec4.date == date(2026, 12, 4)

        # 2026-12-04 19:30 UTC == 2026-12-05 00:30 Asia/Karachi (next PKT day!)
        utc_after_pkt_midnight = datetime(2026, 12, 4, 19, 30, tzinfo=UTC)
        rec_dec5, created_dec5 = mark_auto_attendance(user.id, timestamp=utc_after_pkt_midnight)
        assert created_dec5 is True
        assert rec_dec5.date == date(2026, 12, 5)
        assert rec_dec5.check_in.tzinfo == KARACHI_TZ
        assert rec_dec5.check_in.hour == 0
        assert rec_dec5.check_in.minute == 30

        # Another check-in on PKT Dec 5 morning is deduplicated against rec_dec5
        pkt_morning_dec5 = datetime(2026, 12, 5, 9, 20, tzinfo=KARACHI_TZ)
        rec_dup, created_dup = mark_auto_attendance(user.id, timestamp=pkt_morning_dec5)
        assert created_dup is False
        assert rec_dup.id == rec_dec5.id


def test_api_recognize_deduplicates_frames_and_respects_consent(app, client):
    with app.app_context():
        admin, _ = seed_first_admin("kioskadmin", "KioskAdmin!123", "superadmin")
        _, kiosk_token = create_kiosk(name="Main Gate", admin=admin)

        consenting_user = _make_user("EMP-201", "Sana Malik", consented=True, active=True)
        non_consenting_user = _make_user("EMP-202", "Omar Farooq", consented=False, active=True)
        consenting_user_id = consenting_user.id
        non_consenting_user_id = non_consenting_user.id

        # Orthogonal unit embeddings so vec_b does not match vec_a
        raw_a = np.zeros(512, dtype=np.float32)
        raw_a[0] = 1.0
        raw_b = np.zeros(512, dtype=np.float32)
        raw_b[1] = 1.0
        vec_a = l2_normalize(raw_a)
        vec_b = l2_normalize(raw_b)

        db.session.add(
            FaceEncoding(user_id=consenting_user_id, encrypted_blob=encrypt_embedding(vec_a))
        )
        db.session.add(
            FaceEncoding(user_id=non_consenting_user_id, encrypted_blob=encrypt_embedding(vec_b))
        )
        db.session.commit()
        invalidate_embedding_cache(app)

    csrf_token = fetch_csrf_token(client)
    app.config["LIVENESS_CHALLENGES"] = ("turn_left",)

    # 1. Non-consenting user alone must be treated as unknown (never matched)
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                bbox=(10, 10, 100, 100),
                det_score=0.99,
                embedding=vec_b,
                landmarks=_landmarks_for_yaw(),
                yaw=0.0,
                pitch=0.0,
            )
        ]
    )
    resp_unconsented = client.post(
        "/api/recognize",
        data=_make_png_bytes(1),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf_token, "X-Kiosk-Token": kiosk_token},
    )
    assert resp_unconsented.status_code == 200
    assert resp_unconsented.get_json()["state"] == "unknown"

    # 2. Consenting user: 3-frame streak + liveness pass marks attendance once; repeat returns already_marked
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                bbox=(10, 10, 100, 100),
                det_score=0.99,
                embedding=vec_a,
                landmarks=_landmarks_for_yaw(),
                yaw=0.0,
                pitch=0.0,
            )
        ]
    )
    for seq in (2, 3):
        scan_resp = client.post(
            "/api/recognize",
            data=_make_png_bytes(seq),
            content_type="application/octet-stream",
            headers={"X-CSRFToken": csrf_token, "X-Kiosk-Token": kiosk_token},
        )
        assert scan_resp.get_json()["state"] == "scanning"

    chal_resp = client.post(
        "/api/recognize",
        data=_make_png_bytes(4),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf_token, "X-Kiosk-Token": kiosk_token},
    )
    chal_data = chal_resp.get_json()
    assert chal_data["state"] == "challenge"
    nonce = chal_data["challenge"]["nonce"]

    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                bbox=(10, 10, 100, 100),
                det_score=0.99,
                embedding=vec_a,
                landmarks=_landmarks_for_yaw(0.3),
                yaw=-20.0,
                pitch=0.0,
            )
        ]
    )
    verify_resp = client.post(
        "/api/recognize",
        data=_make_png_bytes(5),
        content_type="application/octet-stream",
        headers={
            "X-CSRFToken": csrf_token,
            "X-Kiosk-Token": kiosk_token,
            "X-Challenge-Nonce": nonce,
        },
    )
    assert verify_resp.status_code == 200
    assert verify_resp.get_json()["state"] == "verified"

    # Subsequent verified recognition within min checkout gap -> already_marked (no duplicate row)
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                bbox=(10, 10, 100, 100),
                det_score=0.99,
                embedding=vec_a,
                landmarks=_landmarks_for_yaw(),
                yaw=0.0,
                pitch=0.0,
            )
        ]
    )
    for seq in (6, 7):
        client.post(
            "/api/recognize",
            data=_make_png_bytes(seq),
            content_type="application/octet-stream",
            headers={"X-CSRFToken": csrf_token, "X-Kiosk-Token": kiosk_token},
        )
    chal2 = client.post(
        "/api/recognize",
        data=_make_png_bytes(8),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf_token, "X-Kiosk-Token": kiosk_token},
    ).get_json()
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                bbox=(10, 10, 100, 100),
                det_score=0.99,
                embedding=vec_a,
                landmarks=_landmarks_for_yaw(0.3),
                yaw=-20.0,
                pitch=0.0,
            )
        ]
    )
    dup_resp = client.post(
        "/api/recognize",
        data=_make_png_bytes(9),
        content_type="application/octet-stream",
        headers={
            "X-CSRFToken": csrf_token,
            "X-Kiosk-Token": kiosk_token,
            "X-Challenge-Nonce": chal2["challenge"]["nonce"],
        },
    )
    assert dup_resp.status_code == 200
    assert dup_resp.get_json()["state"] == "already_marked"

    with app.app_context():
        assert AttendanceRecord.query.filter_by(user_id=consenting_user_id).count() == 1
        assert AttendanceRecord.query.filter_by(user_id=non_consenting_user_id).count() == 0


def test_manual_attendance_and_status_validation(app):
    with app.app_context():
        user = _make_user("EMP-301", "Nadia Ali", consented=False)

        rec, created = mark_manual_attendance(
            user_id=user.id,
            actor="admin:admin",
            target_date=date(2026, 12, 4),
            status="manual",
            flagged=True,
            notes="No biometric consent; marked manually.",
        )
        assert created is True
        assert rec.source == "manual"
        assert rec.flagged is True

        with pytest.raises(ValueError):
            AttendanceRecord(user_id=user.id, date=date(2026, 12, 5), status="invalid_status")

        with pytest.raises(ValueError):
            AttendanceRecord(user_id=user.id, date=date(2026, 12, 5), source="invalid_source")
