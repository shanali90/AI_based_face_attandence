"""Tests for Phase 2 registration flow, consent, quality checks, duplicate protection, and data deletion."""

from __future__ import annotations

import io
import json
from datetime import timedelta
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app.consent import CONSENT_VERSION
from app.extensions import db
from app.models.admin import Admin
from app.models.attendance import AttendanceRecord
from app.models.audit_log import AuditLog
from app.models.face_encoding import FaceEncoding
from app.models.user import User
from app.services.attendance import mark_auto_attendance
from app.services.encryption import decrypt_embedding, encrypt_embedding
from app.services.enrollment_integrity import get_enrollment_integrity_cache
from app.services.gallery import get_embedding_cache, invalidate_embedding_cache
from app.services.kiosk import create_kiosk
from app.services.pose_conventions import PoseScores, classify_pose
from app.services.quality import evaluate_registration_frame, measure_pose
from app.services.recognizer import (
    FaceDetection,
    InsightFaceRecognizer,
    MockRecognizer,
    PoseDetection,
    decode_image_bytes,
    l2_normalize,
)
from app.services.registration import AcceptedPose, get_registration_store
from app.services.security import hash_password
from app.timezone import KARACHI_TZ, now_karachi
from tests.conftest import fetch_csrf_token


def _login_admin(client, username: str, password: str) -> str:
    """Log in an admin and return a fresh session-bound CSRF token."""
    csrf_token = fetch_csrf_token(client)
    resp = client.post(
        "/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert resp.status_code == 200
    return fetch_csrf_token(client)


def _make_sharp_frame_bytes(brightness: int = 128, width: int = 240, height: int = 240) -> bytes:
    """Create a well-lit high-contrast checkerboard frame so blur & brightness checks pass."""
    image = np.full((height, width, 3), max(0, brightness - 30), dtype=np.uint8)
    block = 8
    for y in range(0, height, block):
        for x in range(0, width, block):
            if ((x // block) + (y // block)) % 2 == 0:
                image[y : y + block, x : x + block] = min(255, brightness + 30)
    ok, buf = cv2.imencode(".png", image)
    assert ok
    return buf.tobytes()


def _make_uniform_frame_bytes(value: int, width: int = 240, height: int = 240) -> bytes:
    """Create a flat (zero Laplacian variance) frame at the given grayscale intensity."""
    image = np.full((height, width, 3), value, dtype=np.uint8)
    ok, buf = cv2.imencode(".png", image)
    assert ok
    return buf.tobytes()


def _landmarks_for_pose(pose: str) -> np.ndarray:
    """Return 5-point facial landmarks (left_eye, right_eye, nose, mouth_l, mouth_r) in 240x240."""
    # Eye span = 60px (x=90..150, eye_mid=(120, 100)); mouth_mid_y = 160 (v_span = 60, neutral nose_y = 135)
    left_eye = [90.0, 100.0]
    right_eye = [150.0, 100.0]
    mouth_left = [98.0, 160.0]
    mouth_right = [142.0, 160.0]
    nose_map = {
        "front": [120.0, 135.0],
        "left": [138.0, 135.0],
        "right": [102.0, 135.0],
        "up": [120.0, 118.0],
        "down": [120.0, 150.0],
    }
    return np.array(
        [left_eye, right_eye, nose_map[pose], mouth_left, mouth_right],
        dtype=np.float32,
    )


def test_classify_pose_uses_raw_landmark_geometry_and_front_baseline(app):
    baseline = PoseScores(yaw_score=0.0, pitch_score=35.0 / 60.0)
    expected = {
        "left": [138.0, 135.0],
        "right": [102.0, 135.0],
        "up": [120.0, 118.0],
        "down": [120.0, 150.0],
    }
    with app.app_context():
        app.config["YAW_SIGN"] = 1
        app.config["PITCH_SIGN"] = 1
        for direction, nose in expected.items():
            points = _landmarks_for_pose("front")
            points[2] = nose
            result = classify_pose(points, baseline)
            assert result.direction_detected == direction

        assert classify_pose(_landmarks_for_pose("front"), baseline).direction_detected == "front"
        assert classify_pose(_landmarks_for_pose("front"), None).direction_detected == "front"
        tiny_move = _landmarks_for_pose("front")
        tiny_move[2][0] += 2
        assert classify_pose(tiny_move, baseline).direction_detected == "none"
        drift = _landmarks_for_pose("front")
        drift[2] = [150.0, 118.0]
        assert classify_pose(drift, baseline).direction_detected == "none"
        assert classify_pose(np.zeros((5, 2), dtype=np.float32), baseline).direction_detected == "none"


@pytest.mark.parametrize(
    ("requested", "actual"),
    [("left", "right"), ("right", "left"), ("up", "down"), ("down", "up")],
)
def test_frame_endpoint_rejects_opposite_direction(app, client, seeded_admin, requested, actual):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    start_resp = client.post(
        "/api/register/start",
        json={
            "name": f"Wrong {requested}",
            "employee_id": f"EMP-WRONG-{requested}",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    )
    session_id = start_resp.get_json()["session_id"]
    front = _make_sharp_frame_bytes()
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                (40, 40, 200, 200), 0.95, _basis_embedding(70),
                landmarks=_landmarks_for_pose("front")
            )
        ]
    )
    assert _submit_pose_frame(client, csrf_token, session_id, "front", front).get_json()["accepted"]
    required_order = ("front", "left", "right", "up", "down")
    target_index = required_order.index(requested)
    for index, preceding_pose in enumerate(required_order[1:target_index], start=1):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[
                FaceDetection(
                    (40, 40, 200, 200),
                    0.95,
                    _basis_embedding(70, perturbation=0.05 * index),
                    landmarks=_landmarks_for_pose(preceding_pose),
                )
            ]
        )
        preceding = _submit_pose_frame(
            client, csrf_token, session_id, preceding_pose, _make_sharp_frame_bytes()
        )
        assert preceding.status_code == 200
        assert preceding.get_json()["accepted"] is True
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                (40, 40, 200, 200),
                0.95,
                _basis_embedding(70, perturbation=0.25),
                landmarks=_landmarks_for_pose(actual),
            )
        ]
    )
    response = _submit_pose_frame(
        client, csrf_token, session_id, requested, _make_sharp_frame_bytes()
    )
    assert response.status_code == 200
    result = response.get_json()
    assert result["accepted"] is False
    assert result["direction_detected"] == actual


def _basis_embedding(index: int, perturbation: float = 0.0) -> np.ndarray:
    vec = np.zeros(512, dtype=np.float32)
    vec[index] = 1.0
    if perturbation:
        vec[index + 10] = perturbation
    return l2_normalize(vec)


def _submit_pose_frame(client, csrf_token: str, session_id: str, pose: str, frame_bytes: bytes):
    return client.post(
        f"/api/register/frame?session_id={session_id}&pose={pose}",
        data=frame_bytes,
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf_token},
    )


def _submit_pose_multipart(client, csrf_token: str, session_id: str, pose: str, frame_bytes: bytes):
    return client.post(
        "/api/register/frame",
        data={
            "session_id": session_id,
            "pose": pose,
            "frame": (io.BytesIO(frame_bytes), "frame.png"),
        },
        content_type="multipart/form-data",
        headers={"X-CSRFToken": csrf_token},
    )


