"""Registration workflow, duplicate-face protection, and biometric data deletion services."""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from flask import Flask, current_app
from sqlalchemy.exc import IntegrityError

from app.consent import CONSENT_VERSION, validate_consent_payload
from app.extensions import db
from app.models.admin import Admin
from app.models.attendance import AttendanceRecord
from app.models.face_encoding import FaceEncoding
from app.models.registration_session import RegistrationSession
from app.models.user import User
from app.services.audit import record_audit
from app.services.encryption import decrypt_embedding, encrypt_embedding
from app.services.enrollment_integrity import same_person_threshold
from app.services.gallery import invalidate_embedding_cache
from app.services.pose_conventions import PoseScores
from app.services.quality import (
    VALID_POSES,
    evaluate_registration_frame,
    measure_pose,
)
from app.services.recognizer import decode_image_bytes, get_recognizer, l2_normalize
from app.services.security import verify_password
from app.timezone import now_karachi

VALID_DELETE_MODES = ("anonymize", "delete")
MAX_IDENTITY_MISMATCHES = 3


@dataclass(frozen=True, slots=True)
class AcceptedPose:
    """Single quality-verified pose embedding kept in memory until registration finishes."""

    pose: str
    embedding: np.ndarray


@dataclass(slots=True)
class PendingRegistrationSession:
    """Server-side ephemeral registration state discarded automatically on expiry or abandon."""

    session_id: str
    admin_id: int
    name: str
    employee_id: str
    consent_version: str
    consent_at: datetime
    created_at: datetime
    expires_at: datetime
    poses: list[AcceptedPose] = field(default_factory=list)
    front_embedding: np.ndarray | None = None
    baseline_pose: PoseScores | None = None
    accepted_pose_count: int = 0
    identity_mismatch_count: int = 0


