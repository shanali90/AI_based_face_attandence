"""Recognition pipeline latency benchmarking using the active loaded model."""

from __future__ import annotations

import os
import platform
import time
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
from cryptography.fernet import Fernet
from flask import Flask

from app.services.model_loader import get_model_loader, is_model_ready, wait_for_model_load
from app.services.recognition_pipeline import _downscale_if_needed
from app.services.recognizer import InsightFaceRecognizer, MockRecognizer, get_recognizer, l2_normalize


@dataclass(frozen=True, slots=True)
class LatencyStats:
    """Summary percentiles in milliseconds."""

    p50_ms: float
    p95_ms: float
    max_ms: float
    mean_ms: float


def summarize_latencies(samples_ms: list[float]) -> LatencyStats:
    """Compute p50, p95, max, and mean over millisecond samples."""
    arr = np.asarray(samples_ms, dtype=np.float64)
    if arr.size == 0:
        return LatencyStats(0.0, 0.0, 0.0, 0.0)
    return LatencyStats(
        p50_ms=float(np.percentile(arr, 50)),
        p95_ms=float(np.percentile(arr, 95)),
        max_ms=float(np.max(arr)),
        mean_ms=float(np.mean(arr)),
    )


def _synthetic_frame(width: int, height: int, seed: int) -> np.ndarray:
    """Build a deterministic BGR synthetic camera frame in memory."""
    rng = np.random.default_rng(seed)
    # Vary coarse brightness and quadrant shades per seed so replay MAD stays well above 1.5.
    base_val = 60 + ((seed * 29) % 120)
    frame = np.full((height, width, 3), base_val, dtype=np.uint8)
    band_h = height // 2
    band_w = width // 2
    if seed % 2 == 0:
        frame[:band_h, :band_w] = min(240, base_val + 45)
    else:
        frame[band_h:, band_w:] = max(15, base_val - 45)
    noise = rng.integers(-14, 15, size=(height, width, 3), dtype=np.int16)
    frame = np.clip(frame.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    cx, cy = width // 2, height // 2
    cv2.ellipse(frame, (cx, cy), (width // 6, height // 4), 0, 0, 360, (190, 165, 150), -1)
    cv2.circle(frame, (cx - width // 16, cy - height // 14), max(4, width // 60), (45, 45, 50), -1)
    cv2.circle(frame, (cx + width // 16, cy - height // 14), max(4, width // 60), (45, 45, 50), -1)
    return frame


def _encode_jpeg(frame_bgr: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".jpg", frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    if not ok:
        raise RuntimeError("Could not encode synthetic benchmark JPEG frame.")
    return bytes(buf)


def _time_detect_and_embed(recognizer: Any, frame_bgr: np.ndarray, *, runs: int) -> dict[str, LatencyStats]:
    """Time full frame detection plus 1-face ArcFace embedding extraction."""
    aligned_crop = np.full((112, 112, 3), 128, dtype=np.uint8)
    is_insightface = isinstance(recognizer, InsightFaceRecognizer)
    analysis = recognizer._get_face_analysis() if is_insightface else None
    rec_model = analysis.models.get("recognition") if analysis is not None else None

    # Short warm-up
    recognizer.extract_embeddings(frame_bgr)
    if rec_model is not None:
        rec_model.get_feat(aligned_crop)

    det_samples: list[float] = []
    embed_samples: list[float] = []
    combined_samples: list[float] = []

    for _ in range(runs):
        t0 = time.perf_counter()
        detections = recognizer.extract_embeddings(frame_bgr)
        t1 = time.perf_counter()
        if detections:
            # Detection + embedding already ran together inside extract_embeddings.
            total_ms = (t1 - t0) * 1000.0
            det_samples.append(total_ms)
            embed_samples.append(0.0)
            combined_samples.append(total_ms)
        else:
            det_ms = (t1 - t0) * 1000.0
            emb_ms = 0.0
            if rec_model is not None:
                te0 = time.perf_counter()
                rec_model.get_feat(aligned_crop)
                te1 = time.perf_counter()
                emb_ms = (te1 - te0) * 1000.0
            det_samples.append(det_ms)
            embed_samples.append(emb_ms)
            combined_samples.append(det_ms + emb_ms)

    return {
        "detect": summarize_latencies(det_samples),
        "embed_1face": summarize_latencies(embed_samples),
        "combined": summarize_latencies(combined_samples),
    }


def _time_gallery_matching(
    user_counts: tuple[int, ...] = (40, 200, 1000),
    *,
    poses_per_user: int = 5,
    runs: int = 200,
) -> dict[int, LatencyStats]:
    """Benchmark vectorized cosine similarity + margin matching across user counts."""
    rng = np.random.default_rng(2026)
    results: dict[int, LatencyStats] = {}
    probe = l2_normalize(rng.normal(0.0, 1.0, size=512).astype(np.float32))

    for count in user_counts:
        total_vectors = count * poses_per_user
        raw = rng.normal(0.0, 1.0, size=(total_vectors, 512)).astype(np.float32)
        norms = np.linalg.norm(raw, axis=1, keepdims=True)
        matrix = (raw / np.maximum(norms, 1e-8)).astype(np.float32)
        user_ids = np.repeat(np.arange(1, count + 1, dtype=np.int64), poses_per_user)
        uid_list = user_ids.tolist()

        # Warm-up
        _ = (matrix @ probe).tolist()

        samples: list[float] = []
        for _ in range(runs):
            t0 = time.perf_counter()
            similarities = matrix @ probe
            best_per_user: dict[int, float] = {}
            for uid, score in zip(uid_list, similarities.tolist(), strict=True):
                prev = best_per_user.get(uid)
                if prev is None or score > prev:
                    best_per_user[uid] = float(score)
            ranked = sorted(best_per_user.items(), key=lambda item: item[1], reverse=True)
            _best_uid, best_score = ranked[0]
            second_score = ranked[1][1] if len(ranked) >= 2 else None
            _margin = (best_score - second_score) if second_score is not None else best_score
            t1 = time.perf_counter()
            samples.append((t1 - t0) * 1000.0)
        results[count] = summarize_latencies(samples)
    return results


def _time_full_recognize_endpoint(app: Flask, *, runs: int) -> LatencyStats:
    """Measure full POST /api/recognize latency through an isolated in-memory test app."""
    from app import create_app
    from app.extensions import db
    from app.services.kiosk import create_kiosk
    from app.services.seed import seed_first_admin

    loaded_recognizer = get_recognizer(app)
    bench_app = create_app(
        "testing",
        config_overrides={
            "RECOGNIZER_BACKEND": app.config.get("RECOGNIZER_BACKEND", "insightface"),
            "FACE_MODEL": app.config.get("FACE_MODEL", "buffalo_l"),
            "RECOGNIZE_MAX_DIMENSION": app.config.get("RECOGNIZE_MAX_DIMENSION", 640),
            "FACE_DET_SIZE": app.config.get("FACE_DET_SIZE", 640),
            "FERNET_KEY": Fernet.generate_key().decode("ascii"),
            "KIOSK_RATE_LIMIT_MAX_REQUESTS": 10_000,
            "SESSION_COOKIE_SECURE": False,
        },
    )
    bench_app.extensions["recognizer"] = loaded_recognizer
    bench_app.extensions["model_ready"] = True
    loader = get_model_loader(bench_app)
    if loader is not None:
        loader.set_state("ready", percent=100, downloaded_mb=None, total_mb=None)

    with bench_app.app_context():
        db.create_all()
        admin, _ = seed_first_admin("bench-admin", "BenchPass!123", "superadmin")
        _kiosk, kiosk_token = create_kiosk(name="Benchmark-Kiosk", admin=admin)

    frames = [_encode_jpeg(_synthetic_frame(640, 480, seed=100 + idx)) for idx in range(runs + 2)]
    try:
        with bench_app.test_client() as client:
            csrf = client.get("/auth/csrf-token", base_url="https://localhost").get_json()["csrf_token"]
            headers = {
                "X-Kiosk-Token": kiosk_token,
                "X-CSRFToken": csrf,
                "X-Kiosk-Session": "benchmark-session",
            }
            # Warm-up
            for warmup_idx in range(2):
                resp = client.post(
                    "/api/recognize",
                    base_url="https://localhost",
                    headers=headers,
                    data=frames[warmup_idx],
                    content_type="application/octet-stream",
                )
                if resp.status_code != 200:
                    raise RuntimeError(
                        f"Benchmark /api/recognize returned HTTP {resp.status_code}: {resp.get_json()}"
                    )

            samples: list[float] = []
            for idx in range(runs):
                t0 = time.perf_counter()
                resp = client.post(
                    "/api/recognize",
                    base_url="https://localhost",
                    headers=headers,
                    data=frames[idx + 2],
                    content_type="application/octet-stream",
                )
                t1 = time.perf_counter()
                if resp.status_code != 200:
                    raise RuntimeError(
                        f"Benchmark /api/recognize returned HTTP {resp.status_code}: {resp.get_json()}"
                    )
                samples.append((t1 - t0) * 1000.0)
    finally:
        with bench_app.app_context():
            db.session.remove()
            db.engine.dispose()

    return summarize_latencies(samples)


def run_recognition_benchmark(app: Flask, *, frame_runs: int = 15, api_runs: int = 15) -> dict[str, Any]:
    """Execute end-to-end speed measurements and return a structured report."""
    wait_for_model_load(app, timeout=300)
    loader = get_model_loader(app)
    recognizer = get_recognizer(app)

    if isinstance(recognizer, InsightFaceRecognizer):
        # Ensure ONNXRuntime sessions are initialized even if loaded lazily.
        analysis = recognizer._get_face_analysis()
        active_providers = []
        if hasattr(analysis, "det_model") and hasattr(analysis.det_model, "session"):
            active_providers = analysis.det_model.session.get_providers()
        intra_threads = (
            analysis.det_model.session.get_session_options().intra_op_num_threads
            if hasattr(analysis, "det_model") and hasattr(analysis.det_model, "session")
            else None
        )
        loaded_modules = sorted(analysis.models.keys()) if hasattr(analysis, "models") else []
    else:
        active_providers = ["MockRecognizer"]
        intra_threads = None
        loaded_modules = []

    warmup_ms = loader.warmup_ms if loader is not None else None
    max_dim = int(app.config.get("RECOGNIZE_MAX_DIMENSION", 640))
    frame_640 = _synthetic_frame(640, 480, seed=1)
    frame_hd = _synthetic_frame(1280, 720, seed=2)
    frame_downscaled = _downscale_if_needed(frame_hd, max_dim)

    t_resize_samples: list[float] = []
    for _ in range(frame_runs):
        t0 = time.perf_counter()
        _ = _downscale_if_needed(frame_hd, max_dim)
        t1 = time.perf_counter()
        t_resize_samples.append((t1 - t0) * 1000.0)

    timings_640 = _time_detect_and_embed(recognizer, frame_640, runs=frame_runs)
    timings_downscaled = _time_detect_and_embed(recognizer, frame_downscaled, runs=frame_runs)
    gallery_timings = _time_gallery_matching(user_counts=(40, 200, 1000), runs=200)
    api_timings = _time_full_recognize_endpoint(app, runs=api_runs)

    streak_required = int(app.config.get("STREAK_REQUIRED", 3))
    target_client_interval_ms = 200.0
    effective_cycle_ms = max(target_client_interval_ms, api_timings.p50_ms)
    effective_fps = 1000.0 / effective_cycle_ms if effective_cycle_ms > 0 else 0.0
    max_server_fps = 1000.0 / api_timings.p50_ms if api_timings.p50_ms > 0 else 0.0
    steady_to_challenge_ms = streak_required * effective_cycle_ms
    # Attendance is marked after streak confirmation plus at least 1 passing liveness challenge frame.
    steady_to_marked_min_ms = (streak_required + 1) * effective_cycle_ms

    return {
        "python": platform.python_version(),
        "os": platform.platform(),
        "cpu_count": os.cpu_count(),
        "backend": str(app.config.get("RECOGNIZER_BACKEND", "insightface")),
        "face_model": str(app.config.get("FACE_MODEL", "buffalo_l")),
        "model_ready": bool(is_model_ready(app)),
        "det_size": list(getattr(recognizer, "det_size", (max_dim, max_dim))),
        "max_dimension": max_dim,
        "downscaled_shape": f"{frame_downscaled.shape[1]}x{frame_downscaled.shape[0]}",
        "providers": active_providers,
        "intra_op_threads": intra_threads,
        "loaded_modules": loaded_modules,
        "warmup_ms": warmup_ms,
        "resize_ms": summarize_latencies(t_resize_samples),
        "timings_640": timings_640,
        "timings_downscaled": timings_downscaled,
        "gallery_timings": gallery_timings,
        "api_timings": api_timings,
        "streak_required": streak_required,
        "effective_fps": effective_fps,
        "max_server_fps": max_server_fps,
        "steady_to_challenge_ms": steady_to_challenge_ms,
        "steady_to_marked_min_ms": steady_to_marked_min_ms,
        "is_mock": isinstance(recognizer, MockRecognizer),
    }


def format_benchmark_report(report: dict[str, Any]) -> str:
    """Format benchmark measurements as a readable console table."""
    lines = [
        "Presence Recognition Benchmark",
        "=" * 64,
        f"Environment        : Python {report['python']} | {report['os']} | CPU cores={report['cpu_count']}",
        f"Backend / Model    : {report['backend']} / {report['face_model']} (ready={report['model_ready']})",
        f"Providers / Modules: {', '.join(report['providers'])} | modules={', '.join(report['loaded_modules']) or 'n/a'}",
        f"Det Size / Threads : det_size={tuple(report['det_size'])} | max_dim={report['max_dimension']}px -> {report['downscaled_shape']} | ORT intra_op_threads={report['intra_op_threads']}",
        f"Model Warm-up      : {report['warmup_ms']:.2f} ms" if report["warmup_ms"] is not None else "Model Warm-up      : N/A",
        "",
        "Operation                                      p50 (ms)    p95 (ms)    max (ms)",
        "-" * 79,
    ]

    def add_row(label: str, stats: LatencyStats) -> None:
        lines.append(
            f"{label:<45}  {stats.p50_ms:8.2f}    {stats.p95_ms:8.2f}    {stats.max_ms:8.2f}"
        )

    add_row("Frame downscale (1280x720 -> configured)", report["resize_ms"])
    add_row("640x480: SCRFD detect pass", report["timings_640"]["detect"])
    add_row("640x480: ArcFace 1-face embed (112x112)", report["timings_640"]["embed_1face"])
    add_row("640x480: Detection + 1-face embedding", report["timings_640"]["combined"])
    add_row(
        f"{report['downscaled_shape']} downscaled: SCRFD detect pass",
        report["timings_downscaled"]["detect"],
    )
    add_row(
        f"{report['downscaled_shape']} downscaled: ArcFace 1-face embed",
        report["timings_downscaled"]["embed_1face"],
    )
    add_row(
        f"{report['downscaled_shape']} downscaled: Detect + 1-face embed",
        report["timings_downscaled"]["combined"],
    )
    for count, stats in report["gallery_timings"].items():
        add_row(f"Gallery match ({count} users / {count * 5} poses)", stats)
    add_row("Full POST /api/recognize (test client JPEG)", report["api_timings"])

    lines.extend(
        [
            "",
            f"Server capacity (1 / full p50): {report['max_server_fps']:.2f} fps",
            f"Effective kiosk loop rate     : {report['effective_fps']:.2f} fps (kiosk target <= 5.0 fps, adaptive on RTT)",
            f"Face steady -> challenge ({report['streak_required']} frames): {report['steady_to_challenge_ms']:.0f} ms",
            f"Face steady -> attendance marked (min 1 liveness frame): {report['steady_to_marked_min_ms']:.0f} ms (+ human turn/blink response time)",
        ]
    )
    return "\n".join(lines)