def test_unauthenticated_registration_and_deletion_return_401(app, client):
    csrf_token = fetch_csrf_token(client)

    assert (
        client.post(
            "/api/register/start",
            json={
                "name": "Test User",
                "employee_id": "EMP-900",
                "consent": True,
                "consent_version": CONSENT_VERSION,
            },
            headers={"X-CSRFToken": csrf_token},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/register/frame?session_id=abc&pose=front",
            data=_make_sharp_frame_bytes(),
            content_type="application/octet-stream",
            headers={"X-CSRFToken": csrf_token},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/register/pose-preview",
            data={"session_id": "abc", "pose": "front"},
            headers={"X-CSRFToken": csrf_token},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/register/finish",
            json={"session_id": "abc"},
            headers={"X-CSRFToken": csrf_token},
        ).status_code
        == 401
    )
    assert (
        client.delete(
            "/api/users/1/data",
            json={"password": "any"},
            headers={"X-CSRFToken": csrf_token},
        ).status_code
        == 401
    )

    # Viewer role is forbidden (403)
    with app.app_context():
        viewer = Admin(
            username="viewer1",
            password_hash=hash_password("ViewerPass!123"),
            role="viewer",
            active=True,
        )
        db.session.add(viewer)
        db.session.commit()

    viewer_csrf = _login_admin(client, "viewer1", "ViewerPass!123")
    resp = client.post(
        "/api/register/start",
        json={
            "name": "Test User",
            "employee_id": "EMP-901",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": viewer_csrf},
    )
    assert resp.status_code == 403
    assert (
        client.post(
            "/api/register/pose-preview",
            data={"session_id": "abc", "pose": "front"},
            headers={"X-CSRFToken": viewer_csrf},
        ).status_code
        == 403
    )

    # Logged-in admin without CSRF token is rejected with 400
    _login_admin(client, "viewer1", "ViewerPass!123")
    assert client.post("/api/register/start", json={}).status_code == 400
    assert client.post("/api/register/pose-preview", data={}).status_code == 400
    assert client.delete("/api/users/1/data", json={"password": "x"}).status_code == 400


def test_consent_endpoint_and_missing_or_wrong_version_rejected(app, client, seeded_admin):
    consent_resp = client.get("/api/consent")
    assert consent_resp.status_code == 200
    consent_data = consent_resp.get_json()
    assert consent_data["version"] == CONSENT_VERSION == "v2"
    assert len(consent_data["sections"]) == 4
    assert [section["title"] for section in consent_data["sections"]] == [
        "What we capture",
        "How it's stored",
        "Who can see it",
        "Your control",
    ]
    assert "manual" in consent_data["text"].lower()
    assert "encrypted" in consent_data["text"].lower()
    assert "deletion" in consent_data["text"].lower()

    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)

    bad_payloads = [
        {"name": "Ali", "employee_id": "EMP-1", "consent": False, "consent_version": CONSENT_VERSION},
        {"name": "Ali", "employee_id": "EMP-2", "consent_version": CONSENT_VERSION},
        {"name": "Ali", "employee_id": "EMP-3", "consent": "true", "consent_version": CONSENT_VERSION},
        {"name": "Ali", "employee_id": "EMP-4", "consent": True, "consent_version": "v0"},
        {"name": "Ali", "employee_id": "EMP-5", "consent": True},
        {"name": "Ali", "employee_id": "EMP-6", "consent": True, "consent_version": "v1"},
    ]

    for payload in bad_payloads:
        resp = client.post(
            "/api/register/start",
            json=payload,
            headers={"X-CSRFToken": csrf_token},
        )
        assert resp.status_code == 400

    with app.app_context():
        assert User.query.count() == 0
        rejections = AuditLog.query.filter_by(action="registration.rejected").all()
        assert len(rejections) == len(bad_payloads)


def test_v2_consent_notice_does_not_rewrite_existing_v1_records(app, client):
    with app.app_context():
        existing = User(
            name="Legacy Consent User",
            employee_id="EMP-V1-RETAINED",
            consent_version="v1",
            consent_at=now_karachi(),
            active=True,
        )
        db.session.add(existing)
        db.session.commit()
        existing_id = existing.id

    assert client.get("/api/consent").get_json()["version"] == "v2"
    with app.app_context():
        untouched = db.session.get(User, existing_id)
        assert untouched is not None
        assert untouched.consent_version == "v1"


def test_v2_registration_encrypts_and_persists_five_pose_encodings(app, client, seeded_admin):
    from app.services.encryption import resolve_fernet_key

    assert CONSENT_VERSION == "v2"
    assert resolve_fernet_key(app.config["FERNET_KEY"])
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)

    start_resp = client.post(
        "/api/register/start",
        json={
            "name": "Hina Raza",
            "employee_id": "EMP-501",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    )
    assert start_resp.status_code == 201
    session_id = start_resp.get_json()["session_id"]

    poses = ("front", "left", "right", "up", "down")
    pose_embeddings = [_basis_embedding(0, perturbation=0.05 * idx) for idx in range(len(poses))]
    frame_bytes = _make_sharp_frame_bytes()

    for idx, (pose, emb) in enumerate(zip(poses, pose_embeddings, strict=True)):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[
                FaceDetection(
                    bbox=(40, 40, 200, 200),
                    det_score=0.95,
                    embedding=emb,
                    landmarks=_landmarks_for_pose(pose),
                )
            ]
        )
        # Exercise both multipart FormData and raw octet-stream upload paths
        if idx == 0:
            frame_resp = _submit_pose_multipart(client, csrf_token, session_id, pose, frame_bytes)
        else:
            frame_resp = _submit_pose_frame(client, csrf_token, session_id, pose, frame_bytes)
        assert frame_resp.status_code == 200
        frame_data = frame_resp.get_json()
        assert frame_data["accepted"] is True
        assert frame_data["status"] == "accepted"

    # Nothing persisted before /finish
    with app.app_context():
        assert User.query.count() == 0
        assert FaceEncoding.query.count() == 0

    late_frame = _submit_pose_frame(
        client,
        csrf_token,
        session_id,
        "front",
        frame_bytes,
    )
    assert late_frame.status_code == 409
    assert late_frame.get_json()["code"] == "already_complete"

    finish_resp = client.post(
        "/api/register/finish",
        json={"session_id": session_id},
        headers={"X-CSRFToken": csrf_token},
    )
    assert finish_resp.status_code == 201
    finish_data = finish_resp.get_json()
    assert finish_data["encodings_count"] == 5
    user_id = finish_data["user"]["id"]

    with app.app_context():
        user = db.session.get(User, user_id)
        assert user is not None
        assert user.consent_version == CONSENT_VERSION
        assert user.consent_at is not None
        assert user.consent_at.tzinfo == KARACHI_TZ

        encodings = FaceEncoding.query.filter_by(user_id=user.id).order_by(FaceEncoding.id.asc()).all()
        assert len(encodings) == 5
        # Verify each individual pose embedding was preserved without averaging
        for stored_enc, expected_emb in zip(encodings, pose_embeddings, strict=True):
            assert np.allclose(decrypt_embedding(stored_enc.encrypted_blob), expected_emb, atol=1e-6)

    with app.app_context():
        assert AuditLog.query.filter_by(action="registration.start").count() == 1
        assert AuditLog.query.filter_by(action="registration.finish").count() == 1
        for log in AuditLog.query.all():
            assert "PNG" not in (log.details or "")
            assert "image" not in (log.details or "").lower() or "image_bytes" not in (log.details or "")


