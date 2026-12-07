"""End-to-end /api/recognize pipeline: kiosk auth, matching, streak, liveness, and attendance."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Any

import cv2
import numpy as np
from flask import current_app

from app.extensions import db
from app.models.kiosk import Kiosk
from app.models.unknown_event import UnknownEvent
from app.services.attendance import process_verified_attendance
from app.services.audit import record_audit
from app.services.gallery import CachedUserInfo, MatchResult, get_embedding_cache
from app.services.kiosk import authenticate_kiosk_token, get_kiosk_rate_limiter
from app.services.pose_conventions import PoseScores, classify_pose, pose_scores_from_landmarks
from app.services.recognizer import FaceDetection, decode_image_bytes, get_recognizer
from app.services.state_store import KioskRecognitionState, LivenessChallenge, get_state_store
from app.timezone import now_karachi

_KIOSK_HEARTBEAT_INTERVAL_SECONDS = 15.0


def _touch_kiosk_last_seen(kiosk: Kiosk, now: datetime) -> bool:
    """Update kiosk heartbeat only when unset or past the heartbeat interval."""
    if kiosk.last_seen is None or (now - kiosk.last_seen).total_seconds() >= _KIOSK_HEARTBEAT_INTERVAL_SECONDS:
        kiosk.last_seen = now
        return True
    return False


def _commit_if_dirty() -> None:
    """Commit only when DB rows were actually created or modified (avoids writes on scan frames)."""
    if db.session.new or db.session.dirty or db.session.deleted:
        db.session.commit()


def _bbox_area_in_frame(bbox: tuple[int, int, int, int], frame_w: int, frame_h: int) -> int:
    x1, y1, x2, y2 = bbox
    cx1 = max(0, min(int(x1), frame_w))
    cy1 = max(0, min(int(y1), frame_h))
    cx2 = max(0, min(int(x2), frame_w))
    cy2 = max(0, min(int(y2), frame_h))
    return max(0, cx2 - cx1) * max(0, cy2 - cy1)


def _normalize_bbox(bbox: tuple[int, int, int, int], frame_w: int, frame_h: int) -> dict[str, float]:
    """Normalize (x1, y1, x2, y2) pixel bbox into 0..1 fractions {x, y, w, h}."""
    safe_w = max(int(frame_w), 1)
    safe_h = max(int(frame_h), 1)
    x1, y1, x2, y2 = bbox
    cx1 = max(0, min(int(x1), safe_w))
    cy1 = max(0, min(int(y1), safe_h))
    cx2 = max(cx1, min(int(x2), safe_w))
    cy2 = max(cy1, min(int(y2), safe_h))
    return {
        "x": round(cx1 / float(safe_w), 4),
        "y": round(cy1 / float(safe_h), 4),
        "w": round((cx2 - cx1) / float(safe_w), 4),
        "h": round((cy2 - cy1) / float(safe_h), 4),
    }


def _downscale_if_needed(frame_bgr: np.ndarray, max_dimension: int) -> np.ndarray:
    h, w = frame_bgr.shape[:2]
    longest = max(h, w)
    if max_dimension <= 0 or longest <= max_dimension:
        return frame_bgr
    scale = max_dimension / float(longest)
    new_w = max(1, round(w * scale))
    new_h = max(1, round(h * scale))
    return cv2.resize(frame_bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)


def _compute_frame_fingerprint(frame_bgr: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (16, 16), interpolation=cv2.INTER_AREA).astype(np.float32)


def _is_replay_frame(
    image_bytes: bytes,
    fingerprint: np.ndarray,
    state: KioskRecognitionState,
    *,
    max_mad: float,
) -> bool:
    frame_hash = hashlib.sha256(image_bytes).hexdigest()
    if frame_hash in state.recent_frame_hashes:
        return True

    for prev_bytes in state.recent_frame_fingerprints:
        prev_fp = np.frombuffer(prev_bytes, dtype=np.float32)
        if prev_fp.shape == fingerprint.reshape(-1).shape:
            mad = float(np.mean(np.abs(fingerprint.reshape(-1) - prev_fp)))
            if mad <= max_mad:
                return True
    return False


def _record_frame_history(
    image_bytes: bytes,
    fingerprint: np.ndarray,
    state: KioskRecognitionState,
    *,
    history_size: int,
) -> None:
    frame_hash = hashlib.sha256(image_bytes).hexdigest()
    state.recent_frame_hashes.append(frame_hash)
    state.recent_frame_fingerprints.append(fingerprint.reshape(-1).tobytes())
    while len(state.recent_frame_hashes) > history_size:
        state.recent_frame_hashes.popleft()
    while len(state.recent_frame_fingerprints) > history_size:
        state.recent_frame_fingerprints.popleft()


def _extract_pose_scores(detection: FaceDetection) -> PoseScores | None:
    if detection.landmarks is not None:
        return pose_scores_from_landmarks(detection.landmarks)
    return None


def _eligible_challenges(detection: FaceDetection) -> list[str]:
    configured = current_app.config.get("LIVENESS_CHALLENGES")
    if configured:
        if isinstance(configured, str):
            base = [c.strip().lower() for c in configured.split(",") if c.strip()]
        else:
            base = [str(c).strip().lower() for c in configured]
    else:
        base = ["turn_left", "turn_right", "blink"]

    eligible = []
    for ctype in base:
        if ctype == "blink" and detection.ear is None:
            continue
        if ctype in ("turn_left", "turn_right", "blink"):
            eligible.append(ctype)
    return eligible or ["turn_left", "turn_right"]


def _record_unknown_event(
    *,
    kiosk_id: int,
    best_score: float,
    now: datetime,
) -> UnknownEvent:
    merge_seconds = int(current_app.config.get("UNKNOWN_MERGE_WINDOW_SECONDS", 30))
    cutoff = now - timedelta(seconds=merge_seconds)
    recent = (
        UnknownEvent.query.filter(
            UnknownEvent.kiosk_id == kiosk_id,
            UnknownEvent.last_seen_at >= cutoff,
        )
        .order_by(UnknownEvent.last_seen_at.desc())
        .first()
    )
    if recent is not None:
        recent.last_seen_at = now
        recent.best_score = max(float(recent.best_score), float(best_score))
        recent.occurrence_count += 1
        db.session.commit()
        return recent

    event = UnknownEvent(
        kiosk_id=kiosk_id,
        timestamp=now,
        last_seen_at=now,
        best_score=float(best_score),
        occurrence_count=1,
    )
    db.session.add(event)
    db.session.commit()
    return event


def _user_dict(user: CachedUserInfo) -> dict[str, Any]:
    return {
        "id": user.id,
        "name": user.name,
        "employee_id": user.employee_id,
    }


def _evaluate_challenge(
    *,
    challenge: LivenessChallenge,
    detection: FaceDetection,
) -> tuple[str, str | None]:
    """Return ('passed' | 'failed' | 'pending', reason)."""
    if challenge.challenge_type in ("turn_left", "turn_right"):
        if detection.landmarks is None:
            return "pending", None
        baseline = (
            PoseScores(challenge.baseline_yaw, challenge.baseline_pitch)
            if challenge.baseline_yaw is not None and challenge.baseline_pitch is not None
            else None
        )
        direction = classify_pose(detection.landmarks, baseline).direction_detected
        expected = "left" if challenge.challenge_type == "turn_left" else "right"
        if direction == expected:
            return "passed", None
        if direction in ("left", "right") and direction != expected:
            return "failed", "wrong_direction"
        return "pending", None

    if challenge.challenge_type == "blink":
        ear = detection.ear
        if ear is None:
            return "pending", None
        ear_threshold = float(current_app.config.get("LIVENESS_BLINK_EAR_THRESHOLD", 0.21))
        min_drop = float(current_app.config.get("LIVENESS_BLINK_MIN_DROP", 0.05))
        if ear <= ear_threshold or (
            challenge.baseline_ear is not None and (challenge.baseline_ear - ear) >= min_drop
        ):
            return "passed", None
        return "pending", None

    return "failed", "unsupported_challenge"


def process_recognize_request(
    *,
    kiosk_token: str | None,
    kiosk_session_id: str | None,
    challenge_nonce: str | None,
    image_bytes: bytes,
    ip: str | None = None,
) -> tuple[dict[str, Any], int, dict[str, str]]:
    """Run the full kiosk recognition state machine and return (payload, status, headers)."""
    kiosk: Kiosk | None = authenticate_kiosk_token(kiosk_token)
    if kiosk is None:
        return {"error": "Valid kiosk token is required."}, 401, {}

    now = now_karachi()
    _touch_kiosk_last_seen(kiosk, now)

    rate_limiter = get_kiosk_rate_limiter()
    max_reqs = int(current_app.config.get("KIOSK_RATE_LIMIT_MAX_REQUESTS", 120))
    window_secs = float(current_app.config.get("KIOSK_RATE_LIMIT_WINDOW_SECONDS", 10))
    allowed, retry_after = rate_limiter.allow(
        kiosk.id,
        max_requests=max_reqs,
        window_seconds=window_secs,
    )
    if not allowed:
        _commit_if_dirty()
        return (
            {
                "state": "rate_limited",
                "error": "Kiosk request rate limit exceeded.",
                "retry_after": retry_after,
            },
            429,
            {"Retry-After": str(retry_after)},
        )

    max_frame_bytes = int(current_app.config.get("RECOGNIZE_MAX_FRAME_BYTES", 2 * 1024 * 1024))
    if not image_bytes:
        _commit_if_dirty()
        return {"error": "No image frame provided."}, 400, {}
    if len(image_bytes) > max_frame_bytes:
        _commit_if_dirty()
        return {
            "error": f"Image frame exceeds maximum allowed size ({max_frame_bytes} bytes)."
        }, 413, {}

    try:
        raw_frame_bgr = decode_image_bytes(image_bytes)
    except ValueError as exc:
        _commit_if_dirty()
        return {"error": str(exc)}, 400, {}

    max_dim = int(current_app.config.get("RECOGNIZE_MAX_DIMENSION", 640))
    frame_bgr = _downscale_if_needed(raw_frame_bgr, max_dim)

    clean_session = (kiosk_session_id or "default").strip() or "default"
    state_key = f"kiosk:{kiosk.id}:session:{clean_session}"
    state_store = get_state_store()
    state_ttl = int(current_app.config.get("STATE_STORE_TTL_SECONDS", 120))
    with db.session.no_autoflush:
        state = state_store.get(state_key) or KioskRecognitionState()

    fingerprint = _compute_frame_fingerprint(frame_bgr)
    replay_max_mad = float(current_app.config.get("REPLAY_MAX_MAD", 1.5))
    if _is_replay_frame(image_bytes, fingerprint, state, max_mad=replay_max_mad):
        _commit_if_dirty()
        return (
            {
                "state": "replay_rejected",
                "error": "Duplicate or near-identical frame rejected (replay check).",
                "reason": "replay_detected",
            },
            400,
            {},
        )

    history_size = int(current_app.config.get("REPLAY_HISTORY_SIZE", 10))
    _record_frame_history(image_bytes, fingerprint, state, history_size=history_size)
    state.last_frame_at = now

    recognizer = get_recognizer()
    detections = recognizer.extract_embeddings(frame_bgr)

    frame_h, frame_w = frame_bgr.shape[:2]
    frame_area = max(frame_h * frame_w, 1)
    min_face_ratio = float(current_app.config.get("RECOGNIZE_MIN_FACE_AREA_RATIO", 0.02))

    sized_detections: list[tuple[int, FaceDetection]] = []
    for det in detections:
        area = _bbox_area_in_frame(det.bbox, frame_w, frame_h)
        if (float(area) / float(frame_area)) >= min_face_ratio:
            sized_detections.append((area, det))

    # Process the largest face first.
    sized_detections.sort(key=lambda item: item[0], reverse=True)
    valid_detections = [det for _, det in sized_detections]

    gallery = get_embedding_cache()
    match_threshold = float(
        current_app.config.get(
            "MATCH_THRESHOLD",
            current_app.config.get("RECOGNITION_THRESHOLD", 0.45),
        )
    )
    match_margin = float(current_app.config.get("MATCH_MARGIN", 0.08))

    # --- Active liveness challenge branch ---
    if state.challenge is not None:
        challenge = state.challenge
        if now > challenge.deadline:
            state.clear_challenge()
            state_store.set(state_key, state, ttl_seconds=state_ttl)
            record_audit(
                actor=f"kiosk:{kiosk.name}",
                action="liveness.failed",
                target=f"user:{challenge.user_id}",
                ip=ip,
                details={
                    "reason": "timeout",
                    "challenge_type": challenge.challenge_type,
                    "nonce": challenge.nonce,
                },
                commit=True,
            )
            return (
                {
                    "state": "liveness_failed",
                    "reason": "timeout",
                    "challenge_type": challenge.challenge_type,
                    "detail": "Liveness challenge timed out.",
                },
                200,
                {},
            )

        if challenge_nonce is not None and challenge_nonce.strip() != challenge.nonce:
            state.clear_challenge()
            state_store.set(state_key, state, ttl_seconds=state_ttl)
            record_audit(
                actor=f"kiosk:{kiosk.name}",
                action="liveness.failed",
                target=f"user:{challenge.user_id}",
                ip=ip,
                details={
                    "reason": "invalid_nonce",
                    "challenge_type": challenge.challenge_type,
                },
                commit=True,
            )
            return (
                {
                    "state": "liveness_failed",
                    "reason": "invalid_nonce",
                    "challenge_type": challenge.challenge_type,
                    "detail": "Challenge nonce mismatch.",
                },
                200,
                {},
            )

        if len(valid_detections) == 0:
            state_store.set(state_key, state, ttl_seconds=state_ttl)
            _commit_if_dirty()
            remaining = max(0.0, (challenge.deadline - now).total_seconds())
            return (
                {
                    "state": "challenge",
                    "challenge": {
                        "type": challenge.challenge_type,
                        "nonce": challenge.nonce,
                        "deadline": challenge.deadline.isoformat(),
                        "expires_in_seconds": round(remaining, 2),
                    },
                    "user": {"id": challenge.user_id},
                },
                200,
                {},
            )

        if len(valid_detections) > 1:
            state_store.set(state_key, state, ttl_seconds=state_ttl)
            _commit_if_dirty()
            return (
                {
                    "state": "multiple_faces",
                    "faces_detected": len(valid_detections),
                    "reason": "Only one person may appear during liveness verification.",
                    "bbox": _normalize_bbox(valid_detections[0].bbox, frame_w, frame_h),
                },
                200,
                {},
            )

        primary = valid_detections[0]
        primary_bbox = _normalize_bbox(primary.bbox, frame_w, frame_h)
        liveness_threshold = float(current_app.config.get("LIVENESS_MATCH_THRESHOLD", 0.40))
        match_res: MatchResult = gallery.match(
            primary.embedding,
            threshold=liveness_threshold,
            margin=match_margin,
        )
        if match_res.matched_user is None or match_res.matched_user.id != challenge.user_id:
            state.clear_challenge()
            state_store.set(state_key, state, ttl_seconds=state_ttl)
            record_audit(
                actor=f"kiosk:{kiosk.name}",
                action="liveness.failed",
                target=f"user:{challenge.user_id}",
                ip=ip,
                details={
                    "reason": "identity_mismatch",
                    "challenge_type": challenge.challenge_type,
                    "matched_user_id": match_res.matched_user.id if match_res.matched_user else None,
                },
                commit=True,
            )
            return (
                {
                    "state": "liveness_failed",
                    "reason": "identity_mismatch",
                    "challenge_type": challenge.challenge_type,
                    "detail": "Face no longer matches the challenged user.",
                    "bbox": primary_bbox,
                },
                200,
                {},
            )

        verdict, fail_reason = _evaluate_challenge(challenge=challenge, detection=primary)
        if verdict == "failed":
            state.clear_challenge()
            state_store.set(state_key, state, ttl_seconds=state_ttl)
            record_audit(
                actor=f"kiosk:{kiosk.name}",
                action="liveness.failed",
                target=f"user:{challenge.user_id}",
                ip=ip,
                details={
                    "reason": fail_reason,
                    "challenge_type": challenge.challenge_type,
                    "nonce": challenge.nonce,
                },
                commit=True,
            )
            return (
                {
                    "state": "liveness_failed",
                    "reason": fail_reason,
                    "challenge_type": challenge.challenge_type,
                    "detail": "Liveness challenge failed.",
                    "bbox": primary_bbox,
                },
                200,
                {},
            )

        if verdict == "pending":
            state_store.set(state_key, state, ttl_seconds=state_ttl)
            _commit_if_dirty()
            remaining = max(0.0, (challenge.deadline - now).total_seconds())
            return (
                {
                    "state": "challenge",
                    "challenge": {
                        "type": challenge.challenge_type,
                        "nonce": challenge.nonce,
                        "deadline": challenge.deadline.isoformat(),
                        "expires_in_seconds": round(remaining, 2),
                    },
                    "user": _user_dict(match_res.matched_user),
                    "bbox": primary_bbox,
                },
                200,
                {},
            )

        # Liveness passed!
        matched_user = match_res.matched_user
        state.clear_challenge()
        state_store.set(state_key, state, ttl_seconds=state_ttl)
        record_audit(
            actor=f"kiosk:{kiosk.name}",
            action="liveness.passed",
            target=f"user:{matched_user.id}",
            ip=ip,
            details={
                "challenge_type": challenge.challenge_type,
                "nonce": challenge.nonce,
            },
        )
        attendance_payload = process_verified_attendance(
            user_id=matched_user.id,
            kiosk_name=kiosk.name,
            timestamp=now,
            ip=ip,
        )
        attendance_payload["user"] = _user_dict(matched_user)
        attendance_payload["name"] = matched_user.name
        attendance_payload["score"] = round(match_res.best_score, 4)
        attendance_payload["bbox"] = primary_bbox
        return attendance_payload, 200, {}

    # --- Scanning & temporal confirmation branch ---
    if len(valid_detections) == 0:
        state.reset_streak()
        state_store.set(state_key, state, ttl_seconds=state_ttl)
        _commit_if_dirty()
        return {"state": "no_face", "faces_detected": 0}, 200, {}

    reject_multi = bool(current_app.config.get("RECOGNIZE_REJECT_MULTIPLE_FACES", False))
    if len(valid_detections) > 1 and reject_multi:
        state.reset_streak()
        state_store.set(state_key, state, ttl_seconds=state_ttl)
        _commit_if_dirty()
        return (
            {
                "state": "multiple_faces",
                "faces_detected": len(valid_detections),
                "reason": "Multiple faces detected in frame.",
                "bbox": _normalize_bbox(valid_detections[0].bbox, frame_w, frame_h),
            },
            200,
            {},
        )

    primary = valid_detections[0]
    primary_bbox = _normalize_bbox(primary.bbox, frame_w, frame_h)
    match_res = gallery.match(
        primary.embedding,
        threshold=match_threshold,
        margin=match_margin,
    )

    if match_res.matched_user is None:
        state.reset_streak()
        state_store.set(state_key, state, ttl_seconds=state_ttl)
        _record_unknown_event(
            kiosk_id=kiosk.id,
            best_score=match_res.best_score,
            now=now,
        )
        return (
            {
                "state": "unknown",
                "best_score": round(match_res.best_score, 4),
                "reason": match_res.reason,
                "alert": "Unregistered face detected.",
                "multiple_faces": len(valid_detections) > 1,
                "bbox": primary_bbox,
            },
            200,
            {},
        )

    matched_user = match_res.matched_user
    streak_required = int(current_app.config.get("STREAK_REQUIRED", 3))
    streak_window = float(current_app.config.get("STREAK_WINDOW_SECONDS", 5.0))

    within_window = (
        state.matched_user_id == matched_user.id
        and state.streak_started_at is not None
        and (now - state.streak_started_at).total_seconds() <= streak_window
    )
    if within_window:
        state.streak += 1
    else:
        state.matched_user_id = matched_user.id
        state.streak = 1
        state.streak_started_at = now

    if state.streak < streak_required:
        state_store.set(state_key, state, ttl_seconds=state_ttl)
        _commit_if_dirty()
        return (
            {
                "state": "scanning",
                "streak": state.streak,
                "required": streak_required,
                "progress": f"{state.streak}/{streak_required}",
                "user": _user_dict(matched_user),
                "score": round(match_res.best_score, 4),
                "multiple_faces": len(valid_detections) > 1,
                "bbox": primary_bbox,
            },
            200,
            {},
        )

    # Streak confirmed -> issue random liveness challenge with nonce
    liveness_timeout = float(current_app.config.get("LIVENESS_TIMEOUT_SECONDS", 6.0))
    eligible = _eligible_challenges(primary)
    challenge_type = secrets.choice(eligible)
    nonce = secrets.token_urlsafe(16)
    deadline = now + timedelta(seconds=liveness_timeout)
    baseline_pose = _extract_pose_scores(primary)

    state.challenge = LivenessChallenge(
        challenge_type=challenge_type,
        nonce=nonce,
        user_id=matched_user.id,
        issued_at=now,
        deadline=deadline,
        baseline_yaw=baseline_pose.yaw_score if baseline_pose else None,
        baseline_pitch=baseline_pose.pitch_score if baseline_pose else None,
        baseline_ear=primary.ear,
    )
    state_store.set(state_key, state, ttl_seconds=state_ttl)
    record_audit(
        actor=f"kiosk:{kiosk.name}",
        action="liveness.issued",
        target=f"user:{matched_user.id}",
        ip=ip,
        details={"challenge_type": challenge_type, "nonce": nonce},
        commit=True,
    )
    return (
        {
            "state": "challenge",
            "challenge": {
                "type": challenge_type,
                "nonce": nonce,
                "deadline": deadline.isoformat(),
                "expires_in_seconds": liveness_timeout,
            },
            "user": _user_dict(matched_user),
            "score": round(match_res.best_score, 4),
            "bbox": primary_bbox,
        },
        200,
        {},
    )
