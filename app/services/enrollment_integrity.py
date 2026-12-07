"""Enrollment consistency checks and per-user integrity cache."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from flask import Flask, current_app, has_app_context

from app.extensions import db
from app.models.face_encoding import FaceEncoding
from app.models.user import User
from app.services.encryption import decrypt_embedding
from app.services.recognizer import l2_normalize


@dataclass(frozen=True, slots=True)
class EnrollmentIntegrityStatus:
    """Pairwise consistency status for a user's stored face encodings."""

    user_id: int
    pose_count: int
    min_similarity: float | None
    is_mixed: bool
    status: str  # "OK" | "MIXED"


@dataclass(frozen=True, slots=True)
class UserEnrollmentCheck:
    """User metadata paired with computed enrollment integrity status (no biometric data)."""

    user_id: int
    name: str
    employee_id: str
    active: bool
    pose_count: int
    min_similarity: float | None
    is_mixed: bool
    status: str


def same_person_threshold(app: Flask | None = None) -> float:
    """Return configured SAME_PERSON_THRESHOLD (default 0.40)."""
    if app is not None:
        return float(app.config.get("SAME_PERSON_THRESHOLD", 0.40))
    if has_app_context():
        return float(current_app.config.get("SAME_PERSON_THRESHOLD", 0.40))
    return 0.40


def compute_min_pairwise_similarity(embeddings: Sequence[np.ndarray]) -> float | None:
    """Compute minimum cosine similarity across all distinct pairs of embeddings."""
    if len(embeddings) < 2:
        return None
    normalized = [l2_normalize(np.asarray(vec, dtype=np.float32)) for vec in embeddings]
    matrix = np.vstack(normalized).astype(np.float32)
    sim_matrix = matrix @ matrix.T
    triu_i, triu_j = np.triu_indices(len(normalized), k=1)
    return float(np.min(sim_matrix[triu_i, triu_j]))


def evaluate_embeddings_consistency(
    user_id: int,
    embeddings: Sequence[np.ndarray],
    *,
    threshold: float,
) -> EnrollmentIntegrityStatus:
    """Evaluate whether a user's stored embeddings belong to one person."""
    min_sim = compute_min_pairwise_similarity(embeddings)
    is_mixed = min_sim is not None and min_sim < threshold
    return EnrollmentIntegrityStatus(
        user_id=user_id,
        pose_count=len(embeddings),
        min_similarity=min_sim,
        is_mixed=is_mixed,
        status="MIXED" if is_mixed else "OK",
    )