def test_finish_logs_fernet_failure_for_valid_five_pose_session(
    app, client, seeded_admin, monkeypatch, caplog
):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    start_resp = client.post(
        "/api/register/start",
        json={
            "name": "Encryption Failure User",
            "employee_id": "EMP-502",
            "consent": True,
            "consent_version": "v2",
        },
        headers={"X-CSRFToken": csrf_token},
    )
    session_id = start_resp.get_json()["session_id"]
    frame_bytes = _make_sharp_frame_bytes()

    for idx, pose in enumerate(("front", "left", "right", "up", "down")):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[
                FaceDetection(
                    (40, 40, 200, 200),
                    0.95,
                    _basis_embedding(0, perturbation=0.05 * idx),
                    landmarks=_landmarks_for_pose(pose),
                )
            ]
        )
        response = _submit_pose_frame(client, csrf_token, session_id, pose, frame_bytes)
        assert response.status_code == 200
        assert response.get_json()["accepted"] is True

    monkeypatch.delenv("FERNET_KEY", raising=False)
    app.config["FERNET_KEY"] = ""
    response = client.post(
        "/api/register/finish",
        json={"session_id": session_id},
        headers={"X-CSRFToken": csrf_token},
    )

    assert response.status_code == 500
    assert response.get_json()["error"] == "Server error, check the terminal."
    assert "Traceback" in caplog.text
    assert "FERNET_KEY is not configured" in caplog.text
    with app.app_context():
        assert User.query.filter_by(employee_id="EMP-502").first() is None
        assert FaceEncoding.query.count() == 0


def test_finish_rejects_registration_started_with_obsolete_consent_version(
    app, client, seeded_admin
):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    start_resp = client.post(
        "/api/register/start",
        json={
            "name": "Old Consent Session",
            "employee_id": "EMP-503",
            "consent": True,
            "consent_version": "v2",
        },
        headers={"X-CSRFToken": csrf_token},
    )
    assert start_resp.status_code == 201
    session_id = start_resp.get_json()["session_id"]

    with app.app_context():
        status, pending = get_registration_store(app).get(session_id)
        assert status == "ok" and pending is not None
        pending.consent_version = "v1"

    response = client.post(
        "/api/register/finish",
        json={"session_id": session_id},
        headers={"X-CSRFToken": csrf_token},
    )
    assert response.status_code == 400
    assert "current version (v2)" in response.get_json()["error"]
    with app.app_context():
        assert User.query.filter_by(employee_id="EMP-503").first() is None


def test_quality_checks_reject_with_clear_reasons(app, client, seeded_admin):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    start_resp = client.post(
        "/api/register/start",
        json={
            "name": "Quality User",
            "employee_id": "EMP-502",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    )
    session_id = start_resp.get_json()["session_id"]
    sharp_bytes = _make_sharp_frame_bytes()
    emb = _basis_embedding(1)

    # 1. No face
    app.extensions["recognizer"] = MockRecognizer(scripted_detections=[])
    r = _submit_pose_frame(client, csrf_token, session_id, "front", sharp_bytes).get_json()
    assert r["accepted"] is False and "no face" in r["reason"].lower()

    # 2. Multiple faces
    det_front = FaceDetection((40, 40, 200, 200), 0.95, emb, landmarks=_landmarks_for_pose("front"))
    app.extensions["recognizer"] = MockRecognizer(scripted_detections=[det_front, det_front])
    r = _submit_pose_frame(client, csrf_token, session_id, "front", sharp_bytes).get_json()
    assert r["accepted"] is False and "multiple faces" in r["reason"].lower()

    # 3. Low detection score
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((40, 40, 200, 200), 0.2, emb, landmarks=_landmarks_for_pose("front"))]
    )
    r = _submit_pose_frame(client, csrf_token, session_id, "front", sharp_bytes).get_json()
    assert r["accepted"] is False and "confidence" in r["reason"].lower()

    # 4. Too small face bbox
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((10, 10, 25, 25), 0.95, emb, landmarks=_landmarks_for_pose("front"))]
    )
    r = _submit_pose_frame(client, csrf_token, session_id, "front", sharp_bytes).get_json()
    assert r["accepted"] is False and "small" in r["reason"].lower()

    # 5. Too dark
    app.extensions["recognizer"] = MockRecognizer(scripted_detections=[det_front])
    r = _submit_pose_frame(client, csrf_token, session_id, "front", _make_uniform_frame_bytes(10)).get_json()
    assert r["accepted"] is False and "too dark" in r["reason"].lower()

    # 6. Too bright
    r = _submit_pose_frame(client, csrf_token, session_id, "front", _make_uniform_frame_bytes(250)).get_json()
    assert r["accepted"] is False and "too bright" in r["reason"].lower()

    # 7. Blurry (uniform mid-gray -> Laplacian variance 0)
    r = _submit_pose_frame(client, csrf_token, session_id, "front", _make_uniform_frame_bytes(128)).get_json()
    assert r["accepted"] is False and "blurry" in r["reason"].lower()

    # Establish the required front baseline before testing a wrong pose.
    app.extensions["recognizer"] = MockRecognizer(scripted_detections=[det_front])
    assert _submit_pose_frame(client, csrf_token, session_id, "front", sharp_bytes).get_json()["accepted"] is True

    # 8. Wrong pose (front landmarks supplied while asking for 'left')
    r = _submit_pose_frame(client, csrf_token, session_id, "left", sharp_bytes).get_json()
    assert r["accepted"] is False and "turn your head to your left" in r["reason"].lower()

    # 9. Landmark direction wins even when model angles disagree.
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                (40, 40, 200, 200),
                0.95,
                emb,
                landmarks=_landmarks_for_pose("left"),
                yaw=-22.0,
                pitch=90.0,
            )
        ]
    )
    r = _submit_pose_frame(client, csrf_token, session_id, "left", sharp_bytes).get_json()
    assert r["accepted"] is True

    with app.app_context():
        assert AuditLog.query.filter_by(action="registration.rejected").count() == 8


