"""Transient registration image-quality and landmark pose checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from flask import current_app, has_app_context

from app.services.pose_conventions import PoseScores, classify_pose, pose_scores_from_landmarks
from app.services.recognizer import FaceDetection, PoseDetection

VALID_POSES = ("front", "left", "right", "up", "down")


@dataclass(frozen=True, slots=True)
class QualityResult:
    """Outcome of quality and baseline-relative pose checks for one frame."""

    accepted: bool
    pose: str
    reason: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    direction_detected: str = "none"
    yaw_score: float | None = None
    pitch_score: float | None = None
    yaw_delta: float | None = None
    pitch_delta: float | None = None
    hint: str = "A little more"


def _cfg_float(key: str, default: float) -> float:
    if has_app_context():
        return float(current_app.config.get(key, default))
    return default


def measure_pose(detection: FaceDetection | PoseDetection) -> PoseScores | None:
    """Use only the five raw-frame landmarks for yaw and pitch direction."""
    if detection.landmarks is None:
        return None
    return pose_scores_from_landmarks(detection.landmarks)


def _instruction_for_pose(pose: str) -> str:
    return {
        "front": "Look at the camera",
        "left": "Turn your head to your left",
        "right": "Turn your head to your right",
        "up": "Tilt your head up a little more",
        "down": "Tilt your head down a little more",
    }.get(pose, "A little more")


def _check_pose(
    detection: FaceDetection | PoseDetection,
    pose: str,
    baseline: PoseScores | None,
) -> tuple[bool, str | None, dict[str, Any], str, PoseScores | None, float | None, float | None, str]:
    if detection.landmarks is None:
        reason = "Face landmarks are unavailable. Look directly at the camera."
        return False, reason, {"pose_source": "unavailable"}, "none", None, None, None, reason

    classification = classify_pose(detection.landmarks, baseline)
    scores = classification.scores
    roll_drift = _cfg_float("QUALITY_MAX_ROLL_DRIFT_DEG", 12.0)
    yaw_delta = classification.yaw_delta
    pitch_delta = classification.pitch_delta
    direction = classification.direction_detected

    metrics: dict[str, Any] = {
        "pose_source": "landmarks",
        "yaw_score": round(scores.yaw_score, 4),
        "pitch_score": round(scores.pitch_score, 4),
        "yaw_delta": round(yaw_delta, 4) if yaw_delta is not None else None,
        "pitch_delta": round(pitch_delta, 4) if pitch_delta is not None else None,
        "direction_detected": direction,
    }

    if pose == "front":
        accepted = direction == "front"
        hint = classification.hint
        reason = None if accepted else "Keep your face centered and look at the camera."
        return (
            accepted,
            reason,
            metrics,
            direction,
            scores,
            yaw_delta,
            pitch_delta,
            hint,
        )

    if baseline is None:
        reason = "Capture the front pose first to set your head-position baseline."
        return False, reason, metrics, direction, scores, None, None, _instruction_for_pose(pose)

    roll_delta = None
    if detection.roll is not None:
        roll_delta = float(detection.roll)
    metrics["roll_delta"] = round(roll_delta, 2) if roll_delta is not None else None
    if roll_delta is not None and abs(roll_delta) > roll_drift:
        return (
            False,
            "Too far, ease back.",
            metrics,
            direction,
            scores,
            yaw_delta,
            pitch_delta,
            "Too far, ease back",
        )

    accepted = direction == pose
    hint = "Perfect, hold still" if accepted else (
        _instruction_for_pose(pose)
        if direction != "none"
        else classification.hint
    )
    reason = None if accepted else hint
    return accepted, reason, metrics, direction, scores, yaw_delta, pitch_delta, hint


def _result(
    *,
    accepted: bool,
    pose: str,
    reason: str | None,
    metrics: dict[str, Any],
    direction_detected: str = "none",
    yaw_score: float | None = None,
    pitch_score: float | None = None,
    yaw_delta: float | None = None,
    pitch_delta: float | None = None,
    hint: str = "A little more",
) -> QualityResult:
    return QualityResult(
        accepted=accepted,
        pose=pose,
        reason=reason,
        metrics=metrics,
        direction_detected=direction_detected,
        yaw_score=yaw_score,
        pitch_score=pitch_score,
        yaw_delta=yaw_delta,
        pitch_delta=pitch_delta,
        hint=hint,
    )


def evaluate_registration_frame(
    frame_bgr: np.ndarray,
    detections: list[FaceDetection] | list[PoseDetection],
    requested_pose: str,
    baseline: PoseScores | None = None,
) -> QualityResult:
    """Run image-quality and user-perspective landmark checks without persisting frames."""
    pose = (requested_pose or "").strip().lower()
    if pose not in VALID_POSES:
        return _result(
            accepted=False,
            pose=pose,
            reason=f"Invalid pose {requested_pose!r}; expected one of {VALID_POSES}.",
            metrics={},
            hint="A little more",
        )
    if frame_bgr is None or frame_bgr.size == 0:
        return _result(accepted=False, pose=pose, reason="Empty image frame.", metrics={})

    frame_h, frame_w = frame_bgr.shape[:2]
    frame_gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    min_brightness = _cfg_float("QUALITY_MIN_BRIGHTNESS", 45.0)
    max_brightness = _cfg_float("QUALITY_MAX_BRIGHTNESS", 220.0)

    if len(detections) == 0:
        brightness = float(np.mean(frame_gray))
        blur_variance = float(cv2.Laplacian(frame_gray, cv2.CV_64F).var())
        too_dark = brightness < min_brightness
        reason = (
            "Too dark. Improve lighting on your face."
            if too_dark
            else "No face detected. Position your face clearly in the camera frame."
        )
        return _result(
            accepted=False,
            pose=pose,
            reason=reason,
            metrics={
                "faces_detected": 0,
                "brightness": round(brightness, 2),
                "blur_variance": round(blur_variance, 2),
            },
            hint="Too dark, face a light" if too_dark else "Face not found, look at the camera",
        )

    if len(detections) > 1:
        return _result(
            accepted=False,
            pose=pose,
            reason="Multiple faces detected. Ensure only one person is in the frame.",
            metrics={"faces_detected": len(detections)},
            hint="Face not found, look at the camera",
        )

    det = detections[0]
    frame_area = max(frame_h * frame_w, 1)
    x1, y1, x2, y2 = det.bbox
    cx1 = max(0, min(int(x1), frame_w))
    cy1 = max(0, min(int(y1), frame_h))
    cx2 = max(0, min(int(x2), frame_w))
    cy2 = max(0, min(int(y2), frame_h))
    roi_w = max(0, cx2 - cx1)
    roi_h = max(0, cy2 - cy1)
    area_ratio = float(roi_w * roi_h) / float(frame_area)
    min_face_area_ratio = _cfg_float("QUALITY_MIN_FACE_AREA_RATIO", 0.04)
    if roi_w == 0 or roi_h == 0 or area_ratio < min_face_area_ratio:
        return _result(
            accepted=False,
            pose=pose,
            reason="Face is too small in the frame. Move closer to the camera.",
            metrics={
                "det_score": round(det.det_score, 4),
                "face_area_ratio": round(area_ratio, 4),
            },
            hint="A little more",
        )

    gray_roi = frame_gray[cy1:cy2, cx1:cx2]
    brightness = float(np.mean(gray_roi))
    base_metrics = {
        "det_score": round(det.det_score, 4),
        "face_area_ratio": round(area_ratio, 4),
        "brightness": round(brightness, 2),
    }
    if brightness < min_brightness:
        return _result(
            accepted=False,
            pose=pose,
            reason="Too dark. Improve lighting on your face.",
            metrics=base_metrics,
            hint="Too dark, face a light",
        )
    if brightness > max_brightness:
        return _result(
            accepted=False,
            pose=pose,
            reason="Too bright. Reduce direct light or glare on your face.",
            metrics=base_metrics,
            hint="A little more",
        )

    blur_variance = float(cv2.Laplacian(gray_roi, cv2.CV_64F).var())
    base_metrics["blur_variance"] = round(blur_variance, 2)
    min_blur_variance = _cfg_float("QUALITY_MIN_BLUR_VARIANCE", 50.0)
    if blur_variance < min_blur_variance:
        return _result(
            accepted=False,
            pose=pose,
            reason="Image is too blurry. Hold still so your face is in focus.",
            metrics=base_metrics,
            hint="A little more",
        )

    min_det_score = _cfg_float("QUALITY_MIN_DET_SCORE", 0.65)
    if det.det_score < min_det_score:
        return _result(
            accepted=False,
            pose=pose,
            reason="Face detection confidence is too low. Look directly toward the camera.",
            metrics=base_metrics,
            hint="Face not found, look at the camera",
        )

    (
        pose_ok,
        pose_reason,
        pose_metrics,
        direction,
        scores,
        yaw_delta,
        pitch_delta,
        hint,
    ) = _check_pose(det, pose, baseline)
    all_metrics = {**base_metrics, **pose_metrics}
    return _result(
        accepted=pose_ok,
        pose=pose,
        reason=pose_reason,
        metrics=all_metrics,
        direction_detected=direction,
        yaw_score=scores.yaw_score if scores else None,
        pitch_score=scores.pitch_score if scores else None,
        yaw_delta=yaw_delta,
        pitch_delta=pitch_delta,
        hint=hint,
    )