class RegistrationSessionStore:
    """Persist session metadata and keep accepted embeddings in process memory only."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, PendingRegistrationSession] = {}
        self._preview_requests: dict[str, list[float]] = {}

    def _prune_expired_locked(self, now: datetime) -> None:
        expired_ids = [
            sid for sid, sess in self._sessions.items() if now >= sess.expires_at
        ]
        for sid in expired_ids:
            self._sessions.pop(sid, None)
            self._preview_requests.pop(sid, None)
        RegistrationSession.query.filter(RegistrationSession.expires_at <= now).delete(
            synchronize_session=False
        )

    def create(
        self,
        *,
        admin_id: int,
        name: str,
        employee_id: str,
        consent_version: str,
        ttl_seconds: int,
        now: datetime | None = None,
    ) -> PendingRegistrationSession:
        current = now or now_karachi()
        session_id = secrets.token_urlsafe(32)
        pending = PendingRegistrationSession(
            session_id=session_id,
            admin_id=admin_id,
            name=name,
            employee_id=employee_id,
            consent_version=consent_version,
            consent_at=current,
            created_at=current,
            expires_at=current + timedelta(seconds=ttl_seconds),
        )
        with self._lock:
            self._prune_expired_locked(current)
            self._sessions[session_id] = pending
            db.session.add(
                RegistrationSession(
                    id=session_id,
                    admin_id=admin_id,
                    payload=json.dumps(
                        {
                            "name": name,
                            "employee_id": employee_id,
                            "consent_version": consent_version,
                            "consent_at": current.isoformat(),
                        },
                        separators=(",", ":"),
                    ),
                    accepted_pose_count=0,
                    created_at=current,
                    expires_at=pending.expires_at,
                )
            )
            db.session.flush()
        return pending

    def get(
        self,
        session_id: str,
        now: datetime | None = None,
    ) -> tuple[str, PendingRegistrationSession | None]:
        """Return ('ok', session), ('not_found', None), or ('expired', None)."""
        current = now or now_karachi()
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                record = db.session.get(RegistrationSession, session_id)
                if record is None:
                    return "not_found", None
                if current >= record.expires_at:
                    db.session.delete(record)
                    db.session.flush()
                    return "expired", None
                values = json.loads(record.payload)
                baseline = (
                    PoseScores(record.baseline_yaw, record.baseline_pitch)
                    if record.baseline_yaw is not None and record.baseline_pitch is not None
                    else None
                )
                sess = PendingRegistrationSession(
                    session_id=record.id,
                    admin_id=record.admin_id,
                    name=values["name"],
                    employee_id=values["employee_id"],
                    consent_version=values["consent_version"],
                    consent_at=datetime.fromisoformat(values["consent_at"]),
                    created_at=record.created_at,
                    expires_at=record.expires_at,
                    baseline_pose=baseline,
                    accepted_pose_count=record.accepted_pose_count,
                )
                if sess.accepted_pose_count:
                    return "needs_recapture", sess
                self._sessions[session_id] = sess
            if current >= sess.expires_at:
                self._sessions.pop(session_id, None)
                self._preview_requests.pop(session_id, None)
                record = db.session.get(RegistrationSession, session_id)
                if record is not None:
                    db.session.delete(record)
                    db.session.flush()
                return "expired", None
            return "ok", sess

    def add_pose(
        self,
        session_id: str,
        pose: str,
        embedding: np.ndarray,
        baseline_pose: PoseScores | None = None,
    ) -> int:
        normalized = l2_normalize(embedding)
        with self._lock:
            sess = self._sessions[session_id]
            sess.poses.append(AcceptedPose(pose=pose, embedding=normalized))
            sess.accepted_pose_count += 1
            if pose == "front":
                if sess.front_embedding is None:
                    sess.front_embedding = normalized
                if sess.baseline_pose is None:
                    sess.baseline_pose = baseline_pose
            record = db.session.get(RegistrationSession, session_id)
            if record is None:
                raise RuntimeError("Registration session metadata is missing.")
            record.accepted_pose_count = sess.accepted_pose_count
            if sess.baseline_pose is not None:
                record.baseline_yaw = sess.baseline_pose.yaw_score
                record.baseline_pitch = sess.baseline_pose.pitch_score
            db.session.flush()
            return sess.accepted_pose_count

    def record_identity_mismatch(self, session_id: str) -> int:
        """Increment and return the identity-mismatch rejection count for a session."""
        with self._lock:
            sess = self._sessions[session_id]
            sess.identity_mismatch_count += 1
            return sess.identity_mismatch_count

    def allow_pose_preview(
        self,
        session_id: str,
        *,
        max_requests: int,
        window_seconds: float,
    ) -> bool:
        """Bound transient preview work per active session using a monotonic clock."""
        now = time.monotonic()
        with self._lock:
            requests = self._preview_requests.setdefault(session_id, [])
            requests[:] = [stamp for stamp in requests if now - stamp < window_seconds]
            if len(requests) >= max_requests:
                return False
            requests.append(now)
            return True

    def pop(self, session_id: str) -> PendingRegistrationSession | None:
        with self._lock:
            self._preview_requests.pop(session_id, None)
            pending = self._sessions.pop(session_id, None)
            record = db.session.get(RegistrationSession, session_id)
            if record is not None:
                db.session.delete(record)
                db.session.flush()
            return pending


def get_registration_store(app: Flask | None = None) -> RegistrationSessionStore:
    """Return the app-scoped RegistrationSessionStore."""
    target_app = app or current_app
    store = target_app.extensions.get("registration_sessions")
    if store is None:
        store = RegistrationSessionStore()
        target_app.extensions["registration_sessions"] = store
    return store


@dataclass(slots=True)
class ServiceResponse:
    """Structured outcome returned by registration and data-rights operations."""

    payload: dict[str, Any]
    status_code: int


def start_registration(
    *,
    name: Any,
    employee_id: Any,
    consent: Any,
    consent_version: Any,
    admin: Admin,
    ip: str | None = None,
    strict_consent_bool: bool = False,
) -> ServiceResponse:
    """Validate consent and user identity, then create an expiring registration session."""
    actor = f"admin:{admin.username}"
    clean_name = name.strip() if isinstance(name, str) else ""
    clean_emp_id = employee_id.strip() if isinstance(employee_id, str) else ""

    if not clean_name or len(clean_name) > 150:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{clean_emp_id or 'unknown'}",
            ip=ip,
            details={"stage": "start", "reason": "invalid_name"},
            commit=True,
        )
        return ServiceResponse(
            {"error": "A valid name (1-150 characters) is required."},
            400,
        )

    if not clean_emp_id or len(clean_emp_id) > 64:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target="employee:unknown",
            ip=ip,
            details={"stage": "start", "reason": "invalid_employee_id"},
            commit=True,
        )
        return ServiceResponse(
            {"error": "A valid employee_id (1-64 characters) is required."},
            400,
        )

    consent_ok, consent_err = validate_consent_payload(
        consent,
        consent_version,
        strict_bool=strict_consent_bool,
    )
    if not consent_ok:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{clean_emp_id}",
            ip=ip,
            details={
                "stage": "start",
                "reason": "invalid_consent",
                "provided_version": consent_version if isinstance(consent_version, str) else None,
            },
            commit=True,
        )
        return ServiceResponse({"error": consent_err}, 400)

    if User.query.filter_by(employee_id=clean_emp_id).first() is not None:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{clean_emp_id}",
            ip=ip,
            details={"stage": "start", "reason": "duplicate_employee_id"},
            commit=True,
        )
        return ServiceResponse(
            {"error": f"Employee ID {clean_emp_id!r} is already registered."},
            409,
        )

    ttl_seconds = int(current_app.config.get("REGISTRATION_SESSION_TTL_SECONDS", 600))
    min_poses = int(current_app.config.get("MIN_REGISTRATION_POSES", 5))
    store = get_registration_store()
    pending = store.create(
        admin_id=admin.id,
        name=clean_name,
        employee_id=clean_emp_id,
        consent_version=CONSENT_VERSION,
        ttl_seconds=ttl_seconds,
    )

    record_audit(
        actor=actor,
        action="registration.start",
        target=f"employee:{clean_emp_id}",
        ip=ip,
        details={
            "session_id": pending.session_id,
            "consent_version": pending.consent_version,
            "expires_at": pending.expires_at.isoformat(),
        },
        commit=True,
    )

    return ServiceResponse(
        {
            "session_id": pending.session_id,
            "employee_id": pending.employee_id,
            "name": pending.name,
            "consent_version": pending.consent_version,
            "consent_at": pending.consent_at.isoformat(),
            "expires_at": pending.expires_at.isoformat(),
            "min_poses": min_poses,
            "supported_poses": list(VALID_POSES),
        },
        201,
    )


def _resolve_pending_session(
    *,
    clean_sid: str,
    stage: str,
    admin: Admin,
    ip: str | None,
    pose: str | None = None,
) -> tuple[PendingRegistrationSession | None, ServiceResponse | None]:
    """Look up an active pending registration session and verify ownership and expiry."""
    actor = f"admin:{admin.username}"
    store = get_registration_store()
    status, pending = store.get(clean_sid)
    extra = {"pose": pose} if pose is not None else {}

    if status == "expired":
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"session:{clean_sid}",
            ip=ip,
            details={"stage": stage, "reason": "session_expired", **extra},
            commit=True,
        )
        return None, ServiceResponse({"error": "Registration session has expired."}, 410)

    if status == "not_found" or pending is None:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"session:{clean_sid}",
            ip=ip,
            details={"stage": stage, "reason": "session_not_found", **extra},
            commit=True,
        )
        return None, ServiceResponse({"error": "Registration session not found."}, 404)

    if pending.admin_id != admin.id:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={"stage": stage, "reason": "session_owner_mismatch", **extra},
            commit=True,
        )
        return None, ServiceResponse(
            {"error": "Registration session belongs to a different administrator."},
            403,
        )

    if status == "needs_recapture":
        return None, ServiceResponse(
            {
                "error": (
                    "This registration was interrupted by a server restart. Accepted face "
                    "samples are kept only in memory for privacy; restart registration and "
                    "capture all five poses again."
                ),
                "code": "registration_requires_recapture",
            },
            409,
        )

    return pending, None


def submit_registration_frame(
    *,
    session_id: str,
    pose: str,
    image_bytes: bytes,
    admin: Admin,
    ip: str | None = None,
) -> ServiceResponse:
    """Evaluate one transient frame for quality and requested head pose."""
    actor = f"admin:{admin.username}"
    clean_sid = (session_id or "").strip()
    clean_pose = (pose or "").strip().lower()

    if not clean_sid:
        return ServiceResponse({"error": "session_id is required."}, 400)

    pending, error_response = _resolve_pending_session(
        clean_sid=clean_sid,
        stage="frame",
        admin=admin,
        ip=ip,
        pose=clean_pose,
    )
    if error_response is not None or pending is None:
        return error_response  # type: ignore[return-value]

    store = get_registration_store()
    min_poses = int(current_app.config.get("MIN_REGISTRATION_POSES", 5))
    if len(pending.poses) >= min_poses:
        return ServiceResponse(
            {
                "error": "All required poses are already complete.",
                "code": "already_complete",
            },
            409,
        )

    if clean_pose not in VALID_POSES:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={"stage": "frame", "reason": "invalid_pose", "pose": clean_pose},
            commit=True,
        )
        return ServiceResponse(
            {"error": f"Invalid pose {pose!r}; expected one of {VALID_POSES}."},
            400,
        )

    captured_poses = {pose_entry.pose for pose_entry in pending.poses}
    if clean_pose in captured_poses:
        return ServiceResponse(
            {
                "error": f"The {clean_pose} pose has already been captured.",
                "code": "pose_already_captured",
            },
            409,
        )
    next_pose = next(
        (candidate for candidate in VALID_POSES if candidate not in captured_poses),
        None,
    )
    if clean_pose != next_pose:
        return ServiceResponse(
            {"error": f"Capture the {next_pose} pose next.", "code": "unexpected_pose"},
            409,
        )

    if not image_bytes:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={"stage": "frame", "reason": "empty_frame", "pose": clean_pose},
            commit=True,
        )
        return ServiceResponse({"error": "No image frame provided."}, 400)

    try:
        frame_bgr = decode_image_bytes(image_bytes)
    except ValueError as exc:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={"stage": "frame", "reason": "invalid_image", "pose": clean_pose},
            commit=True,
        )
        return ServiceResponse({"error": str(exc)}, 400)

    recognizer = get_recognizer()
    detections = recognizer.extract_embeddings(frame_bgr)
    quality = evaluate_registration_frame(
        frame_bgr,
        detections,
        clean_pose,
        baseline=pending.baseline_pose,
    )
    if not quality.accepted:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={
                "stage": "frame",
                "pose": clean_pose,
                "reason": quality.reason,
                "metrics": quality.metrics,
            },
            commit=True,
        )
        return ServiceResponse(
            {
                "status": "rejected",
                "accepted": False,
                "pose": clean_pose,
                "reason": quality.reason,
                "metrics": quality.metrics,
                "direction_detected": quality.direction_detected,
                "yaw_delta": quality.yaw_delta,
                "pitch_delta": quality.pitch_delta,
                "hint": quality.hint,
                "accepted_count": len(pending.poses),
                "min_poses": min_poses,
            },
            200,
        )

    candidate_emb = l2_normalize(detections[0].embedding)
    if clean_pose != "front":
        threshold = same_person_threshold()
        front_emb = pending.front_embedding
        if front_emb is None:
            front_pose = next((p for p in pending.poses if p.pose == "front"), None)
            front_emb = front_pose.embedding if front_pose is not None else None
        if front_emb is None:
            return ServiceResponse(
                {"error": "Capture the front pose first.", "code": "missing_front_pose"},
                409,
            )

        front_similarity = recognizer.compute_similarity(candidate_emb, front_emb)
        prior_similarities = [
            recognizer.compute_similarity(candidate_emb, prior.embedding)
            for prior in pending.poses
        ]
        avg_similarity = (
            sum(prior_similarities) / len(prior_similarities)
            if prior_similarities
            else front_similarity
        )
        if front_similarity < threshold or avg_similarity < threshold:
            mismatch_count = store.record_identity_mismatch(clean_sid)
            if mismatch_count >= MAX_IDENTITY_MISMATCHES:
                employee_id = pending.employee_id
                accepted_count = len(pending.poses)
                store.pop(clean_sid)
                record_audit(
                    actor=actor,
                    action="registration.rejected_identity_mismatch",
                    target=f"employee:{employee_id}",
                    ip=ip,
                    details={
                        "stage": "frame",
                        "pose": clean_pose,
                        "reason": "identity_mismatch_limit_reached",
                        "mismatch_count": mismatch_count,
                        "front_similarity": round(front_similarity, 4),
                        "average_similarity": round(avg_similarity, 4),
                    },
                    commit=True,
                )
                cancel_message = (
                    "Registration was cancelled after 3 face mismatches. "
                    "Please start over with one person in front of the camera."
                )
                return ServiceResponse(
                    {
                        "status": "cancelled",
                        "accepted": False,
                        "session_cancelled": True,
                        "code": "identity_mismatch_cancelled",
                        "pose": clean_pose,
                        "error": cancel_message,
                        "reason": cancel_message,
                        "accepted_count": accepted_count,
                        "min_poses": min_poses,
                        "mismatch_count": mismatch_count,
                        "max_mismatches": MAX_IDENTITY_MISMATCHES,
                    },
                    409,
                )

            record_audit(
                actor=actor,
                action="registration.rejected",
                target=f"employee:{pending.employee_id}",
                ip=ip,
                details={
                    "stage": "frame",
                    "pose": clean_pose,
                    "reason": "identity_mismatch",
                    "mismatch_count": mismatch_count,
                    "front_similarity": round(front_similarity, 4),
                    "average_similarity": round(avg_similarity, 4),
                },
                commit=True,
            )
            reject_message = (
                "This looks like a different person. "
                "Registration needs one person for all poses."
            )
            return ServiceResponse(
                {
                    "status": "rejected",
                    "accepted": False,
                    "code": "identity_mismatch",
                    "pose": clean_pose,
                    "reason": reject_message,
                    "hint": reject_message,
                    "metrics": quality.metrics,
                    "direction_detected": quality.direction_detected,
                    "yaw_delta": quality.yaw_delta,
                    "pitch_delta": quality.pitch_delta,
                    "accepted_count": len(pending.poses),
                    "min_poses": min_poses,
                    "mismatch_count": mismatch_count,
                    "max_mismatches": MAX_IDENTITY_MISMATCHES,
                },
                200,
            )

    baseline_pose = measure_pose(detections[0]) if clean_pose == "front" else None
    accepted_count = store.add_pose(
        clean_sid,
        clean_pose,
        candidate_emb,
        baseline_pose=baseline_pose,
    )
    return ServiceResponse(
        {
            "status": "accepted",
            "accepted": True,
            "pose": clean_pose,
            "reason": None,
            "metrics": quality.metrics,
            "direction_detected": quality.direction_detected,
            "yaw_delta": quality.yaw_delta,
            "pitch_delta": quality.pitch_delta,
            "hint": quality.hint,
            "accepted_count": accepted_count,
            "min_poses": min_poses,
            "poses_captured": [p.pose for p in pending.poses],
        },
        200,
    )


def preview_registration_pose(
    *,
    session_id: str,
    pose: str,
    image_bytes: bytes,
    admin: Admin,
) -> ServiceResponse:
    """Evaluate transient pose feedback without embeddings, persistence, or audit events."""
    clean_sid = (session_id or "").strip()
    clean_pose = (pose or "").strip().lower()
    if not clean_sid:
        return ServiceResponse({"error": "session_id is required."}, 400)
    if clean_pose not in VALID_POSES:
        return ServiceResponse(
            {"error": f"Invalid pose {pose!r}; expected one of {VALID_POSES}."},
            400,
        )

    store = get_registration_store()
    status, pending = store.get(clean_sid)
    if status == "expired":
        return ServiceResponse({"error": "Registration session has expired."}, 410)
    if status != "ok" or pending is None:
        return ServiceResponse({"error": "Registration session not found."}, 404)
    if pending.admin_id != admin.id:
        return ServiceResponse(
            {"error": "Registration session belongs to a different administrator."},
            403,
        )

    max_requests = int(current_app.config.get("POSE_PREVIEW_MAX_REQUESTS", 5))
    window_seconds = float(current_app.config.get("POSE_PREVIEW_WINDOW_SECONDS", 1.0))
    if not store.allow_pose_preview(
        clean_sid,
        max_requests=max_requests,
        window_seconds=window_seconds,
    ):
        return ServiceResponse(
            {"error": "Pose preview is being requested too quickly."},
            429,
        )
    if not image_bytes:
        return ServiceResponse({"error": "No image frame provided."}, 400)
    max_bytes = int(current_app.config.get("REGISTRATION_MAX_FRAME_BYTES", 2 * 1024 * 1024))
    if len(image_bytes) > max_bytes:
        return ServiceResponse({"error": "Image frame is too large."}, 413)

    try:
        frame_bgr = decode_image_bytes(image_bytes)
    except ValueError as exc:
        return ServiceResponse({"error": str(exc)}, 400)

    recognizer = get_recognizer()
    detections = recognizer.extract_pose_detections(frame_bgr)
    quality = evaluate_registration_frame(
        frame_bgr,
        detections,
        clean_pose,
        baseline=pending.baseline_pose,
    )
    payload: dict[str, Any] = {
        "face_found": bool(detections),
        "direction_detected": quality.direction_detected,
        "target_direction": quality.pose,
        "yaw_delta": quality.yaw_delta,
        "pitch_delta": quality.pitch_delta,
        "in_target": bool(quality.accepted),
        "hint": quality.hint,
    }
    if current_app.debug:
        landmark_values: dict[str, float | None] = {
            "nose_x": None,
            "left_eye_x": None,
            "right_eye_x": None,
            "nose_y": None,
            "eye_line_y": None,
            "mouth_y": None,
        }
        if detections and detections[0].landmarks is not None:
            left_eye, right_eye, nose, mouth_left, mouth_right = detections[0].landmarks
            landmark_values = {
                "nose_x": round(float(nose[0]), 2),
                "left_eye_x": round(float(left_eye[0]), 2),
                "right_eye_x": round(float(right_eye[0]), 2),
                "nose_y": round(float(nose[1]), 2),
                "eye_line_y": round(float((left_eye[1] + right_eye[1]) / 2.0), 2),
                "mouth_y": round(float((mouth_left[1] + mouth_right[1]) / 2.0), 2),
            }
        payload["debug_metrics"] = {
            **landmark_values,
            "yaw_score": quality.yaw_score,
            "pitch_score": quality.pitch_score,
            "yaw_delta": quality.yaw_delta,
            "pitch_delta": quality.pitch_delta,
            "direction_detected": quality.direction_detected,
        }
    return ServiceResponse(payload, 200)


def _find_duplicate_face(
    poses: list[AcceptedPose],
    threshold: float,
) -> tuple[User, float] | None:
    """Compare all candidate embeddings against all stored encrypted face encodings."""
    recognizer = get_recognizer()
    rows = (
        db.session.query(FaceEncoding.encrypted_blob, User)
        .join(User, FaceEncoding.user_id == User.id)
        .all()
    )
    if not rows:
        return None

    existing_gallery: list[tuple[User, np.ndarray]] = [
        (user, decrypt_embedding(blob)) for blob, user in rows
    ]

    best_user: User | None = None
    best_similarity = -1.0

    for pose_entry in poses:
        for existing_user, existing_emb in existing_gallery:
            similarity = recognizer.compute_similarity(pose_entry.embedding, existing_emb)
            if similarity >= threshold and similarity > best_similarity:
                best_similarity = similarity
                best_user = existing_user

    if best_user is not None:
        return best_user, best_similarity
    return None


def _verify_session_identity_consistency(
    *,
    pending: PendingRegistrationSession,
    actor: str,
    ip: str | None,
) -> ServiceResponse | None:
    """Re-verify every accepted pose embedding matches the front embedding before saving."""
    threshold = same_person_threshold()
    front_entry = next((p for p in pending.poses if p.pose == "front"), None)
    if front_entry is None:
        record_audit(
            actor=actor,
            action="registration.rejected_identity_mismatch",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={"stage": "finish", "reason": "missing_front_pose"},
            commit=True,
        )
        return ServiceResponse(
            {
                "error": (
                    "Face samples in this registration session do not match the same person. "
                    "Please restart registration."
                ),
                "code": "identity_mismatch",
            },
            422,
        )

    recognizer = get_recognizer()
    reference_emb = pending.front_embedding if pending.front_embedding is not None else front_entry.embedding
    for pose_entry in pending.poses:
        sim_to_front = recognizer.compute_similarity(pose_entry.embedding, front_entry.embedding)
        sim_to_ref = recognizer.compute_similarity(pose_entry.embedding, reference_emb)
        if sim_to_front < threshold or sim_to_ref < threshold:
            record_audit(
                actor=actor,
                action="registration.rejected_identity_mismatch",
                target=f"employee:{pending.employee_id}",
                ip=ip,
                details={
                    "stage": "finish",
                    "reason": "identity_mismatch",
                    "pose": pose_entry.pose,
                    "similarity": round(min(sim_to_front, sim_to_ref), 4),
                },
                commit=True,
            )
            return ServiceResponse(
                {
                    "error": (
                        "Face samples in this registration session do not match the same person. "
                        "Please restart registration."
                    ),
                    "code": "identity_mismatch",
                },
                422,
            )
    return None


def finish_registration(
    *,
    session_id: str,
    admin: Admin,
    ip: str | None = None,
) -> ServiceResponse:
    """Finalize registration: validate pose count & duplicate face, then persist atomically."""
    actor = f"admin:{admin.username}"
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return ServiceResponse({"error": "session_id is required."}, 400)

    pending, error_response = _resolve_pending_session(
        clean_sid=clean_sid,
        stage="finish",
        admin=admin,
        ip=ip,
    )
    if error_response is not None or pending is None:
        return error_response  # type: ignore[return-value]

    store = get_registration_store()

    if pending.consent_version != CONSENT_VERSION:
        return ServiceResponse(
            {
                "error": (
                    "Consent version has changed. Please restart registration and accept "
                    f"the current version ({CONSENT_VERSION})."
                )
            },
            400,
        )

    min_poses = int(current_app.config.get("MIN_REGISTRATION_POSES", 5))
    if pending.accepted_pose_count > len(pending.poses):
        return ServiceResponse(
            {
                "error": (
                    "Accepted face samples are not available in this server worker. "
                    "Restart registration and capture all required poses again."
                ),
                "code": "registration_requires_recapture",
            },
            409,
        )
    if len(pending.poses) < min_poses:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={
                "stage": "finish",
                "reason": "insufficient_poses",
                "accepted_count": len(pending.poses),
                "min_poses": min_poses,
            },
            commit=True,
        )
        return ServiceResponse(
            {
                "error": (
                    f"At least {min_poses} accepted poses are required to complete "
                    f"registration (got {len(pending.poses)})."
                ),
                "accepted_count": len(pending.poses),
                "min_poses": min_poses,
            },
            400,
        )

    consistency_error = _verify_session_identity_consistency(
        pending=pending,
        actor=actor,
        ip=ip,
    )
    if consistency_error is not None:
        return consistency_error

    duplicate_threshold = float(current_app.config.get("DUPLICATE_THRESHOLD", 0.50))
    dup_match = _find_duplicate_face(pending.poses, duplicate_threshold)
    if dup_match is not None:
        matched_user, similarity = dup_match
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={
                "stage": "finish",
                "reason": "duplicate_face",
                "matched_user_id": matched_user.id,
                "similarity": round(similarity, 4),
            },
            commit=True,
        )
        return ServiceResponse(
            {
                "error": (
                    f"Face already belongs to existing user '{matched_user.name}' "
                    f"(employee_id={matched_user.employee_id})."
                ),
                "matched_user": {
                    "id": matched_user.id,
                    "name": matched_user.name,
                    "employee_id": matched_user.employee_id,
                },
                "similarity": round(similarity, 4),
            },
            409,
        )

    if User.query.filter_by(employee_id=pending.employee_id).first() is not None:
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={"stage": "finish", "reason": "duplicate_employee_id"},
            commit=True,
        )
        return ServiceResponse(
            {"error": f"Employee ID {pending.employee_id!r} is already registered."},
            409,
        )

    user = User(
        name=pending.name,
        employee_id=pending.employee_id,
        consent_version=pending.consent_version,
        consent_at=pending.consent_at,
        active=True,
    )
    db.session.add(user)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        record_audit(
            actor=actor,
            action="registration.rejected",
            target=f"employee:{pending.employee_id}",
            ip=ip,
            details={"stage": "finish", "reason": "duplicate_employee_id_race"},
            commit=True,
        )
        return ServiceResponse(
            {"error": f"Employee ID {pending.employee_id!r} is already registered."},
            409,
        )

    # Persist one encrypted FaceEncoding per accepted pose (no averaging).
    for pose_entry in pending.poses:
        db.session.add(
            FaceEncoding(
                user_id=user.id,
                encrypted_blob=encrypt_embedding(pose_entry.embedding),
            )
        )

    record_audit(
        actor=actor,
        action="registration.finish",
        target=f"user:{user.id}",
        ip=ip,
        details={
            "employee_id": user.employee_id,
            "consent_version": user.consent_version,
            "encodings_count": len(pending.poses),
            "poses": [p.pose for p in pending.poses],
        },
    )
    store.pop(clean_sid)
    db.session.commit()
    invalidate_embedding_cache()

    return ServiceResponse(
        {
            "status": "registered",
            "user": {
                "id": user.id,
                "name": user.name,
                "employee_id": user.employee_id,
                "consent_version": user.consent_version,
                "consent_at": user.consent_at.isoformat() if user.consent_at else None,
                "active": user.active,
            },
            "encodings_count": len(pending.poses),
        },
        201,
    )


def delete_user_biometric_data(
    *,
    user_id: int,
    password: str,
    admin: Admin,
    ip: str | None = None,
) -> ServiceResponse:
    """Hard-delete a user's face encodings and anonymize or delete the user record."""
    actor = f"admin:{admin.username}"
    if not isinstance(password, str) or not password:
        record_audit(
            actor=actor,
            action="user.data_deletion_rejected",
            target=f"user:{user_id}",
            ip=ip,
            details={"reason": "missing_password"},
            commit=True,
        )
        return ServiceResponse({"error": "Administrator password re-entry is required."}, 400)

    if not verify_password(admin.password_hash, password):
        record_audit(
            actor=actor,
            action="user.data_deletion_rejected",
            target=f"user:{user_id}",
            ip=ip,
            details={"reason": "invalid_password"},
            commit=True,
        )
        return ServiceResponse({"error": "Invalid administrator password."}, 403)

    user = db.session.get(User, user_id)
    if user is None:
        record_audit(
            actor=actor,
            action="user.data_deletion_rejected",
            target=f"user:{user_id}",
            ip=ip,
            details={"reason": "user_not_found"},
            commit=True,
        )
        return ServiceResponse({"error": "User not found."}, 404)

    mode = str(current_app.config.get("USER_DATA_DELETE_MODE", "anonymize")).strip().lower()
    if mode not in VALID_DELETE_MODES:
        raise ValueError(f"Unsupported USER_DATA_DELETE_MODE: {mode!r}")

    encodings_deleted = FaceEncoding.query.filter_by(user_id=user.id).delete(
        synchronize_session=False
    )
    attendance_retained = AttendanceRecord.query.filter_by(user_id=user.id).count()

    if mode == "anonymize":
        user.name = f"Deleted User {user.id}"
        user.employee_id = f"ANON-{user.id}-{secrets.token_hex(4)}"
        user.consent_version = None
        user.consent_at = None
        user.active = False
    else:
        # Unlink attendance history before deleting the user record.
        AttendanceRecord.query.filter_by(user_id=user.id).update(
            {"user_id": None},
            synchronize_session=False,
        )
        db.session.delete(user)

    record_audit(
        actor=actor,
        action="user.data_deleted",
        target=f"user:{user_id}",
        ip=ip,
        details={
            "mode": mode,
            "encodings_deleted": encodings_deleted,
            "attendance_records_retained": attendance_retained,
        },
    )
    db.session.commit()
    invalidate_embedding_cache()

    return ServiceResponse(
        {
            "status": "deleted",
            "mode": mode,
            "user_id": user_id,
            "encodings_deleted": encodings_deleted,
            "attendance_records_retained": attendance_retained,
        },
        200,
    )