def test_pose_evaluation_uses_front_baseline_and_user_left_right_sign(app):
    frame = decode_image_bytes(_make_sharp_frame_bytes())
    dark_frame = decode_image_bytes(_make_uniform_frame_bytes(10))
    base_detection = FaceDetection(
        (40, 40, 200, 200),
        0.95,
        _basis_embedding(8),
        landmarks=np.array(
            [
                [90.0, 100.0],
                [150.0, 100.0],
                [126.0, 141.0],
                [98.0, 160.0],
                [142.0, 160.0],
            ],
            dtype=np.float32,
        ),
        yaw=0.0,
        pitch=0.0,
        roll=0.0,
    )
    with app.app_context():
        dark_result = evaluate_registration_frame(dark_frame, [], "front")
        assert "too dark" in dark_result.reason.lower()

        baseline = measure_pose(base_detection)

        up_detection = FaceDetection(
            (40, 40, 200, 200),
            0.95,
            _basis_embedding(9),
            landmarks=_landmarks_for_pose("up"),
            yaw=0.0,
            pitch=-10.0,
            roll=0.0,
        )
        up_result = evaluate_registration_frame(frame, [up_detection], "up", baseline)
        assert up_result.accepted is True
        assert up_result.metrics["pitch_delta"] <= -0.12
        assert up_result.direction_detected == "up"

        too_far_landmarks = _landmarks_for_pose("up")
        too_far_landmarks[2][1] = 90.0
        too_far_detection = FaceDetection(
            (40, 40, 200, 200),
            0.95,
            _basis_embedding(14),
            landmarks=too_far_landmarks,
            yaw=0.0,
            pitch=35.0,
            roll=0.0,
        )
        too_far_result = evaluate_registration_frame(
            frame,
            [too_far_detection],
            "up",
            baseline,
        )
        assert too_far_result.accepted is False
        assert "too far" in too_far_result.reason.lower()

        drifting_landmarks = _landmarks_for_pose("up")
        drifting_landmarks[2][0] = 150.0
        drifting_up = FaceDetection(
            (40, 40, 200, 200),
            0.95,
            _basis_embedding(10),
            landmarks=drifting_landmarks,
            yaw=20.0,
            pitch=-10.0,
            roll=0.0,
        )
        drift_result = evaluate_registration_frame(frame, [drifting_up], "up", baseline)
        assert drift_result.accepted is False
        assert "too far" in drift_result.reason.lower()
        assert drift_result.metrics["yaw_delta"] >= 0.12

        left_landmarks = _landmarks_for_pose("left")
        left_landmarks[2][1] = 141.0
        right_landmarks = _landmarks_for_pose("right")
        right_landmarks[2][1] = 141.0
        left_detection = FaceDetection(
            (40, 40, 200, 200),
            0.95,
            _basis_embedding(11),
            landmarks=left_landmarks,
            yaw=-22.0,
            pitch=90.0,
            roll=0.0,
        )
        right_detection = FaceDetection(
            (40, 40, 200, 200),
            0.95,
            _basis_embedding(12),
            landmarks=right_landmarks,
            yaw=22.0,
            pitch=-90.0,
            roll=0.0,
        )
        left_result = evaluate_registration_frame(frame, [left_detection], "left", baseline)
        right_result = evaluate_registration_frame(frame, [right_detection], "right", baseline)
        assert left_result.accepted is True
        assert left_result.direction_detected == "left"
        assert right_result.accepted is True
        assert right_result.direction_detected == "right"

        down_detection = FaceDetection(
            (40, 40, 200, 200),
            0.95,
            _basis_embedding(15),
            landmarks=_landmarks_for_pose("down"),
            yaw=0.0,
            pitch=-90.0,
        )
        down_result = evaluate_registration_frame(frame, [down_detection], "down", baseline)
        assert down_result.accepted is True
        assert down_result.direction_detected == "down"

        missing_baseline = evaluate_registration_frame(frame, [up_detection], "up")
        assert missing_baseline.accepted is False
        assert "front pose first" in missing_baseline.reason.lower()


def test_pose_sign_overrides_apply_to_registration_directions(app):
    frame = decode_image_bytes(_make_sharp_frame_bytes())
    front = FaceDetection(
        (40, 40, 200, 200),
        0.95,
        _basis_embedding(16),
        landmarks=_landmarks_for_pose("front"),
    )
    left = FaceDetection(
        (40, 40, 200, 200),
        0.95,
        _basis_embedding(17),
        landmarks=_landmarks_for_pose("left"),
    )
    up = FaceDetection(
        (40, 40, 200, 200),
        0.95,
        _basis_embedding(18),
        landmarks=_landmarks_for_pose("up"),
    )
    with app.app_context():
        baseline = measure_pose(front)
        app.config["YAW_SIGN"] = -1
        yaw_result = evaluate_registration_frame(frame, [left], "left", baseline)
        assert yaw_result.direction_detected == "right"
        assert yaw_result.accepted is False

        app.config["YAW_SIGN"] = 1
        app.config["PITCH_SIGN"] = -1
        signed_baseline = measure_pose(front)
        pitch_result = evaluate_registration_frame(frame, [up], "up", signed_baseline)
        assert pitch_result.direction_detected == "down"
        assert pitch_result.accepted is False


def test_pose_preview_is_admin_csrf_bound_session_only_and_ephemeral(app, client, seeded_admin):
    unauthenticated_csrf = fetch_csrf_token(client)
    unauthenticated = client.post(
        "/api/register/pose-preview",
        data=_make_sharp_frame_bytes(),
        content_type="application/octet-stream",
        headers={
            "X-CSRFToken": unauthenticated_csrf,
            "X-Registration-Session": "missing",
            "X-Pose": "front",
        },
    )
    assert unauthenticated.status_code == 401

    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    start = client.post(
        "/api/register/start",
        json={
            "name": "Preview User",
            "employee_id": "EMP-PREVIEW",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    ).get_json()
    session_id = start["session_id"]
    frame_bytes = _make_sharp_frame_bytes()
    app.config["POSE_PREVIEW_MAX_REQUESTS"] = 3
    app.extensions["recognizer"] = MockRecognizer(
        pose_detector_fn=lambda _frame: [
            PoseDetection(
                (40, 40, 200, 200),
                0.95,
                landmarks=_landmarks_for_pose("front"),
            )
        ]
    )

    def preview(pose: str, *, csrf: bool = True):
        headers = {"X-Registration-Session": session_id, "X-Pose": pose}
        if csrf:
            headers["X-CSRFToken"] = csrf_token
        return client.post(
            "/api/register/pose-preview",
            data=frame_bytes,
            content_type="application/octet-stream",
            headers=headers,
        )

    with app.app_context():
        before_audits = AuditLog.query.count()
    no_csrf = preview("front", csrf=False)
    assert no_csrf.status_code == 400

    missing_session = client.post(
        "/api/register/pose-preview",
        data=frame_bytes,
        content_type="application/octet-stream",
        headers={
            "X-CSRFToken": csrf_token,
            "X-Registration-Session": "missing",
            "X-Pose": "front",
        },
    )
    assert missing_session.status_code == 404

    response = preview("front")
    assert response.status_code == 200
    result = response.get_json()
    assert result["face_found"] is True
    assert result["in_target"] is True
    assert set(result) == {
        "face_found",
        "direction_detected",
        "target_direction",
        "yaw_delta",
        "pitch_delta",
        "in_target",
        "hint",
    }
    assert "debug_metrics" not in result

    base_detection = FaceDetection(
        (40, 40, 200, 200),
        0.95,
        _basis_embedding(13),
        landmarks=_landmarks_for_pose("front"),
        yaw=0.0,
        pitch=0.0,
        roll=0.0,
    )
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[base_detection],
        pose_detector_fn=lambda _frame: [
            PoseDetection(
                (40, 40, 200, 200),
                0.95,
                landmarks=_landmarks_for_pose("left"),
                yaw=22.0,
                pitch=0.0,
                roll=0.0,
            )
        ],
    )
    front_capture = _submit_pose_frame(client, csrf_token, session_id, "front", frame_bytes)
    assert front_capture.get_json()["accepted"] is True
    with app.app_context():
        pending_before_preview = get_registration_store(app).get(session_id)[1]
        assert pending_before_preview is not None
        pose_count_before_preview = len(pending_before_preview.poses)

    left_feedback = preview("left")
    assert left_feedback.status_code == 200
    assert left_feedback.get_json()["in_target"] is True
    assert left_feedback.get_json()["yaw_delta"] >= 0.20

    app.debug = True
    debug_response = preview("left")
    assert debug_response.status_code == 200
    assert set(debug_response.get_json()["debug_metrics"]) == {
        "nose_x",
        "left_eye_x",
        "right_eye_x",
        "nose_y",
        "eye_line_y",
        "mouth_y",
        "yaw_score",
        "pitch_score",
        "yaw_delta",
        "pitch_delta",
        "direction_detected",
    }
    debug_values = debug_response.get_json()["debug_metrics"]
    assert debug_values["nose_x"] == 138.0
    assert debug_values["left_eye_x"] == 90.0
    assert debug_values["right_eye_x"] == 150.0
    assert debug_values["nose_y"] == 135.0
    assert debug_values["eye_line_y"] == 100.0
    assert debug_values["mouth_y"] == 160.0
    assert debug_values["yaw_score"] == 0.3
    assert abs(debug_values["pitch_score"] - (35 / 60)) < 1e-6
    assert debug_values["direction_detected"] == "left"

    rate_limited = preview("left")
    assert rate_limited.status_code == 429
    app.debug = False

    pending_status, pending = get_registration_store(app).get(session_id)
    assert pending_status == "ok"
    assert pending is not None
    assert len(pending.poses) == pose_count_before_preview == 1
    assert pending.baseline_pose is not None
    with app.app_context():
        assert AuditLog.query.count() == before_audits
        assert User.query.count() == 0
        assert FaceEncoding.query.count() == 0