class EnrollmentIntegrityCache:
    """On-demand, thread-safe per-user cache of enrollment consistency checks."""

    _MAX_ENTRIES = 10000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[int, tuple[tuple[int, ...], float, EnrollmentIntegrityStatus]] = {}

    def invalidate(self) -> None:
        """Clear all cached enrollment integrity entries."""
        with self._lock:
            self._entries.clear()

    def get_statuses_for_users(
        self,
        user_ids: Sequence[int],
        *,
        threshold: float | None = None,
    ) -> dict[int, EnrollmentIntegrityStatus]:
        """Compute or retrieve cached integrity statuses for the requested users."""
        unique_ids = sorted({int(uid) for uid in user_ids})
        if not unique_ids:
            return {}

        resolved_threshold = same_person_threshold() if threshold is None else float(threshold)
        id_rows = (
            db.session.query(FaceEncoding.user_id, FaceEncoding.id)
            .filter(FaceEncoding.user_id.in_(unique_ids))
            .order_by(FaceEncoding.id.asc())
            .all()
        )
        ids_by_user: dict[int, list[int]] = {uid: [] for uid in unique_ids}
        for uid, enc_id in id_rows:
            ids_by_user[int(uid)].append(int(enc_id))

        results: dict[int, EnrollmentIntegrityStatus] = {}
        stale_ids: list[int] = []

        with self._lock:
            for uid in unique_ids:
                enc_ids = tuple(ids_by_user[uid])
                if len(enc_ids) < 2:
                    results[uid] = EnrollmentIntegrityStatus(
                        user_id=uid,
                        pose_count=len(enc_ids),
                        min_similarity=None,
                        is_mixed=False,
                        status="OK",
                    )
                    continue
                cached = self._entries.get(uid)
                if cached is not None and cached[0] == enc_ids and cached[1] == resolved_threshold:
                    results[uid] = cached[2]
                else:
                    stale_ids.append(uid)

        if stale_ids:
            blob_rows = (
                db.session.query(FaceEncoding.user_id, FaceEncoding.encrypted_blob)
                .filter(FaceEncoding.user_id.in_(stale_ids))
                .order_by(FaceEncoding.id.asc())
                .all()
            )
            embs_by_user: dict[int, list[np.ndarray]] = {uid: [] for uid in stale_ids}
            for uid, blob in blob_rows:
                embs_by_user[int(uid)].append(l2_normalize(decrypt_embedding(blob)))

            computed: dict[int, tuple[tuple[int, ...], EnrollmentIntegrityStatus]] = {}
            for uid in stale_ids:
                status = evaluate_embeddings_consistency(
                    uid,
                    embs_by_user[uid],
                    threshold=resolved_threshold,
                )
                computed[uid] = (tuple(ids_by_user[uid]), status)
                results[uid] = status

            with self._lock:
                for uid, (enc_ids, status) in computed.items():
                    self._entries[uid] = (enc_ids, resolved_threshold, status)
                while len(self._entries) > self._MAX_ENTRIES:
                    self._entries.pop(next(iter(self._entries)), None)

        return results


def get_enrollment_integrity_cache(app: Flask | None = None) -> EnrollmentIntegrityCache:
    """Return the app-scoped EnrollmentIntegrityCache instance."""
    target_app = app or current_app
    cache = target_app.extensions.get("enrollment_integrity_cache")
    if cache is None:
        cache = EnrollmentIntegrityCache()
        target_app.extensions["enrollment_integrity_cache"] = cache
    return cache


def invalidate_enrollment_integrity_cache(app: Flask | None = None) -> None:
    """Invalidate the cached enrollment integrity checks if an app context is active."""
    if app is None and not has_app_context():
        return
    get_enrollment_integrity_cache(app).invalidate()


def check_all_user_enrollments(*, threshold: float | None = None) -> list[UserEnrollmentCheck]:
    """Evaluate all users directly from stored FaceEncodings without printing biometrics."""
    resolved_threshold = same_person_threshold() if threshold is None else float(threshold)
    users = User.query.order_by(User.id.asc()).all()
    if not users:
        return []

    user_ids = [user.id for user in users]
    rows = (
        db.session.query(FaceEncoding.user_id, FaceEncoding.encrypted_blob)
        .filter(FaceEncoding.user_id.in_(user_ids))
        .order_by(FaceEncoding.id.asc())
        .all()
    )
    blobs_by_user: dict[int, list[bytes]] = {uid: [] for uid in user_ids}
    for uid, blob in rows:
        blobs_by_user[int(uid)].append(blob)

    checks: list[UserEnrollmentCheck] = []
    for user in users:
        user_blobs = blobs_by_user[user.id]
        if len(user_blobs) < 2:
            status = EnrollmentIntegrityStatus(
                user_id=user.id,
                pose_count=len(user_blobs),
                min_similarity=None,
                is_mixed=False,
                status="OK",
            )
        else:
            embs = [l2_normalize(decrypt_embedding(blob)) for blob in user_blobs]
            status = evaluate_embeddings_consistency(
                user.id,
                embs,
                threshold=resolved_threshold,
            )
        checks.append(
            UserEnrollmentCheck(
                user_id=user.id,
                name=user.name,
                employee_id=user.employee_id,
                active=user.active,
                pose_count=status.pose_count,
                min_similarity=status.min_similarity,
                is_mixed=status.is_mixed,
                status=status.status,
            )
        )
    return checks
