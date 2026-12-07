"""Face recognition interface and InsightFace (ArcFace) adapter."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from flask import Flask, current_app

_PREFERRED_ONNX_PROVIDERS = (
    "CUDAExecutionProvider",
    "DmlExecutionProvider",
    "CoreMLExecutionProvider",
    "OpenVINOExecutionProvider",
    "CPUExecutionProvider",
)
_REQUIRED_INSIGHTFACE_MODULES = ("detection", "recognition", "landmark_3d_68")


def select_onnx_providers() -> list[str]:
    """Select available local ONNXRuntime hardware providers in preference order."""
    try:
        import onnxruntime as ort

        available = set(ort.get_available_providers())
    except Exception:
        return ["CPUExecutionProvider"]
    selected = [provider for provider in _PREFERRED_ONNX_PROVIDERS if provider in available]
    return selected or ["CPUExecutionProvider"]


@dataclass(frozen=True, slots=True)
class FaceDetection:
    """Single detected face, normalized ArcFace embedding, and optional landmarks/pose/EAR."""

    bbox: tuple[int, int, int, int]
    det_score: float
    embedding: np.ndarray
    landmarks: np.ndarray | None = None
    yaw: float | None = None
    pitch: float | None = None
    roll: float | None = None
    ear: float | None = None


@dataclass(frozen=True, slots=True)
class PoseDetection:
    """Face geometry and pose measurements without a face embedding."""

    bbox: tuple[int, int, int, int]
    det_score: float
    landmarks: np.ndarray | None = None
    yaw: float | None = None
    pitch: float | None = None
    roll: float | None = None


def compute_eye_aspect_ratio(eye_pts: np.ndarray) -> float:
    """Compute Eye Aspect Ratio (EAR) from 6 ordered eye contour points (p0..p5)."""
    pts = np.asarray(eye_pts, dtype=np.float32)[:, :2]
    if pts.shape != (6, 2):
        raise ValueError(f"Expected (6, 2) eye points, got {pts.shape}.")
    v1 = float(np.linalg.norm(pts[1] - pts[5]))
    v2 = float(np.linalg.norm(pts[2] - pts[4]))
    horiz = float(np.linalg.norm(pts[0] - pts[3]))
    if horiz <= 1e-6:
        return 0.0
    return (v1 + v2) / (2.0 * horiz)


def compute_ear_from_68_landmarks(landmarks_68: np.ndarray) -> float | None:
    """Compute average Eye Aspect Ratio across both eyes from 68-point facial landmarks."""
    pts = np.asarray(landmarks_68, dtype=np.float32)
    if pts.ndim != 2 or pts.shape[0] < 48 or pts.shape[1] < 2:
        return None
    right_ear = compute_eye_aspect_ratio(pts[36:42])
    left_ear = compute_eye_aspect_ratio(pts[42:48])
    return (right_ear + left_ear) / 2.0


def l2_normalize(vector: np.ndarray) -> np.ndarray:
    """Return an L2-normalized float32 copy of a 1-D embedding vector."""
    arr = np.asarray(vector, dtype=np.float32)
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError("Embedding vector must be a non-empty 1-D array.")
    norm = float(np.linalg.norm(arr))
    if norm == 0.0 or not np.isfinite(norm):
        raise ValueError("Embedding norm must be finite and non-zero.")
    return (arr / norm).astype(np.float32)


def decode_image_bytes(image_bytes: bytes) -> np.ndarray:
    """Decode an uploaded JPEG/PNG frame in memory without touching disk."""
    if not image_bytes:
        raise ValueError("Empty image payload.")
    import cv2

    buffer = np.frombuffer(image_bytes, dtype=np.uint8)
    frame = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("Invalid or unsupported image frame.")
    return frame


class Recognizer(ABC):
    """Abstract interface decoupling attendance logic from the face-recognition backend."""

    @abstractmethod
    def extract_embeddings(self, image_bgr: np.ndarray) -> list[FaceDetection]:
        """Detect faces in a BGR image frame and return normalized embeddings."""

    @abstractmethod
    def extract_pose_detections(self, image_bgr: np.ndarray) -> list[PoseDetection]:
        """Detect faces and estimate pose without running recognition or creating embeddings."""

    def compute_similarity(
        self,
        embedding_a: Sequence[float] | np.ndarray,
        embedding_b: Sequence[float] | np.ndarray,
    ) -> float:
        """Compute cosine similarity in [-1.0, 1.0] between two embeddings."""
        a = l2_normalize(np.asarray(embedding_a, dtype=np.float32))
        b = l2_normalize(np.asarray(embedding_b, dtype=np.float32))
        if a.shape != b.shape:
            raise ValueError(f"Embedding dimension mismatch: {a.shape} vs {b.shape}.")
        return float(np.dot(a, b))

    def match_embedding(
        self,
        probe: Sequence[float] | np.ndarray,
        gallery: Sequence[tuple[int, np.ndarray]],
        threshold: float,
    ) -> tuple[int, float] | None:
        """Find the highest-scoring user_id in gallery meeting the similarity threshold."""
        best_user_id: int | None = None
        best_score = -1.0

        for user_id, candidate in gallery:
            score = self.compute_similarity(probe, candidate)
            if score > best_score:
                best_score = score
                best_user_id = user_id

        if best_user_id is not None and best_score >= threshold:
            return best_user_id, best_score
        return None


class InsightFaceRecognizer(Recognizer):
    """InsightFace (ArcFace + SCRFD) backend behind the Recognizer interface."""

    def __init__(
        self,
        model_name: str = "buffalo_l",
        providers: Sequence[str] | None = None,
        det_size: tuple[int, int] = (640, 640),
        intra_op_threads: int = 0,
        allowed_modules: Sequence[str] = _REQUIRED_INSIGHTFACE_MODULES,
    ) -> None:
        self.model_name = model_name
        self.providers = list(providers) if providers else select_onnx_providers()
        self.det_size = det_size
        self.intra_op_threads = max(0, int(intra_op_threads))
        self.allowed_modules = tuple(allowed_modules)
        self._app = None
        self._init_lock = threading.Lock()

    def _get_face_analysis(self):
        if self._app is None:
            with self._init_lock:
                if self._app is None:
                    import onnxruntime as ort
                    from insightface.app import FaceAnalysis

                    sess_options = ort.SessionOptions()
                    if self.intra_op_threads > 0:
                        sess_options.intra_op_num_threads = self.intra_op_threads
                        sess_options.inter_op_num_threads = 1

                    analysis = FaceAnalysis(
                        name=self.model_name,
                        allowed_modules=list(self.allowed_modules),
                        providers=self.providers,
                        sess_options=sess_options,
                    )
                    analysis.prepare(ctx_id=0, det_size=self.det_size)
                    self._app = analysis
        return self._app

    def extract_embeddings(self, image_bgr: np.ndarray) -> list[FaceDetection]:
        if image_bgr is None or image_bgr.size == 0:
            return []

        faces = self._get_face_analysis().get(image_bgr)
        detections: list[FaceDetection] = []
        for face in faces:
            raw_emb = getattr(face, "normed_embedding", None)
            if raw_emb is None:
                raw_emb = getattr(face, "embedding", None)
            if raw_emb is None:
                continue

            x1, y1, x2, y2 = (int(v) for v in face.bbox[:4])
            kps = getattr(face, "kps", None)
            # InsightFace kps order is image-left eye, image-right eye, nose, image-left mouth, image-right mouth.
            landmarks = np.asarray(kps, dtype=np.float32).copy() if kps is not None else None
            pose_arr = getattr(face, "pose", None)
            pitch = yaw = roll = None
            if pose_arr is not None and len(pose_arr) >= 3:
                pitch = float(pose_arr[0])
                yaw = float(pose_arr[1])
                roll = float(pose_arr[2])

            lmk_68 = getattr(face, "landmark_3d_68", None)
            ear = compute_ear_from_68_landmarks(lmk_68) if lmk_68 is not None else None

            detections.append(
                FaceDetection(
                    bbox=(x1, y1, x2, y2),
                    det_score=float(getattr(face, "det_score", 0.0)),
                    embedding=l2_normalize(np.asarray(raw_emb, dtype=np.float32)),
                    landmarks=landmarks,
                    yaw=yaw,
                    pitch=pitch,
                    roll=roll,
                    ear=ear,
                )
            )
        return detections

    def extract_pose_detections(self, image_bgr: np.ndarray) -> list[PoseDetection]:
        if image_bgr is None or image_bgr.size == 0:
            return []

        analysis = self._get_face_analysis()
        boxes, keypoints = analysis.det_model.detect(
            image_bgr,
            max_num=0,
            metric="default",
        )
        if boxes is None or len(boxes) == 0:
            return []

        from insightface.app.common import Face

        landmark_model = analysis.models.get("landmark_3d_68")
        detections: list[PoseDetection] = []
        for index, box in enumerate(boxes):
            face = Face(
                bbox=np.asarray(box[:4], dtype=np.float32),
                det_score=float(box[4]),
            )
            if keypoints is not None and len(keypoints) > index:
                # Preserve the detector's image-coordinate order; never mirror these points.
                face.kps = np.asarray(keypoints[index], dtype=np.float32)
            if landmark_model is not None and getattr(face, "kps", None) is not None:
                landmark_model.get(image_bgr, face)

            pose_arr = getattr(face, "pose", None)
            pitch = yaw = roll = None
            if pose_arr is not None and len(pose_arr) >= 3:
                pitch, yaw, roll = (float(value) for value in pose_arr[:3])
            kps = getattr(face, "kps", None)
            landmarks = np.asarray(kps, dtype=np.float32).copy() if kps is not None else None
            x1, y1, x2, y2 = (int(value) for value in face.bbox[:4])
            detections.append(
                PoseDetection(
                    bbox=(x1, y1, x2, y2),
                    det_score=float(getattr(face, "det_score", 0.0)),
                    landmarks=landmarks,
                    yaw=yaw,
                    pitch=pitch,
                    roll=roll,
                )
            )
        return detections


class MockRecognizer(Recognizer):
    """Lightweight deterministic recognizer backend for unit and integration tests."""

    def __init__(
        self,
        scripted_detections: list[FaceDetection] | None = None,
        detector_fn: Callable[[np.ndarray], list[FaceDetection]] | None = None,
        pose_detector_fn: Callable[[np.ndarray], list[PoseDetection]] | None = None,
        scripted_sequence: Sequence[list[FaceDetection]] | None = None,
    ) -> None:
        self.scripted_detections = scripted_detections or []
        self.detector_fn = detector_fn
        self.pose_detector_fn = pose_detector_fn
        self._scripted_sequence = [list(item) for item in scripted_sequence] if scripted_sequence else None
        self._sequence_index = 0

    @staticmethod
    def embedding_for_identity(
        identity: int | str,
        *,
        pose_variation: float = 0.0,
        pose_slot: int = 0,
        dim: int = 512,
    ) -> np.ndarray:
        """Return a deterministic normalized embedding per identity with optional pose jitter."""
        if isinstance(identity, int):
            idx = identity % max(1, dim - 32)
            vec = np.zeros(dim, dtype=np.float32)
            vec[idx] = 1.0
        else:
            import hashlib

            digest = hashlib.sha256(str(identity).encode("utf-8")).digest()
            seed = int.from_bytes(digest[:8], "big")
            rng = np.random.default_rng(seed)
            vec = rng.normal(0.0, 1.0, size=dim - 32).astype(np.float32)
            vec = np.concatenate([vec, np.zeros(32, dtype=np.float32)])
        if pose_variation:
            slot = (dim - 32) + (abs(pose_slot) % 32)
            vec[slot] += float(pose_variation)
        return l2_normalize(vec)

    def _next_detections(self, image_bgr: np.ndarray) -> list[FaceDetection]:
        if self.detector_fn is not None:
            return list(self.detector_fn(image_bgr))
        if self._scripted_sequence is not None:
            if self._sequence_index < len(self._scripted_sequence):
                item = self._scripted_sequence[self._sequence_index]
                self._sequence_index += 1
                return list(item)
            return list(self._scripted_sequence[-1]) if self._scripted_sequence else []
        return list(self.scripted_detections)

    def extract_embeddings(self, image_bgr: np.ndarray) -> list[FaceDetection]:
        if image_bgr is None or image_bgr.size == 0:
            return []
        return self._next_detections(image_bgr)

    def extract_pose_detections(self, image_bgr: np.ndarray) -> list[PoseDetection]:
        if image_bgr is None or image_bgr.size == 0:
            return []
        if self.pose_detector_fn is not None:
            return list(self.pose_detector_fn(image_bgr))
        detections = self._next_detections(image_bgr)
        return [
            PoseDetection(
                bbox=detection.bbox,
                det_score=detection.det_score,
                landmarks=detection.landmarks,
                yaw=detection.yaw,
                pitch=detection.pitch,
                roll=detection.roll,
            )
            for detection in detections
        ]


def build_recognizer(app: Flask) -> Recognizer:
    """Instantiate the configured Recognizer backend."""
    backend = str(app.config.get("RECOGNIZER_BACKEND", "insightface")).strip().lower()
    if backend == "mock":
        return MockRecognizer()
    if backend == "insightface":
        model_name = str(
            app.config.get("FACE_MODEL", app.config.get("INSIGHTFACE_MODEL", "buffalo_l"))
        ).strip()
        if model_name not in {"buffalo_l", "buffalo_s"}:
            raise ValueError("FACE_MODEL must be either 'buffalo_l' or 'buffalo_s'.")
        det_dim = max(160, int(app.config.get("FACE_DET_SIZE", 640)))
        intra_threads = int(app.config.get("ORT_INTRA_OP_THREADS", 0))
        return InsightFaceRecognizer(
            model_name=model_name,
            providers=select_onnx_providers(),
            det_size=(det_dim, det_dim),
            intra_op_threads=intra_threads,
        )
    raise ValueError(f"Unsupported RECOGNIZER_BACKEND: {backend!r}")


def get_recognizer(app: Flask | None = None) -> Recognizer:
    """Return the cached Recognizer instance for the Flask application."""
    target_app = app or current_app
    recognizer = target_app.extensions.get("recognizer")
    if recognizer is None:
        recognizer = build_recognizer(target_app)
        target_app.extensions["recognizer"] = recognizer
    return recognizer