def test_debug_pose_flip_endpoint_updates_immediately_and_persists(app, client, seeded_admin, tmp_path):
    from app.services.pose_conventions import load_pose_calibration

    app.debug = True
    app.instance_path = str(tmp_path)
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    points = _landmarks_for_pose("left")
    baseline = measure_pose(
        FaceDetection((40, 40, 200, 200), 0.95, _basis_embedding(70), landmarks=_landmarks_for_pose("front"))
    )
    assert baseline is not None
    with app.app_context():
        assert classify_pose(points, baseline).direction_detected == "left"

    flipped = client.post(
        "/api/debug/pose-calibration",
        json={"axis": "yaw"},
        headers={"X-CSRFToken": csrf_token},
    )
    assert flipped.status_code == 200
    assert flipped.get_json()["yaw_sign"] == -1
    with app.app_context():
        assert classify_pose(points, baseline).direction_detected == "right"

    flipped_pitch = client.post(
        "/api/debug/pose-calibration",
        json={"axis": "pitch"},
        headers={"X-CSRFToken": csrf_token},
    )
    assert flipped_pitch.status_code == 200
    assert flipped_pitch.get_json() == {"yaw_sign": -1, "pitch_sign": -1}
    saved = tmp_path / "pose_calibration.json"
    assert saved.exists()
    assert json.loads(saved.read_text(encoding="utf-8")) == {
        "YAW_SIGN": -1,
        "PITCH_SIGN": -1,
    }
    app.config.update(YAW_SIGN=1, PITCH_SIGN=1)
    load_pose_calibration(app)
    assert app.config["YAW_SIGN"] == -1
    assert app.config["PITCH_SIGN"] == -1

    app.debug = False
    hidden = client.post(
        "/api/debug/pose-calibration",
        json={"axis": "pitch"},
        headers={"X-CSRFToken": csrf_token},
    )
    assert hidden.status_code == 404


def test_insightface_pose_preview_skips_recognition_model():
    class Detector:
        def detect(self, _frame, *, max_num, metric):
            assert max_num == 0
            assert metric == "default"
            boxes = np.array([[30, 30, 190, 190, 0.97]], dtype=np.float32)
            keypoints = np.array([_landmarks_for_pose("front")], dtype=np.float32)
            return boxes, keypoints

    class PoseModel:
        def get(self, _frame, face):
            face.pose = np.array([0.0, 0.0, 0.0], dtype=np.float32)

    class RecognitionModel:
        def get(self, _frame, _face):
            raise AssertionError("pose preview must not invoke recognition")

    recognizer = InsightFaceRecognizer()
    recognizer._app = SimpleNamespace(
        det_model=Detector(),
        models={
            "landmark_3d_68": PoseModel(),
            "recognition": RecognitionModel(),
        },
    )
    detections = recognizer.extract_pose_detections(np.ones((240, 240, 3), dtype=np.uint8))
    assert len(detections) == 1
    assert detections[0].yaw == 0.0
    assert np.array_equal(detections[0].landmarks, _landmarks_for_pose("front"))
    assert not hasattr(detections[0], "embedding")


def test_fewer_than_five_poses_is_rejected(app, client, seeded_admin):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    start_resp = client.post(
        "/api/register/start",
        json={
            "name": "Incomplete User",
            "employee_id": "EMP-503",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    )
    session_id = start_resp.get_json()["session_id"]
    sharp_bytes = _make_sharp_frame_bytes()
    emb = _basis_embedding(2)

    for pose in ("front", "left", "right", "up"):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[
                FaceDetection((40, 40, 200, 200), 0.95, emb, landmarks=_landmarks_for_pose(pose))
            ]
        )
        assert _submit_pose_frame(client, csrf_token, session_id, pose, sharp_bytes).get_json()["accepted"] is True

    finish_resp = client.post(
        "/api/register/finish",
        json={"session_id": session_id},
        headers={"X-CSRFToken": csrf_token},
    )
    assert finish_resp.status_code == 400
    assert "5" in finish_resp.get_json()["error"]

    with app.app_context():
        assert User.query.count() == 0
        assert FaceEncoding.query.count() == 0


