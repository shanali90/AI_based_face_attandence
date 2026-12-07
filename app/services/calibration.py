"""Embedding distribution calibration report using stored encrypted vectors only."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from flask import Flask, current_app, has_app_context
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.extensions import db
from app.models.face_encoding import FaceEncoding
from app.models.user import User
from app.services.encryption import decrypt_embedding
from app.services.recognizer import l2_normalize


@dataclass(frozen=True, slots=True)
class SimilarityDistribution:
    """Aggregate summary statistics for a set of cosine similarities."""

    count: int
    minimum: float
    p05: float
    p50: float
    mean: float
    p95: float
    maximum: float


def _summarize(values: np.ndarray) -> SimilarityDistribution:
    return SimilarityDistribution(
        count=int(values.size),
        minimum=float(np.min(values)),
        p05=float(np.percentile(values, 5)),
        p50=float(np.percentile(values, 50)),
        mean=float(np.mean(values)),
        p95=float(np.percentile(values, 95)),
        maximum=float(np.max(values)),
    )


def _threshold_guidance(
    *,
    match_threshold: float,
    match_margin: float,
    same_person_threshold: float,
    min_genuine: float | None,
    max_impostor: float | None,
) -> list[str]:
    notes: list[str] = []
    if min_genuine is None or max_impostor is None:
        return notes

    gap = min_genuine - max_impostor
    if gap <= 0:
        notes.append(
            f"Overlap detected: min genuine ({min_genuine:.4f}) <= max impostor ({max_impostor:.4f}); inspect check-enrollments for mixed poses or extreme head angles."
        )
    else:
        notes.append(
            f"Separation gap (min genuine - max impostor): {gap:.4f} between {max_impostor:.4f} and {min_genuine:.4f}."
        )

    if match_threshold <= max_impostor:
        notes.append(
            f"WARNING: MATCH_THRESHOLD ({match_threshold:.2f}) <= max impostor ({max_impostor:.4f}); false accepts are more likely."
        )
    elif (match_threshold - max_impostor) < 0.05:
        notes.append(
            f"CAUTION: MATCH_THRESHOLD ({match_threshold:.2f}) is within 0.05 of max impostor ({max_impostor:.4f})."
        )
    elif match_threshold <= min_genuine:
        notes.append(
            f"MATCH_THRESHOLD ({match_threshold:.2f}) sits safely between max impostor ({max_impostor:.4f}) and min genuine ({min_genuine:.4f})."
        )
    else:
        notes.append(
            f"NOTE: MATCH_THRESHOLD ({match_threshold:.2f}) is above min genuine ({min_genuine:.4f}); extreme side/up/down poses may require steady frontal presentation while staying safe against impostors (margin above impostor max={match_threshold - max_impostor:.4f})."
        )

    if same_person_threshold <= max_impostor:
        notes.append(
            f"WARNING: SAME_PERSON_THRESHOLD ({same_person_threshold:.2f}) is at or below max impostor ({max_impostor:.4f})."
        )
    elif (same_person_threshold - max_impostor) < 0.05:
        notes.append(
            f"CAUTION: SAME_PERSON_THRESHOLD ({same_person_threshold:.2f}) is close to max impostor ({max_impostor:.4f})."
        )
    elif same_person_threshold <= min_genuine:
        notes.append(
            f"SAME_PERSON_THRESHOLD ({same_person_threshold:.2f}) sits safely between max impostor ({max_impostor:.4f}) and min genuine ({min_genuine:.4f})."
        )
    else:
        notes.append(
            f"WARNING: SAME_PERSON_THRESHOLD ({same_person_threshold:.2f}) exceeds min genuine ({min_genuine:.4f}); steep head turns could be rejected during registration."
        )

    if gap > 0:
        notes.append(
            f"MATCH_MARGIN ({match_margin:.2f}) separates best match from runner-up; current inter-class peak is {max_impostor:.4f}."
        )
    return notes


def build_calibration_report(app: Flask | None = None) -> dict[str, Any]:
    """Compute genuine/impostor similarity statistics directly from stored FaceEncodings."""
    target_app = app or (current_app if has_app_context() else None)
    match_threshold = float(
        target_app.config.get("MATCH_THRESHOLD", target_app.config.get("RECOGNITION_THRESHOLD", 0.45))
        if target_app is not None
        else 0.45
    )
    match_margin = float(target_app.config.get("MATCH_MARGIN", 0.08) if target_app is not None else 0.08)
    same_person_threshold = float(
        target_app.config.get("SAME_PERSON_THRESHOLD", 0.40) if target_app is not None else 0.40
    )

    try:
        rows = (
            db.session.query(FaceEncoding.user_id, FaceEncoding.encrypted_blob)
            .join(User, FaceEncoding.user_id == User.id)
            .order_by(FaceEncoding.user_id.asc(), FaceEncoding.id.asc())
            .all()
        )
    except (OperationalError, ProgrammingError):
        return {
            "status": "insufficient_data",
            "missing": [
                "Database tables are not initialized yet (no face_encodings table found)."
            ],
            "enrolled_users": 0,
            "users_with_two_or_more_poses": 0,
            "total_embeddings": 0,
            "genuine": None,
            "impostor": None,
            "gap": None,
            "match_threshold": match_threshold,
            "match_margin": match_margin,
            "same_person_threshold": same_person_threshold,
            "guidance": [],
        }

    embs_by_user: dict[int, list[np.ndarray]] = {}
    for user_id, encrypted_blob in rows:
        vec = l2_normalize(decrypt_embedding(encrypted_blob))
        embs_by_user.setdefault(int(user_id), []).append(vec)

    enrolled_users = len(embs_by_user)
    users_with_multi_poses = sum(1 for vecs in embs_by_user.values() if len(vecs) >= 2)
    total_embeddings = sum(len(vecs) for vecs in embs_by_user.values())

    missing: list[str] = []
    if enrolled_users < 2:
        missing.append(
            f"Need at least 2 enrolled users with face encodings for impostor comparison (currently {enrolled_users})."
        )
    if users_with_multi_poses < 1:
        missing.append(
            "Need at least 1 enrolled user with 2 or more poses for genuine intra-person comparison."
        )

    genuine_scores: list[np.ndarray] = []
    for vecs in embs_by_user.values():
        if len(vecs) < 2:
            continue
        mat = np.vstack(vecs).astype(np.float32)
        sim = mat @ mat.T
        triu_i, triu_j = np.triu_indices(len(vecs), k=1)
        genuine_scores.append(sim[triu_i, triu_j])

    genuine_arr = np.concatenate(genuine_scores) if genuine_scores else np.empty((0,), dtype=np.float32)

    all_vectors: list[np.ndarray] = []
    all_uids: list[int] = []
    for uid, vecs in embs_by_user.items():
        for vec in vecs:
            all_vectors.append(vec)
            all_uids.append(uid)

    impostor_arr = np.empty((0,), dtype=np.float32)
    if enrolled_users >= 2 and all_vectors:
        matrix = np.vstack(all_vectors).astype(np.float32)
        uid_arr = np.asarray(all_uids, dtype=np.int64)
        sim_all = matrix @ matrix.T
        diff_mask = np.triu(uid_arr[:, None] != uid_arr[None, :], k=1)
        impostor_arr = sim_all[diff_mask]

    genuine_stats = _summarize(genuine_arr) if genuine_arr.size else None
    impostor_stats = _summarize(impostor_arr) if impostor_arr.size else None
    min_genuine = genuine_stats.minimum if genuine_stats else None
    max_impostor = impostor_stats.maximum if impostor_stats else None
    gap = (min_genuine - max_impostor) if (min_genuine is not None and max_impostor is not None) else None

    guidance = _threshold_guidance(
        match_threshold=match_threshold,
        match_margin=match_margin,
        same_person_threshold=same_person_threshold,
        min_genuine=min_genuine,
        max_impostor=max_impostor,
    )

    return {
        "status": "ok" if not missing else "insufficient_data",
        "missing": missing,
        "enrolled_users": enrolled_users,
        "users_with_two_or_more_poses": users_with_multi_poses,
        "total_embeddings": total_embeddings,
        "genuine": genuine_stats,
        "impostor": impostor_stats,
        "gap": gap,
        "match_threshold": match_threshold,
        "match_margin": match_margin,
        "same_person_threshold": same_person_threshold,
        "guidance": guidance,
    }


def format_calibration_report(report: dict[str, Any]) -> str:
    """Format calibration statistics as plain text without writing disk files or biometrics."""
    lines = [
        "Presence Embedding Calibration Report",
        "=" * 64,
        f"Enrolled users with embeddings : {report['enrolled_users']}",
        f"Users with >= 2 poses          : {report['users_with_two_or_more_poses']}",
        f"Total stored embeddings        : {report['total_embeddings']}",
        "",
    ]
    if report["missing"]:
        lines.append("Missing data for complete calibration:")
        for item in report["missing"]:
            lines.append(f"  - {item}")
        lines.append("")

    genuine: SimilarityDistribution | None = report["genuine"]
    if genuine is not None:
        lines.extend(
            [
                f"Genuine pairs (same person)    : count={genuine.count}",
                f"  min={genuine.minimum:.4f} | p05={genuine.p05:.4f} | p50={genuine.p50:.4f} | mean={genuine.mean:.4f} | max={genuine.maximum:.4f}",
            ]
        )
    else:
        lines.append("Genuine pairs (same person)    : N/A (need >= 2 poses for at least one user)")

    impostor: SimilarityDistribution | None = report["impostor"]
    if impostor is not None:
        lines.extend(
            [
                f"Impostor pairs (diff people)   : count={impostor.count}",
                f"  min={impostor.minimum:.4f} | p50={impostor.p50:.4f} | mean={impostor.mean:.4f} | p95={impostor.p95:.4f} | max={impostor.maximum:.4f}",
            ]
        )
    else:
        lines.append("Impostor pairs (diff people)   : N/A (need >= 2 enrolled users)")

    lines.extend(
        [
            "",
            "Configured Thresholds",
            f"  MATCH_THRESHOLD       : {report['match_threshold']:.4f}",
            f"  MATCH_MARGIN          : {report['match_margin']:.4f}",
            f"  SAME_PERSON_THRESHOLD : {report['same_person_threshold']:.4f}",
            f"  Min genuine - Max imp : {report['gap']:.4f}" if report["gap"] is not None else "  Min genuine - Max imp : N/A",
        ]
    )
    if report["guidance"]:
        lines.append("")
        lines.append("Guidance")
        for note in report["guidance"]:
            lines.append(f"  - {note}")
    return "\n".join(lines)
