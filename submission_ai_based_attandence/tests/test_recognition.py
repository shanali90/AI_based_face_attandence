"""Phase 3 tests: kiosk auth, matching margin, streak, liveness, replay, rules, unknown events, manual overrides."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import cv2
import numpy as np

from app.extensions import db
from app.models.attendance import AttendanceRecord
from app.models.audit_log import AuditLog
from app.models.face_encoding import FaceEncoding
from app.models.kiosk import Kiosk
from app.models.unknown_event import UnknownEvent
from app.models.user import User
from app.services.attendance import process_verified_attendance
from app.services.encryption import encrypt_embedding
from app.services.gallery import get_embedding_cache, invalidate_embedding_cache
from app.services.kiosk import create_kiosk
from app.services.recognition_pipeline import _evaluate_challenge
from app.services.recognizer import FaceDetection, MockRecognizer, l2_normalize
from app.services.seed import seed_first_admin
from app.services.state_store import InMemoryStateStore, LivenessChallenge, get_state_store
from app.timezone import KARACHI_TZ, now_karachi
from tests.conftest import fetch_csrf_token


def _login_admin(client, username: str, password: str) -> str:
    csrf = fetch_csrf_token(client)
    resp = client.post(
        "/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRFToken": csrf},
    )
    assert resp.status_code == 200
    return fetch_csrf_token(client)


def _live_frame_bytes(seq: int, *, width: int = 200, height: int = 200) -> bytes:
    """Generate distinct PNG frames above the replay MAD threshold."""
    img = np.full((height, width, 3), 100, dtype=np.uint8)
    # Paint a large region that varies noticeably across sequence numbers
    val = (seq * 45) % 240
    img[0 : height // 2, :] = val
    img[height // 2 :, 0 : width // 2] = (255 - val)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _landmarks_for_yaw(score: float = 0.0, pitch_score: float = 35.0 / 60.0) -> np.ndarray:
    return np.array(
        [
            [90.0, 100.0],
            [150.0, 100.0],
            [120.0 + score * 60.0, 100.0 + pitch_score * 60.0],
            [98.0, 160.0],
            [142.0, 160.0],
        ],
        dtype=np.float32,
    )


def _basis(idx: int, extra: dict[int, float] | None = None) -> np.ndarray:
    v = np.zeros(512, dtype=np.float32)
    v[idx] = 1.0
    if extra:
        for k, val in extra.items():
            v[k] = val
    return l2_normalize(v)


def _enroll_user(name: str, employee_id: str, embedding: np.ndarray, *, active: bool = True) -> int:
    user = User(
        name=name,
        employee_id=employee_id,
        consent_version="v1",
        consent_at=now_karachi(),
        active=active,
    )
    db.session.add(user)
    db.session.flush()
    db.session.add(FaceEncoding(user_id=user.id, encrypted_blob=encrypt_embedding(embedding)))
    db.session.commit()
    invalidate_embedding_cache()
    return user.id


def _post_frame(
    client,
    csrf_token: str,
    kiosk_token: str | None,
    frame_bytes: bytes,
    *,
    session_id: str | None = None,
    nonce: str | None = None,
):
    headers = {"X-CSRFToken": csrf_token}
    if kiosk_token is not None:
        headers["X-Kiosk-Token"] = kiosk_token
    if session_id is not None:
        headers["X-Kiosk-Session"] = session_id
    if nonce is not None:
        headers["X-Challenge-Nonce"] = nonce
    return client.post(
        "/api/recognize",
        data=frame_bytes,
        content_type="application/octet-stream",
        headers=headers,
    )


def test_kiosk_management_auth_rate_limit_and_frame_downscale(app, client, seeded_admin):
    csrf = _login_admin(client, seeded_admin.username, seeded_admin.password)

    # Create kiosk -> plain token returned once
    create_resp = client.post(
        "/api/kiosks",
        json={"name": "Lobby-1"},
        headers={"X-CSRFToken": csrf},
    )
    assert create_resp.status_code == 201
    created = create_resp.get_json()
    kiosk_id = created["kiosk"]["id"]
    plain_token = created["token"]
    assert plain_token.startswith("prs_kiosk_")

    # List kiosks exposes metadata only, never plain token or token_hash
    list_resp = client.get("/api/kiosks")
    assert list_resp.status_code == 200
    kiosks = list_resp.get_json()["kiosks"]
    assert len(kiosks) == 1
    assert "token" not in kiosks[0]
    assert "token_hash" not in kiosks[0]

    # Missing or bad kiosk token -> 401
    assert _post_frame(client, csrf, None, _live_frame_bytes(1)).status_code == 401
    assert _post_frame(client, csrf, "bad-token", _live_frame_bytes(2)).status_code == 401

    # Valid kiosk token succeeds and updates last_seen + downscales oversized dimensions
    seen_shapes: list[tuple[int, int]] = []

    def inspect_detector(frame_bgr: np.ndarray) -> list[FaceDetection]:
        seen_shapes.append(frame_bgr.shape[:2])
        return []

    app.extensions["recognizer"] = MockRecognizer(detector_fn=inspect_detector)
    app.config["RECOGNIZE_MAX_DIMENSION"] = 320
    big_frame = _live_frame_bytes(3, width=960, height=640)
    ok_resp = _post_frame(client, csrf, plain_token, big_frame)
    assert ok_resp.status_code == 200
    assert ok_resp.get_json()["state"] == "no_face"
    assert seen_shapes == [(213, 320)]

    with app.app_context():
        kiosk = db.session.get(Kiosk, kiosk_id)
        assert kiosk is not None and kiosk.last_seen is not None
        assert kiosk.last_seen.tzinfo == KARACHI_TZ

    # Oversized byte payload -> 413
    app.config["RECOGNIZE_MAX_FRAME_BYTES"] = 100
    too_big = _post_frame(client, csrf, plain_token, b"x" * 200)
    assert too_big.status_code == 413
    app.config["RECOGNIZE_MAX_FRAME_BYTES"] = 2 * 1024 * 1024

    # Per-kiosk rate limit -> 429 (2 prior requests already recorded for this kiosk)
    app.config["KIOSK_RATE_LIMIT_MAX_REQUESTS"] = 4
    assert _post_frame(client, csrf, plain_token, _live_frame_bytes(4)).status_code == 200
    assert _post_frame(client, csrf, plain_token, _live_frame_bytes(5)).status_code == 200
    rl_resp = _post_frame(client, csrf, plain_token, _live_frame_bytes(6))
    assert rl_resp.status_code == 429
    assert rl_resp.get_json()["state"] == "rate_limited"
    assert int(rl_resp.headers["Retry-After"]) >= 1

    # Revoke kiosk -> token immediately returns 401
    revoke_resp = client.post(f"/api/kiosks/{kiosk_id}/revoke", headers={"X-CSRFToken": csrf})
    assert revoke_resp.status_code == 200
    assert revoke_resp.get_json()["kiosk"]["active"] is False
    assert _post_frame(client, csrf, plain_token, _live_frame_bytes(7)).status_code == 401


def test_margin_rule_cache_invalidation_and_largest_face_first(app, client):
    with app.app_context():
        admin, _ = seed_first_admin("admin", "AdminPass!123", "superadmin")
        _, token = create_kiosk(name="Gate-A", admin=admin)

        emb_a = _basis(0)
        emb_b = _basis(1)
        uid_a = _enroll_user("User Alpha", "EMP-A", emb_a)
        uid_b = _enroll_user("User Beta", "EMP-B", emb_b)

        cache = get_embedding_cache(app)
        assert cache.is_valid is False
        # Ambiguous probe with ~0.707 cosine to both A and B (margin = 0 < MATCH_MARGIN)
        probe_ambig = l2_normalize(emb_a + 0.96 * emb_b)
        res_ambig = cache.match(probe_ambig, threshold=0.45, margin=0.08)
        assert cache.is_valid is True
        assert cache.build_count == 1
        assert res_ambig.matched_user is None
        assert res_ambig.reason == "insufficient_margin"

        # Clear winner passes margin rule
        probe_a = l2_normalize(emb_a + 0.1 * emb_b)
        res_clear = cache.match(probe_a, threshold=0.45, margin=0.08)
        assert res_clear.matched_user is not None
        assert res_clear.matched_user.id == uid_a

        # Cache invalidates on registration/deletion
        invalidate_embedding_cache(app)
        assert cache.is_valid is False

    # Multiple faces: tiny face ignored, largest face processed first
    csrf = fetch_csrf_token(client)
    app.config["RECOGNIZE_MIN_FACE_AREA_RATIO"] = 0.05
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            # Small face (20x20 = 400 / 40000 = 0.01 < 0.05) -> ignored
            FaceDetection(bbox=(0, 0, 20, 20), det_score=0.99, embedding=emb_a, yaw=0.0),
            # Medium face (60x60 = 3600 / 40000 = 0.09) -> matches A
            FaceDetection(bbox=(10, 10, 70, 70), det_score=0.99, embedding=emb_a, yaw=0.0),
            # Largest face (120x120 = 14400 / 40000 = 0.36) -> matches B
            FaceDetection(bbox=(75, 75, 195, 195), det_score=0.99, embedding=emb_b, yaw=0.0),
        ]
    )
    resp = _post_frame(client, csrf, token, _live_frame_bytes(1))
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["state"] == "scanning"
    assert data["user"]["id"] == uid_b


def test_streak_resets_on_mismatch_and_replay_rejected(app, client):
    with app.app_context():
        admin, _ = seed_first_admin("admin", "AdminPass!123", "superadmin")
        _, token = create_kiosk(name="Gate-Streak", admin=admin)
        emb_a = _basis(10)
        emb_b = _basis(11)
        emb_unknown = _basis(12)
        _enroll_user("Alice", "EMP-10", emb_a)
        uid_b = _enroll_user("Bob", "EMP-11", emb_b)

    # Swap in custom StateStore instance cleanly
    custom_store = InMemoryStateStore()
    app.extensions["recognition_state_store"] = custom_store
    csrf = fetch_csrf_token(client)
    app.config["LIVENESS_CHALLENGES"] = ("turn_left",)

    # Frame 1 & 2 match Alice -> streak 1/3, 2/3
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, emb_a, yaw=0.0)]
    )
    r1 = _post_frame(client, csrf, token, _live_frame_bytes(1)).get_json()
    assert r1["state"] == "scanning" and r1["progress"] == "1/3"

    # Byte-identical replay frame rejected -> 400
    replay_resp = _post_frame(client, csrf, token, _live_frame_bytes(1))
    assert replay_resp.status_code == 400
    assert replay_resp.get_json()["state"] == "replay_rejected"

    # Near-identical frame (single pixel +1 jitter) rejected -> 400
    arr = np.frombuffer(_live_frame_bytes(1), dtype=np.uint8)
    decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    decoded[0, 0, 0] = min(255, int(decoded[0, 0, 0]) + 1)
    ok, jitter_buf = cv2.imencode(".png", decoded)
    assert ok
    near_replay = _post_frame(client, csrf, token, jitter_buf.tobytes())
    assert near_replay.status_code == 400
    assert near_replay.get_json()["state"] == "replay_rejected"

    r2 = _post_frame(client, csrf, token, _live_frame_bytes(2)).get_json()
    assert r2["state"] == "scanning" and r2["progress"] == "2/3"

    # Mismatch (unknown face) resets streak back to 0!
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, emb_unknown, yaw=0.0)]
    )
    r_unk = _post_frame(client, csrf, token, _live_frame_bytes(3)).get_json()
    assert r_unk["state"] == "unknown"

    # Switching back to Alice restarts at 1/3
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, emb_a, yaw=0.0)]
    )
    r_alice_again = _post_frame(client, csrf, token, _live_frame_bytes(4)).get_json()
    assert r_alice_again["state"] == "scanning" and r_alice_again["progress"] == "1/3"

    # Switching directly to Bob resets streak to Bob 1/3 -> 2/3 -> challenge
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, emb_b, yaw=0.0)]
    )
    assert _post_frame(client, csrf, token, _live_frame_bytes(5)).get_json()["progress"] == "1/3"
    assert _post_frame(client, csrf, token, _live_frame_bytes(6)).get_json()["progress"] == "2/3"
    r_chal = _post_frame(client, csrf, token, _live_frame_bytes(7)).get_json()
    assert r_chal["state"] == "challenge"
    assert r_chal["user"]["id"] == uid_b
    assert get_state_store(app) is custom_store


def test_liveness_pass_blink_fail_identity_mismatch_and_timeout(app, client):
    with app.app_context():
        admin, _ = seed_first_admin("admin", "AdminPass!123", "superadmin")
        _, token = create_kiosk(name="Gate-Live", admin=admin)
        emb_u1 = _basis(20)
        emb_u2 = _basis(21)
        uid1 = _enroll_user("Zainab", "EMP-20", emb_u1)
        _enroll_user("Tariq", "EMP-21", emb_u2)

    csrf = fetch_csrf_token(client)
    seq = 1

    def next_bytes():
        nonlocal seq
        seq += 1
        return _live_frame_bytes(seq)

    def reach_challenge(emb, *, session_id: str, challenge_type: str, ear: float | None = None):
        app.config["LIVENESS_CHALLENGES"] = (challenge_type,)
        app.extensions["recognizer"] = MockRecognizer(
            scripted_detections=[
                FaceDetection(
                    (20, 20, 160, 160),
                    0.99,
                    emb,
                    landmarks=_landmarks_for_yaw(),
                    yaw=0.0,
                    ear=ear,
                )
            ]
        )
        assert _post_frame(client, csrf, token, next_bytes(), session_id=session_id).get_json()["state"] == "scanning"
        assert _post_frame(client, csrf, token, next_bytes(), session_id=session_id).get_json()["state"] == "scanning"
        chal = _post_frame(client, csrf, token, next_bytes(), session_id=session_id).get_json()
        assert chal["state"] == "challenge"
        assert chal["challenge"]["type"] == challenge_type
        return chal["challenge"]["nonce"]

    # 1. Wrong direction fails liveness (turn_right when challenged turn_left)
    n1 = reach_challenge(emb_u1, session_id="s-wrong", challenge_type="turn_left")
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                (20, 20, 160, 160),
                0.99,
                emb_u1,
                landmarks=_landmarks_for_yaw(-0.3),
                yaw=22.0,
            )
        ]
    )
    fail_dir = _post_frame(client, csrf, token, next_bytes(), session_id="s-wrong", nonce=n1).get_json()
    assert fail_dir["state"] == "liveness_failed"
    assert fail_dir["reason"] == "wrong_direction"

    # 2. Identity swap during challenge fails liveness
    n2 = reach_challenge(emb_u1, session_id="s-swap", challenge_type="turn_left")
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                (20, 20, 160, 160),
                0.99,
                emb_u2,
                landmarks=_landmarks_for_yaw(0.3),
                yaw=-22.0,
            )
        ]
    )
    fail_swap = _post_frame(client, csrf, token, next_bytes(), session_id="s-swap", nonce=n2).get_json()
    assert fail_swap["state"] == "liveness_failed"
    assert fail_swap["reason"] == "identity_mismatch"

    # 3. Timeout fails liveness
    n3 = reach_challenge(emb_u1, session_id="s-timeout", challenge_type="turn_right")
    with app.app_context():
        kiosk = Kiosk.query.filter_by(name="Gate-Live").one()
        st = get_state_store(app).get(f"kiosk:{kiosk.id}:session:s-timeout")
        assert st is not None and st.challenge is not None
        st.challenge.deadline = now_karachi() - timedelta(seconds=1)
    fail_to = _post_frame(client, csrf, token, next_bytes(), session_id="s-timeout", nonce=n3).get_json()
    assert fail_to["state"] == "liveness_failed"
    assert fail_to["reason"] == "timeout"

    with app.app_context():
        assert AttendanceRecord.query.count() == 0
        assert AuditLog.query.filter_by(action="liveness.failed").count() == 3


    # 4. Blink liveness pass marks attendance
    n4 = reach_challenge(emb_u1, session_id="s-blink", challenge_type="blink", ear=0.30)
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[
            FaceDetection(
                (20, 20, 160, 160),
                0.99,
                emb_u1,
                landmarks=_landmarks_for_yaw(),
                yaw=0.0,
                ear=0.14,
            )
        ]
    )
    pass_blink = _post_frame(client, csrf, token, next_bytes(), session_id="s-blink", nonce=n4).get_json()
    assert pass_blink["state"] == "verified"
    assert pass_blink["action"] == "check_in"
    assert pass_blink["user"]["id"] == uid1


def test_kiosk_liveness_turns_follow_user_left_and_right(app):
    with app.app_context():
        now = now_karachi()
        left_challenge = LivenessChallenge(
            challenge_type="turn_left",
            nonce="left",
            user_id=1,
            issued_at=now,
            deadline=now + timedelta(seconds=5),
            baseline_yaw=0.0,
            baseline_pitch=35.0 / 60.0,
        )
        right_challenge = LivenessChallenge(
            challenge_type="turn_right",
            nonce="right",
            user_id=1,
            issued_at=now,
            deadline=now + timedelta(seconds=5),
            baseline_yaw=0.0,
            baseline_pitch=35.0 / 60.0,
        )
        left_detection = FaceDetection(
            (0, 0, 10, 10),
            0.99,
            _basis(1),
            landmarks=_landmarks_for_yaw(0.3),
            yaw=-20.0,
        )
        right_detection = FaceDetection(
            (0, 0, 10, 10),
            0.99,
            _basis(1),
            landmarks=_landmarks_for_yaw(-0.3),
            yaw=20.0,
        )

        assert _evaluate_challenge(challenge=left_challenge, detection=left_detection)[0] == "passed"
        assert _evaluate_challenge(challenge=right_challenge, detection=right_detection)[0] == "passed"
        assert _evaluate_challenge(challenge=left_challenge, detection=right_detection) == (
            "failed",
            "wrong_direction",
        )


def test_kiosk_liveness_uses_the_configured_yaw_sign(app):
    with app.app_context():
        challenge = LivenessChallenge(
            challenge_type="turn_left",
            nonce="signed-left",
            user_id=1,
            issued_at=now_karachi(),
            deadline=now_karachi() + timedelta(seconds=5),
            baseline_yaw=0.0,
            baseline_pitch=35.0 / 60.0,
            baseline_ear=None,
        )
        detection = FaceDetection(
            (0, 0, 10, 10),
            0.99,
            _basis(2),
            landmarks=_landmarks_for_yaw(0.3),
            yaw=-20.0,
        )
        app.config["YAW_SIGN"] = 1
        assert _evaluate_challenge(challenge=challenge, detection=detection)[0] == "passed"
        app.config["YAW_SIGN"] = -1
        assert _evaluate_challenge(challenge=challenge, detection=detection) == (
            "failed",
            "wrong_direction",
        )


def test_attendance_rules_late_present_checkout_gap_and_kiosk_modes(app):
    with app.app_context():
        app.config["WORK_START"] = "09:00"
        app.config["LATE_AFTER"] = 15
        app.config["MIN_CHECKOUT_GAP_MINUTES"] = 60
        app.config["KIOSK_MODE"] = "auto"

        u_present = _enroll_user("OnTime", "EMP-30", _basis(30))
        u_late = _enroll_user("LateComer", "EMP-31", _basis(31))

        # 09:10 PKT -> present; 09:20 PKT -> late
        t_in = datetime(2026, 12, 4, 9, 10, tzinfo=KARACHI_TZ)
        res_in = process_verified_attendance(user_id=u_present, kiosk_name="K1", timestamp=t_in)
        assert res_in["state"] == "verified"
        assert res_in["action"] == "check_in"
        assert res_in["status"] == "present"

        res_late = process_verified_attendance(
            user_id=u_late,
            kiosk_name="K1",
            timestamp=datetime(2026, 12, 4, 9, 20, tzinfo=KARACHI_TZ),
        )
        assert res_late["state"] == "verified"
        assert res_late["status"] == "late"

        # 30 minutes later (< 60 min gap) -> already_marked, no check_out
        res_early = process_verified_attendance(
            user_id=u_present,
            kiosk_name="K1",
            timestamp=t_in + timedelta(minutes=30),
        )
        assert res_early["state"] == "already_marked"
        assert res_early["check_out"] is None

        # KIOSK_MODE="check_in" ignores check_out even after gap
        app.config["KIOSK_MODE"] = "check_in"
        res_ci_only = process_verified_attendance(
            user_id=u_present,
            kiosk_name="K1",
            timestamp=t_in + timedelta(hours=8),
        )
        assert res_ci_only["state"] == "already_marked"
        assert res_ci_only["check_out"] is None

        # Switch back to auto -> 8h later sets check_out
        app.config["KIOSK_MODE"] = "auto"
        res_out = process_verified_attendance(
            user_id=u_present,
            kiosk_name="K1",
            timestamp=t_in + timedelta(hours=8),
        )
        assert res_out["state"] == "verified"
        assert res_out["action"] == "check_out"
        assert res_out["check_out"] is not None

        # Subsequent scan same day -> already_marked with both check_in and check_out
        res_after = process_verified_attendance(
            user_id=u_present,
            kiosk_name="K1",
            timestamp=t_in + timedelta(hours=9),
        )
        assert res_after["state"] == "already_marked"
        assert res_after["check_in"] is not None and res_after["check_out"] is not None
        assert AttendanceRecord.query.filter_by(user_id=u_present).count() == 1


def test_holiday_skip_working_days_and_mark_absent_idempotent(app, client, seeded_admin):
    app.config["CRON_SECRET"] = "super-secret-cron-token-123"
    csrf = _login_admin(client, seeded_admin.username, seeded_admin.password)

    with app.app_context():
        uid1 = _enroll_user("ActiveOne", "EMP-40", _basis(40), active=True)
        uid2 = _enroll_user("ActiveTwo", "EMP-41", _basis(41), active=True)
        _enroll_user("InactiveUser", "EMP-42", _basis(42), active=False)

        # Mark ActiveOne present on Friday 2026-12-04
        process_verified_attendance(
            user_id=uid1,
            kiosk_name="K1",
            timestamp=datetime(2026, 12, 4, 9, 0, tzinfo=KARACHI_TZ),
        )

    # 1. Weekend (Saturday 2026-12-05) -> skipped
    res_sat = client.post(
        "/api/cron/mark-absent",
        json={"date": "2026-12-05"},
        headers={"Authorization": "Bearer super-secret-cron-token-123"},
    )
    assert res_sat.status_code == 200
    assert res_sat.get_json()["status"] == "skipped"
    assert res_sat.get_json()["reason"] == "non_working_day"

    # 2. Holiday (Monday 2026-12-07) -> skipped
    hol_resp = client.post(
        "/api/holidays",
        json={"date": "2026-12-07", "name": "Public Holiday"},
        headers={"X-CSRFToken": csrf},
    )
    assert hol_resp.status_code == 201
    res_hol = client.post(
        "/api/cron/mark-absent",
        json={"date": "2026-12-07"},
        headers={"Authorization": "Bearer super-secret-cron-token-123"},
    )
    assert res_hol.status_code == 200
    assert res_hol.get_json()["status"] == "skipped"
    assert res_hol.get_json()["reason"] == "holiday"

    # 3. Cron endpoint enforces Bearer CRON_SECRET
    assert client.post("/api/cron/mark-absent", json={"date": "2026-12-04"}).status_code == 401
    assert (
        client.post(
            "/api/cron/mark-absent",
            json={"date": "2026-12-04"},
            headers={"Authorization": "Bearer wrong-secret"},
        ).status_code
        == 401
    )

    # 4. Working day 2026-12-04 -> marks ActiveTwo absent; calling twice is idempotent
    first_run = client.post(
        "/api/cron/mark-absent",
        json={"date": "2026-12-04"},
        headers={"Authorization": "Bearer super-secret-cron-token-123"},
    )
    assert first_run.status_code == 200
    assert first_run.get_json()["marked_count"] == 1

    second_run = client.post(
        "/api/cron/mark-absent",
        json={"date": "2026-12-04"},
        headers={"Authorization": "Bearer super-secret-cron-token-123"},
    )
    assert second_run.status_code == 200
    assert second_run.get_json()["marked_count"] == 0

    # Also exercise CLI command `flask mark-absent` idempotently
    cli_res = app.test_cli_runner().invoke(args=["mark-absent", "--date", "2026-12-04"])
    assert cli_res.exit_code == 0
    assert "marked_count=0" in cli_res.output

    with app.app_context():
        rec2 = AttendanceRecord.query.filter_by(user_id=uid2, date=date(2026, 12, 4)).one()
        assert rec2.status == "absent"
        assert AttendanceRecord.query.filter_by(date=date(2026, 12, 4)).count() == 2


def test_unknown_event_stores_no_image_and_merges_within_30s(app, client):
    cols = set(UnknownEvent.__table__.columns.keys())
    assert cols == {"id", "kiosk_id", "timestamp", "last_seen_at", "best_score", "occurrence_count"}

    with app.app_context():
        admin, _ = seed_first_admin("admin", "AdminPass!123", "superadmin")
        _, token = create_kiosk(name="Gate-Unk", admin=admin)
        _enroll_user("Known", "EMP-50", _basis(50))

    csrf = fetch_csrf_token(client)
    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, _basis(51), yaw=0.0)]
    )

    r1 = _post_frame(client, csrf, token, _live_frame_bytes(1))
    r2 = _post_frame(client, csrf, token, _live_frame_bytes(2))
    assert r1.get_json()["state"] == "unknown"
    assert r2.get_json()["state"] == "unknown"

    with app.app_context():
        events = UnknownEvent.query.all()
        assert len(events) == 1
        assert events[0].occurrence_count == 2
        # Shift last_seen_at past 30s merge window -> next unknown event creates new row
        events[0].last_seen_at = now_karachi() - timedelta(seconds=35)
        db.session.commit()

    r3 = _post_frame(client, csrf, token, _live_frame_bytes(3))
    assert r3.get_json()["state"] == "unknown"
    with app.app_context():
        assert UnknownEvent.query.count() == 2


def test_manual_attendance_requires_reason_and_logs_old_values(app, client, seeded_admin):
    csrf = _login_admin(client, seeded_admin.username, seeded_admin.password)
    with app.app_context():
        uid = _enroll_user("Manual User", "EMP-60", _basis(60))

    # Missing reason rejected
    bad = client.post(
        "/api/attendance/manual",
        json={"user_id": uid, "date": "2026-12-04", "status": "present", "reason": "   "},
        headers={"X-CSRFToken": csrf},
    )
    assert bad.status_code == 400

    # Create manual record
    create_res = client.post(
        "/api/attendance/manual",
        json={
            "user_id": uid,
            "date": "2026-12-04",
            "status": "late",
            "check_in": "09:30",
            "reason": "Camera offline during morning shift",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert create_res.status_code == 201
    created_rec = create_res.get_json()["record"]
    assert created_rec["source"] == "manual"
    assert created_rec["flagged"] is True
    assert created_rec["status"] == "late"

    # Edit existing record -> preserves old values in AuditLog
    edit_res = client.post(
        "/api/attendance/manual",
        json={
            "user_id": uid,
            "date": "2026-12-04",
            "status": "present",
            "check_in": "08:55",
            "check_out": "17:05",
            "reason": "Verified morning arrival via supervisor",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert edit_res.status_code == 200
    edited = edit_res.get_json()
    assert edited["updated"] is True
    assert edited["record"]["status"] == "present"
    assert edited["record"]["flagged"] is True
    assert edited["record"]["source"] == "manual"

    with app.app_context():
        audit = AuditLog.query.filter_by(action="attendance.manual_update").one()
        assert '"status": "late"' in (audit.details or "")
        assert '"status": "present"' in (audit.details or "")
        assert "Verified morning arrival via supervisor" in (audit.details or "")


def test_mock_accuracy_regression_genuine_impostor_margin_and_streak_reset(app, client):
    with app.app_context():
        admin, _ = seed_first_admin("admin", "AdminPass!123", "superadmin")
        _, token = create_kiosk(name="Gate-Accuracy", admin=admin)
        emb_a = MockRecognizer.embedding_for_identity("person-alpha")
        emb_b = MockRecognizer.embedding_for_identity("person-beta")
        emb_impostor = MockRecognizer.embedding_for_identity("impostor-gamma")
        uid_a = _enroll_user("Alpha Person", "EMP-ACC-1", emb_a)
        uid_b = _enroll_user("Beta Person", "EMP-ACC-2", emb_b)

        # Genuine probes with slight pose jitter stay above threshold and clear margin.
        genuine_a = MockRecognizer.embedding_for_identity("person-alpha", pose_variation=0.25, pose_slot=1)
        genuine_b = MockRecognizer.embedding_for_identity("person-beta", pose_variation=0.25, pose_slot=2)
        gallery = get_embedding_cache()
        threshold = float(app.config["MATCH_THRESHOLD"])
        margin = float(app.config["MATCH_MARGIN"])

        res_a = gallery.match(genuine_a, threshold=threshold, margin=margin)
        assert res_a.matched_user is not None and res_a.matched_user.id == uid_a
        assert res_a.best_score >= threshold and res_a.margin >= margin

        res_b = gallery.match(genuine_b, threshold=threshold, margin=margin)
        assert res_b.matched_user is not None and res_b.matched_user.id == uid_b
        assert res_b.best_score >= threshold and res_b.margin >= margin

        # Unenrolled impostor rejected below threshold.
        res_imp = gallery.match(emb_impostor, threshold=threshold, margin=margin)
        assert res_imp.matched_user is None
        assert res_imp.reason == "below_threshold"

        # Ambiguous probe equally close to Alpha and Beta is rejected by margin rule.
        blended = l2_normalize(emb_a + emb_b)
        res_amb = gallery.match(blended, threshold=threshold, margin=margin)
        assert res_amb.matched_user is None
        assert res_amb.reason == "insufficient_margin"

    # Pipeline streak resets when recognized identity switches mid-streak.
    app.extensions["recognition_state_store"] = InMemoryStateStore()
    csrf = fetch_csrf_token(client)

    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, genuine_a, yaw=0.0)]
    )
    step1 = _post_frame(client, csrf, token, _live_frame_bytes(31)).get_json()
    assert step1["state"] == "scanning" and step1["progress"] == "1/3"
    step2 = _post_frame(client, csrf, token, _live_frame_bytes(32)).get_json()
    assert step2["state"] == "scanning" and step2["progress"] == "2/3"

    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, emb_impostor, yaw=0.0)]
    )
    imp_resp = _post_frame(client, csrf, token, _live_frame_bytes(33)).get_json()
    assert imp_resp["state"] == "unknown"

    app.extensions["recognizer"] = MockRecognizer(
        scripted_detections=[FaceDetection((20, 20, 160, 160), 0.99, genuine_b, yaw=0.0)]
    )
    switch_resp = _post_frame(client, csrf, token, _live_frame_bytes(34)).get_json()
    assert switch_resp["state"] == "scanning"
    assert switch_resp["progress"] == "1/3"
    assert switch_resp["user"]["id"] == uid_b


def test_scanning_frames_throttle_kiosk_last_seen_db_writes(app, client):
    with app.app_context():
        admin, _ = seed_first_admin("admin", "AdminPass!123", "superadmin")
        kiosk, token = create_kiosk(name="Gate-Heartbeat", admin=admin)
        kiosk_id = kiosk.id
        assert kiosk.last_seen is None

    app.extensions["recognition_state_store"] = InMemoryStateStore()
    app.extensions["recognizer"] = MockRecognizer(scripted_detections=[])
    csrf = fetch_csrf_token(client)

    assert _post_frame(client, csrf, token, _live_frame_bytes(41)).status_code == 200
    with app.app_context():
        first_seen = db.session.get(Kiosk, kiosk_id).last_seen
        assert first_seen is not None

    # Immediate second scanning frame within 15s keeps the same last_seen timestamp (no DB write).
    assert _post_frame(client, csrf, token, _live_frame_bytes(42)).status_code == 200
    with app.app_context():
        second_seen = db.session.get(Kiosk, kiosk_id).last_seen
        assert second_seen == first_seen