def test_duplicate_face_and_employee_id_are_rejected(app, client, seeded_admin):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    sharp_bytes = _make_sharp_frame_bytes()
    emb_user_a = _basis_embedding(3)

    # Register existing user A
    s1 = client.post(
        "/api/register/start",
        json={
            "name": "Existing Person",
            "employee_id": "EMP-601",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    ).get_json()["session_id"]

    for pose in ("front", "left", "right", "up", "down"):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[
                FaceDetection((40, 40, 200, 200), 0.95, emb_user_a, landmarks=_landmarks_for_pose(pose))
            ]
        )
        _submit_pose_frame(client, csrf_token, s1, pose, sharp_bytes)

    assert (
        client.post(
            "/api/register/finish",
            json={"session_id": s1},
            headers={"X-CSRFToken": csrf_token},
        ).status_code
        == 201
    )

    # Duplicate employee_id rejected at start
    dup_emp_resp = client.post(
        "/api/register/start",
        json={
            "name": "Another Name",
            "employee_id": "EMP-601",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    )
    assert dup_emp_resp.status_code == 409

    # Attempt to register a new employee_id with a face matching Existing Person
    s2 = client.post(
        "/api/register/start",
        json={
            "name": "Impostor Candidate",
            "employee_id": "EMP-602",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    ).get_json()["session_id"]

    for pose in ("front", "left", "right", "up", "down"):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[
                FaceDetection((40, 40, 200, 200), 0.95, emb_user_a, landmarks=_landmarks_for_pose(pose))
            ]
        )
        _submit_pose_frame(client, csrf_token, s2, pose, sharp_bytes)

    dup_face_resp = client.post(
        "/api/register/finish",
        json={"session_id": s2},
        headers={"X-CSRFToken": csrf_token},
    )
    assert dup_face_resp.status_code == 409
    dup_data = dup_face_resp.get_json()
    assert "Existing Person" in dup_data["error"]
    assert dup_data["matched_user"]["name"] == "Existing Person"

    with app.app_context():
        assert User.query.count() == 1


def test_expired_session_is_rejected(app, client, seeded_admin):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)

    # 1. Expired session rejected on /api/register/frame -> 410
    sid_frame = client.post(
        "/api/register/start",
        json={
            "name": "Expired Flow",
            "employee_id": "EMP-701",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    ).get_json()["session_id"]

    with app.app_context():
        store = get_registration_store(app)
        _, pending = store.get(sid_frame)
        assert pending is not None
        pending.expires_at = now_karachi() - timedelta(seconds=1)

    frame_resp = _submit_pose_frame(
        client, csrf_token, sid_frame, "front", _make_sharp_frame_bytes()
    )
    assert frame_resp.status_code == 410

    # 2. Expired session rejected on /api/register/finish -> 410
    sid_finish = client.post(
        "/api/register/start",
        json={
            "name": "Expired Finish",
            "employee_id": "EMP-702",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    ).get_json()["session_id"]

    with app.app_context():
        store = get_registration_store(app)
        _, pending_fin = store.get(sid_finish)
        assert pending_fin is not None
        pending_fin.expires_at = now_karachi() - timedelta(seconds=1)

    finish_resp = client.post(
        "/api/register/finish",
        json={"session_id": sid_finish},
        headers={"X-CSRFToken": csrf_token},
    )
    assert finish_resp.status_code == 410

    with app.app_context():
        assert User.query.count() == 0
        assert AuditLog.query.filter_by(action="registration.rejected").count() == 2


def _register_user_via_api(client, app, csrf_token: str, name: str, employee_id: str, emb_idx: int) -> int:
    sid = client.post(
        "/api/register/start",
        json={
            "name": name,
            "employee_id": employee_id,
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    ).get_json()["session_id"]

    sharp = _make_sharp_frame_bytes()
    emb = _basis_embedding(emb_idx)
    for pose in ("front", "left", "right", "up", "down"):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[
                FaceDetection((40, 40, 200, 200), 0.95, emb, landmarks=_landmarks_for_pose(pose))
            ]
        )
        assert _submit_pose_frame(client, csrf_token, sid, pose, sharp).get_json()["accepted"] is True

    res = client.post(
        "/api/register/finish",
        json={"session_id": sid},
        headers={"X-CSRFToken": csrf_token},
    )
    assert res.status_code == 201
    return res.get_json()["user"]["id"]


def test_user_data_deletion_anonymize_and_delete_modes(app, client, seeded_admin):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)

    # 1. Default mode: anonymize
    user1_id = _register_user_via_api(client, app, csrf_token, "User One", "EMP-801", emb_idx=4)
    with app.app_context():
        mark_auto_attendance(user1_id)

    # Wrong password rejected (403) and encodings kept
    bad_pw = client.delete(
        f"/api/users/{user1_id}/data",
        json={"password": "WrongPassword!"},
        headers={"X-CSRFToken": csrf_token},
    )
    assert bad_pw.status_code == 403
    with app.app_context():
        assert FaceEncoding.query.filter_by(user_id=user1_id).count() == 5

    del1 = client.delete(
        f"/api/users/{user1_id}/data",
        json={"password": seeded_admin.password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert del1.status_code == 200
    assert del1.get_json()["mode"] == "anonymize"
    assert del1.get_json()["encodings_deleted"] == 5
    assert del1.get_json()["attendance_records_retained"] == 1

    with app.app_context():
        assert FaceEncoding.query.filter_by(user_id=user1_id).count() == 0
        u1 = db.session.get(User, user1_id)
        assert u1 is not None
        assert u1.active is False
        assert u1.name != "User One"
        assert u1.employee_id != "EMP-801"
        assert u1.consent_version is None
        assert AttendanceRecord.query.filter_by(user_id=user1_id).count() == 1

    # 2. Hard-delete mode: deletes User row and unlinks AttendanceRecord (user_id=None)
    app.config["USER_DATA_DELETE_MODE"] = "delete"
    user2_id = _register_user_via_api(client, app, csrf_token, "User Two", "EMP-802", emb_idx=5)
    with app.app_context():
        rec2, _ = mark_auto_attendance(user2_id)
        rec2_id = rec2.id

    del2 = client.delete(
        f"/api/users/{user2_id}/data",
        json={"password": seeded_admin.password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert del2.status_code == 200
    assert del2.get_json()["mode"] == "delete"
    assert del2.get_json()["encodings_deleted"] == 5
    assert del2.get_json()["attendance_records_retained"] == 1

    with app.app_context():
        assert FaceEncoding.query.filter_by(user_id=user2_id).count() == 0
        assert db.session.get(User, user2_id) is None
        retained_rec = db.session.get(AttendanceRecord, rec2_id)
        assert retained_rec is not None
        assert retained_rec.user_id is None
        assert AuditLog.query.filter_by(action="user.data_deleted").count() == 2


def test_mock_recognizer_produces_distinct_identity_embeddings():
    emb_alice_front = MockRecognizer.embedding_for_identity("alice", pose_variation=0.0, pose_slot=0)
    emb_alice_left = MockRecognizer.embedding_for_identity("alice", pose_variation=0.25, pose_slot=1)
    emb_bob = MockRecognizer.embedding_for_identity("bob")
    emb_carol = MockRecognizer.embedding_for_identity("carol")

    rec = MockRecognizer()
    assert rec.compute_similarity(emb_alice_front, emb_alice_left) >= 0.80
    assert rec.compute_similarity(emb_alice_front, emb_bob) < 0.25
    assert rec.compute_similarity(emb_alice_front, emb_carol) < 0.25
    assert rec.compute_similarity(emb_bob, emb_carol) < 0.25


def test_same_person_enforced_three_identities_rejected_and_cancels_after_three_mismatches(
    app, client, seeded_admin
):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    start_resp = client.post(
        "/api/register/start",
        json={
            "name": "One Person Only",
            "employee_id": "EMP-SAME-01",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    )
    assert start_resp.status_code == 201
    session_id = start_resp.get_json()["session_id"]

    emb_p1 = MockRecognizer.embedding_for_identity(10)
    emb_p2 = MockRecognizer.embedding_for_identity(11)
    emb_p3 = MockRecognizer.embedding_for_identity(12)
    frame_bytes = _make_sharp_frame_bytes()

    # Use scripted_sequence to drive front(P1), left(P2), left(P3), left(P2 again -> cancel)
    app.extensions["recognizer"] = MockRecognizer(
        scripted_sequence=[
            [FaceDetection((40, 40, 200, 200), 0.95, emb_p1, landmarks=_landmarks_for_pose("front"))],
            [FaceDetection((40, 40, 200, 200), 0.95, emb_p2, landmarks=_landmarks_for_pose("left"))],
            [FaceDetection((40, 40, 200, 200), 0.95, emb_p3, landmarks=_landmarks_for_pose("left"))],
            [FaceDetection((40, 40, 200, 200), 0.95, emb_p2, landmarks=_landmarks_for_pose("left"))],
        ]
    )

    front_resp = _submit_pose_frame(client, csrf_token, session_id, "front", frame_bytes)
    assert front_resp.status_code == 200
    front_json = front_resp.get_json()
    assert front_json["accepted"] is True
    assert "embedding" not in json.dumps(front_json).lower()

    # Second identity rejected immediately on pose 2 ('left'), not counted as accepted
    mismatch_1 = _submit_pose_frame(client, csrf_token, session_id, "left", frame_bytes)
    assert mismatch_1.status_code == 200
    m1_json = mismatch_1.get_json()
    assert m1_json["accepted"] is False
    assert m1_json["code"] == "identity_mismatch"
    assert m1_json["accepted_count"] == 1
    assert "different person" in m1_json["reason"].lower()

    # Third identity rejected on pose 2 ('left')
    mismatch_2 = _submit_pose_frame(client, csrf_token, session_id, "left", frame_bytes)
    assert mismatch_2.status_code == 200
    m2_json = mismatch_2.get_json()
    assert m2_json["accepted"] is False
    assert m2_json["code"] == "identity_mismatch"
    assert m2_json["accepted_count"] == 1
    assert m2_json["mismatch_count"] == 2

    # 3rd mismatch cancels session and writes registration.rejected_identity_mismatch without image data
    mismatch_3 = _submit_pose_frame(client, csrf_token, session_id, "left", frame_bytes)
    assert mismatch_3.status_code == 409
    m3_json = mismatch_3.get_json()
    assert m3_json["accepted"] is False
    assert m3_json["session_cancelled"] is True
    assert m3_json["code"] == "identity_mismatch_cancelled"
    assert "cancelled" in m3_json["error"].lower()

    # Session is gone; direct API frame/finish calls cannot proceed
    after_cancel_frame = _submit_pose_frame(client, csrf_token, session_id, "left", frame_bytes)
    assert after_cancel_frame.status_code == 404
    after_cancel_finish = client.post(
        "/api/register/finish",
        json={"session_id": session_id},
        headers={"X-CSRFToken": csrf_token},
    )
    assert after_cancel_finish.status_code == 404

    with app.app_context():
        assert User.query.count() == 0
        assert FaceEncoding.query.count() == 0
        audit = AuditLog.query.filter_by(action="registration.rejected_identity_mismatch").one()
        assert "PNG" not in (audit.details or "")
        assert "image" not in (audit.details or "").lower()


def test_same_identity_with_head_turn_variation_accepted_and_average_check_enforced(
    app, client, seeded_admin
):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    app.config["SAME_PERSON_THRESHOLD"] = 0.45

    start_resp = client.post(
        "/api/register/start",
        json={
            "name": "Same Person Poses",
            "employee_id": "EMP-SAME-02",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    )
    session_id = start_resp.get_json()["session_id"]
    frame_bytes = _make_sharp_frame_bytes()

    # Construct poses where head turns lower similarity (~0.55 - 0.90) but stay >= threshold
    front_emb = _basis_embedding(20)
    left_emb = l2_normalize(np.array([0.6 if i == 20 else (0.8 if i == 21 else 0.0) for i in range(512)], dtype=np.float32))
    # Adversarial pose: sim(front)=0.46 >= 0.45, but sim(left)=0.46*0.6 - 0.8879*0.8 = -0.434 -> avg=0.013 < 0.45!
    bad_avg_emb = l2_normalize(np.array([0.46 if i == 20 else (-0.8879 if i == 21 else 0.0) for i in range(512)], dtype=np.float32))
    right_emb = MockRecognizer.embedding_for_identity(20, pose_variation=0.4, pose_slot=2)
    up_emb = MockRecognizer.embedding_for_identity(20, pose_variation=0.35, pose_slot=3)
    down_emb = MockRecognizer.embedding_for_identity(20, pose_variation=0.35, pose_slot=4)

    # Submit front -> accepted
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((40, 40, 200, 200), 0.95, front_emb, landmarks=_landmarks_for_pose("front"))]
    )
    assert _submit_pose_multipart(client, csrf_token, session_id, "front", frame_bytes).get_json()["accepted"] is True

    # Submit left -> accepted (sim to front = 0.60 >= 0.45)
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((40, 40, 200, 200), 0.95, left_emb, landmarks=_landmarks_for_pose("left"))]
    )
    assert _submit_pose_frame(client, csrf_token, session_id, "left", frame_bytes).get_json()["accepted"] is True

    # Submit bad_avg_emb for right -> rejected because average similarity to [front, left] < 0.45!
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((40, 40, 200, 200), 0.95, bad_avg_emb, landmarks=_landmarks_for_pose("right"))]
    )
    rejected_avg = _submit_pose_frame(client, csrf_token, session_id, "right", frame_bytes).get_json()
    assert rejected_avg["accepted"] is False
    assert rejected_avg["code"] == "identity_mismatch"

    # Direct API out-of-order bypass attempt ('up' before 'right') -> 409
    out_of_order = _submit_pose_frame(client, csrf_token, session_id, "up", frame_bytes)
    assert out_of_order.status_code == 409

    # Now submit valid same-person poses for right, up, down -> all accepted and finishes cleanly
    for pose, emb in (("right", right_emb), ("up", up_emb), ("down", down_emb)):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[FaceDetection((40, 40, 200, 200), 0.95, emb, landmarks=_landmarks_for_pose(pose))]
        )
        res = _submit_pose_frame(client, csrf_token, session_id, pose, frame_bytes).get_json()
        assert res["accepted"] is True

    finish_resp = client.post(
        "/api/register/finish",
        json={"session_id": session_id},
        headers={"X-CSRFToken": csrf_token},
    )
    assert finish_resp.status_code == 201
    assert finish_resp.get_json()["encodings_count"] == 5


