"""User-perspective pose scores from five landmarks in the raw camera frame."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from flask import current_app, has_app_context


@dataclass(frozen=True, slots=True)
class PoseScores:
    yaw_score: float
    pitch_score: float


@dataclass(frozen=True, slots=True)
class PoseClassification:
    direction_detected: str
    yaw_delta: float | None
    pitch_delta: float | None
    hint: str
    scores: PoseScores


def _config_float(key: str, default: float) -> float:
    return float(current_app.config.get(key, default)) if has_app_context() else default


def _config_sign(key: str) -> int:
    return int(current_app.config.get(key, 1)) if has_app_context() else 1


def pose_scores_from_landmarks(
    landmarks: np.ndarray,
) -> PoseScores:
    """Score pose from raw, unmirrored 5-point landmarks (x right, y down).

    Positive yaw is nose movement toward image-right; positive pitch is down.
    User direction signs are applied only in classify_pose, immediately before
    classification.
    """
    points = np.asarray(landmarks, dtype=np.float32)
    if points.shape != (5, 2):
        raise ValueError(f"Expected (5, 2) landmarks array, got {points.shape}.")

    left_eye, right_eye, nose, mouth_left, mouth_right = points
    eye_mid_x = float((left_eye[0] + right_eye[0]) / 2.0)
    eye_line_y = float((left_eye[1] + right_eye[1]) / 2.0)
    mouth_center_y = float((mouth_left[1] + mouth_right[1]) / 2.0)
    inter_eye_distance = max(float(np.linalg.norm(right_eye - left_eye)), 1e-5)
    eye_to_mouth_distance = max(mouth_center_y - eye_line_y, 1e-5)
    return PoseScores(
        yaw_score=(float(nose[0]) - eye_mid_x) / inter_eye_distance,
        pitch_score=(float(nose[1]) - eye_line_y) / eye_to_mouth_distance,
    )


def classify_pose(
    landmarks: np.ndarray,
    baseline: PoseScores | None,
) -> PoseClassification:
    """Classify raw landmarks against the accepted front-pose baseline."""
    scores = pose_scores_from_landmarks(landmarks)
    if baseline is None:
        direction = (
            "front"
            if abs(scores.yaw_score) <= _config_float("QUALITY_FRONT_MAX_YAW_SCORE", 0.15)
            else "none"
        )
        return PoseClassification(direction, None, None, _pose_hint(direction), scores)

    # Keep calibration signs at this single decision boundary.
    yaw_delta = (scores.yaw_score - baseline.yaw_score) * _config_sign("YAW_SIGN")
    pitch_delta = (scores.pitch_score - baseline.pitch_score) * _config_sign("PITCH_SIGN")
    yaw_min = _config_float("QUALITY_YAW_MIN", 0.20)
    pitch_min = _config_float("QUALITY_PITCH_MIN", 0.12)
    yaw_drift = _config_float("QUALITY_YAW_DRIFT_MAX", 0.12)
    pitch_drift = _config_float("QUALITY_PITCH_DRIFT_MAX", 0.072)
    yaw_max = _config_float("QUALITY_YAW_MAX_DELTA", 0.55)
    pitch_max = _config_float("QUALITY_PITCH_MAX_DELTA", 0.40)

    direction = "none"
    if abs(yaw_delta) <= yaw_max and abs(pitch_delta) <= pitch_max:
        if yaw_delta + 1e-8 >= yaw_min and abs(pitch_delta) <= pitch_drift:
            direction = "left"
        elif yaw_delta - 1e-8 <= -yaw_min and abs(pitch_delta) <= pitch_drift:
            direction = "right"
        elif pitch_delta - 1e-8 <= -pitch_min and abs(yaw_delta) <= yaw_drift:
            direction = "up"
        elif pitch_delta + 1e-8 >= pitch_min and abs(yaw_delta) <= yaw_drift:
            direction = "down"
        elif (
            abs(yaw_delta) <= _config_float("QUALITY_FRONT_DELTA_MAX", 0.03)
            and abs(pitch_delta) <= _config_float("QUALITY_FRONT_DELTA_MAX", 0.03)
        ):
            direction = "front"

    if abs(yaw_delta) > yaw_max or abs(pitch_delta) > pitch_max:
        hint = "Too far, ease back"
    elif direction != "none":
        hint = _pose_hint(direction)
    elif abs(yaw_delta) > yaw_drift and abs(pitch_delta) > pitch_drift:
        hint = "Too far, ease back"
    else:
        hint = "A little more"
    return PoseClassification(direction, yaw_delta, pitch_delta, hint, scores)


def _pose_hint(direction: str) -> str:
    return {
        "front": "Perfect, hold still",
        "left": "Turn your head to your left",
        "right": "Turn your head to your right",
        "up": "Tilt your head up",
        "down": "Tilt your head down",
    }.get(direction, "A little more")


def load_pose_calibration(app) -> None:
    """Load optional debug calibration signs from the instance directory."""
    path = Path(app.instance_path) / "pose_calibration.json"
    if not path.exists():
        return
    try:
        calibration = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to load pose calibration from {path}.") from exc
    if not isinstance(calibration, dict) or any(
        type(calibration.get(axis)) is not int or calibration[axis] not in (-1, 1)
        for axis in ("YAW_SIGN", "PITCH_SIGN")
    ):
        raise RuntimeError(f"Invalid pose calibration in {path}; signs must be 1 or -1.")
    app.config.update(
        YAW_SIGN=calibration["YAW_SIGN"],
        PITCH_SIGN=calibration["PITCH_SIGN"],
    )


def save_pose_calibration(app) -> None:
    """Persist the app's active pose signs atomically in the instance directory."""
    path = Path(app.instance_path) / "pose_calibration.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(".json.tmp")
    temporary_path.write_text(
        json.dumps(
            {
                "YAW_SIGN": int(app.config["YAW_SIGN"]),
                "PITCH_SIGN": int(app.config["PITCH_SIGN"]),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(path)
