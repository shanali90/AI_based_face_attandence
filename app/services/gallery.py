"""In-memory embedding matrix cache with margin-based cosine matching."""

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
from app.services.enrollment_integrity import (
    compute_min_pairwise_similarity,
    invalidate_enrollment_integrity_cache,
    same_person_threshold,
)
from app.services.recognizer import l2_normalize


@dataclass(frozen=True, slots=True)
class CachedUserInfo:
    """Lightweight immutable user snapshot safe across SQLAlchemy session boundaries."""

    id: int
    name: str
    employee_id: str


@dataclass(frozen=True, slots=True)
class MatchResult:
    """Outcome of matching a probe embedding against the in-memory gallery matrix."""

    matched_user: CachedUserInfo | None
    best_score: float
    second_best_score: float | None
    margin: float
    reason: str


class EmbeddingGalleryCache:
    """Thread-safe in-memory matrix of normalized decrypted face embeddings."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._valid = False
        self._matrix: np.ndarray = np.empty((0, 0), dtype=np.float32)
        self._user_ids: np.ndarray = np.empty((0,), dtype=np.int64)
        self._users: dict[int, CachedUserInfo] = {}
        self.build_count: int = 0

    @property
    def is_valid(self) -> bool:
        with self._lock:
            return self._valid

    def invalidate(self) -> None:
        """Mark the cached matrix stale so it rebuilds on next lookup."""
        with self._lock:
            self._valid = False
            self._matrix = np.empty((0, 0), dtype=np.float32)
            self._user_ids = np.empty((0,), dtype=np.int64)
            self._users = {}

    def _rebuild_locked(self) -> None:
        rows = (
            db.session.query(FaceEncoding.user_id, FaceEncoding.encrypted_blob, User)
            .join(User, FaceEncoding.user_id == User.id)
            .filter(
                User.active.is_(True),
                User.consent_version.isnot(None),
                User.consent_at.isnot(None),
            )
            .all()
        )

        grouped_users: dict[int, User] = {}
        grouped_embs: dict[int, list[np.ndarray]] = {}
        for user_id, encrypted_blob, user in rows:
            uid = int(user_id)
            emb = l2_normalize(decrypt_embedding(encrypted_blob))
            if uid not in grouped_users:
                grouped_users[uid] = user
                grouped_embs[uid] = []
            grouped_embs[uid].append(emb)

        threshold = same_person_threshold()
        vectors: list[np.ndarray] = []
        uids: list[int] = []
        users: dict[int, CachedUserInfo] = {}

        for uid, user in grouped_users.items():
            user_vectors = grouped_embs[uid]
            min_sim = compute_min_pairwise_similarity(user_vectors)
            if min_sim is not None and min_sim < threshold:
                # Exclude MIXED enrollments from recognition until re-registered cleanly.
                continue
            for emb in user_vectors:
                vectors.append(emb)
                uids.append(uid)
            users[uid] = CachedUserInfo(
                id=int(user.id),
                name=user.name,
                employee_id=user.employee_id,
            )

        if vectors:
            self._matrix = np.vstack(vectors).astype(np.float32)
            self._user_ids = np.asarray(uids, dtype=np.int64)
        else:
            self._matrix = np.empty((0, 0), dtype=np.float32)
            self._user_ids = np.empty((0,), dtype=np.int64)

        self._users = users
        self._valid = True
        self.build_count += 1

    def _snapshot(self) -> tuple[np.ndarray, np.ndarray, dict[int, CachedUserInfo]]:
        with self._lock:
            if not self._valid:
                self._rebuild_locked()
            return self._matrix, self._user_ids, self._users

    def match(
        self,
        probe: Sequence[float] | np.ndarray,
        *,
        threshold: float,
        margin: float,
    ) -> MatchResult:
        """Match probe embedding using vectorized cosine similarity and margin rule."""
        matrix, user_ids, users = self._snapshot()
        if matrix.size == 0:
            return MatchResult(
                matched_user=None,
                best_score=0.0,
                second_best_score=None,
                margin=0.0,
                reason="empty_gallery",
            )

        norm_probe = l2_normalize(np.asarray(probe, dtype=np.float32))
        if norm_probe.shape[0] != matrix.shape[1]:
            raise ValueError(
                f"Probe dimension {norm_probe.shape[0]} does not match gallery {matrix.shape[1]}."
            )

        similarities = matrix @ norm_probe

        # Best similarity per distinct user
        best_per_user: dict[int, float] = {}
        for uid, score in zip(user_ids.tolist(), similarities.tolist(), strict=True):
            prev = best_per_user.get(uid)
            if prev is None or score > prev:
                best_per_user[uid] = float(score)

        ranked = sorted(best_per_user.items(), key=lambda item: item[1], reverse=True)
        best_uid, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) >= 2 else None
        computed_margin = (best_score - second_score) if second_score is not None else best_score

        if best_score < threshold:
            return MatchResult(
                matched_user=None,
                best_score=best_score,
                second_best_score=second_score,
                margin=computed_margin,
                reason="below_threshold",
            )

        if second_score is not None and computed_margin < margin:
            return MatchResult(
                matched_user=None,
                best_score=best_score,
                second_best_score=second_score,
                margin=computed_margin,
                reason="insufficient_margin",
            )

        return MatchResult(
            matched_user=users[best_uid],
            best_score=best_score,
            second_best_score=second_score,
            margin=computed_margin,
            reason="matched",
        )


def get_embedding_cache(app: Flask | None = None) -> EmbeddingGalleryCache:
    """Return the app-scoped EmbeddingGalleryCache instance."""
    target_app = app or current_app
    cache = target_app.extensions.get("embedding_gallery")
    if cache is None:
        cache = EmbeddingGalleryCache()
        target_app.extensions["embedding_gallery"] = cache
    return cache


def invalidate_embedding_cache(app: Flask | None = None) -> None:
    """Invalidate the cached embedding matrix if an app context is active or provided."""
    if app is None and not has_app_context():
        return
    get_embedding_cache(app).invalidate()
    invalidate_enrollment_integrity_cache(app)