def test_finish_registration_refuses_tampered_session_with_422_and_saves_nothing(
    app, client, seeded_admin
):
    csrf_token = _login_admin(client, seeded_admin.username, seeded_admin.password)
    start_resp = client.post(
        "/api/register/start",
        json={
            "name": "Tampered Session",
            "employee_id": "EMP-TAMPER-01",
            "consent": True,
            "consent_version": CONSENT_VERSION,
        },
        headers={"X-CSRFToken": csrf_token},
    )
    session_id = start_resp.get_json()["session_id"]
    frame_bytes = _make_sharp_frame_bytes()
    emb_a = MockRecognizer.embedding_for_identity(30)
    emb_b = MockRecognizer.embedding_for_identity(31)

    for pose in ("front", "left", "right", "up", "down"):
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[FaceDetection((40, 40, 200, 200), 0.95, emb_a, landmarks=_landmarks_for_pose(pose))]
        )
        assert _submit_pose_frame(client, csrf_token, session_id, pose, frame_bytes).get_json()["accepted"] is True

    # Tamper with the in-memory session by replacing pose 'right' with a different identity
    with app.app_context():
        status, pending = get_registration_store(app).get(session_id)
        assert status == "ok" and pending is not None
        pending.poses[2] = AcceptedPose(pose="right", embedding=emb_b)

    finish_resp = client.post(
        "/api/register/finish",
        json={"session_id": session_id},
        headers={"X-CSRFToken": csrf_token},
    )
    assert finish_resp.status_code == 422
    assert finish_resp.get_json()["code"] == "identity_mismatch"
    with app.app_context():
        assert User.query.count() == 0
        assert FaceEncoding.query.count() == 0
        assert AuditLog.query.filter_by(action="registration.rejected_identity_mismatch").count() == 1


def test_check_enrollments_cli_people_badge_cache_and_gallery_exclusion(
    app, client, seeded_admin, monkeypatch
):
    emb_a = MockRecognizer.embedding_for_identity(40)
    emb_a_pose2 = MockRecognizer.embedding_for_identity(40, pose_variation=0.1, pose_slot=1)
    emb_b = MockRecognizer.embedding_for_identity(41)

    with app.app_context():
        admin = db.session.get(Admin, seeded_admin.id)
        assert admin is not None
        _, kiosk_token = create_kiosk(name="Gate-Mixed", admin=admin)

        viewer = Admin(
            username="viewer-check",
            password_hash=hash_password("ViewerPass!123"),
            role="viewer",
            active=True,
        )
        db.session.add(viewer)

        clean_user = User(
            name="Clean User",
            employee_id="EMP-CLEAN",
            consent_version=CONSENT_VERSION,
            consent_at=now_karachi(),
            active=True,
        )
        mixed_user = User(
            name="Mixed User",
            employee_id="EMP-MIXED",
            consent_version=CONSENT_VERSION,
            consent_at=now_karachi(),
            active=True,
        )
        db.session.add_all([clean_user, mixed_user])
        db.session.flush()
        db.session.add_all(
            [
                FaceEncoding(user_id=clean_user.id, encrypted_blob=encrypt_embedding(emb_a)),
                FaceEncoding(user_id=clean_user.id, encrypted_blob=encrypt_embedding(emb_a_pose2)),
                FaceEncoding(user_id=mixed_user.id, encrypted_blob=encrypt_embedding(emb_a)),
                FaceEncoding(user_id=mixed_user.id, encrypted_blob=encrypt_embedding(emb_b)),
            ]
        )
        db.session.commit()
        clean_id = clean_user.id
        mixed_id = mixed_user.id
        invalidate_embedding_cache(app)

    # 1. CLI check-enrollments prints table with OK / MIXED and zero biometric data
    cli_result = app.test_cli_runner().invoke(args=["check-enrollments"])
    assert cli_result.exit_code == 0, cli_result.output
    assert "Clean User" in cli_result.output
    assert "EMP-CLEAN" in cli_result.output
    assert "OK" in cli_result.output
    assert "Mixed User" in cli_result.output
    assert "EMP-MIXED" in cli_result.output
    assert "MIXED (needs re-enrollment)" in cli_result.output
    assert "encrypted_blob" not in cli_result.output.lower()
    assert "gAAAA" not in cli_result.output

    # 2. Mixed user is excluded from the recognition gallery
    with app.app_context():
        cache = get_embedding_cache(app)
        # Matching emb_a matches Clean User (not Mixed User)
        match_a = cache.match(emb_a, threshold=0.45, margin=0.08)
        assert match_a.matched_user is not None
        assert match_a.matched_user.id == clean_id
        # Matching emb_b (only belonging to Mixed User) fails recognition completely!
        match_b = cache.match(emb_b, threshold=0.45, margin=0.08)
        assert match_b.matched_user is None

    # /api/recognize also treats Mixed User's face as unknown
    csrf = fetch_csrf_token(client)
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, emb_b, yaw=0.0)]
    )
    recog_resp = client.post(
        "/api/recognize",
        data=_make_sharp_frame_bytes(brightness=140),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf, "X-Kiosk-Token": kiosk_token},
    )
    assert recog_resp.status_code == 200
    assert recog_resp.get_json()["state"] == "unknown"

    # 3. Viewer does NOT get enrollment integrity details (admin-only)
    _login_admin(client, "viewer-check", "ViewerPass!123")
    viewer_people = client.get("/api/users").get_json()
    for item in viewer_people["items"]:
        assert "needs_reenrollment" not in item
        assert "enrollment_status" not in item

    # 4. Admin gets needs_reenrollment computed on demand and cached
    _login_admin(client, seeded_admin.username, seeded_admin.password)
    admin_people = client.get("/api/users").get_json()
    by_emp = {item["employee_id"]: item for item in admin_people["items"]}
    assert by_emp["EMP-CLEAN"]["needs_reenrollment"] is False
    assert by_emp["EMP-CLEAN"]["enrollment_status"] == "OK"
    assert by_emp["EMP-MIXED"]["needs_reenrollment"] is True
    assert by_emp["EMP-MIXED"]["enrollment_status"] == "MIXED"

    # Second call uses cache without calling decrypt_embedding again
    from app.services import enrollment_integrity as ei_module

    def fail_if_decrypted(_blob):
        raise AssertionError("Expected cached enrollment integrity status without decrypting")

    monkeypatch.setattr(ei_module, "decrypt_embedding", fail_if_decrypted)
    cached_people = client.get("/api/users").get_json()
    cached_by_emp = {item["employee_id"]: item for item in cached_people["items"]}
    assert cached_by_emp["EMP-MIXED"]["needs_reenrollment"] is True
    assert get_enrollment_integrity_cache(app) is not None

    # 5. Once Mixed User's biometric data is deleted and re-enrolled cleanly, they are recognized again
    monkeypatch.undo()
    admin_csrf = fetch_csrf_token(client)
    del_resp = client.delete(
        f"/api/users/{mixed_id}/data",
        json={"password": seeded_admin.password},
        headers={"X-CSRFToken": admin_csrf},
    )
    assert del_resp.status_code == 200
    new_id = _register_user_via_api(client, app, admin_csrf, "Mixed User Fixed", "EMP-MIXED-NEW", emb_idx=45)
    with app.app_context():
        fixed_match = get_embedding_cache(app).match(_basis_embedding(45), threshold=0.45, margin=0.08)
        assert fixed_match.matched_user is not None
        assert fixed_match.matched_user.id == new_id
