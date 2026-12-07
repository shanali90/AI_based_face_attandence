"""Background face-model preparation, progress tracking, error mapping, and rate limiting."""

from __future__ import annotations

import errno
import os
import socket
import threading
import time
import urllib.error
from collections import defaultdict, deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from flask import Flask, current_app

from app.services.recognizer import InsightFaceRecognizer, MockRecognizer, get_recognizer

VALID_MODEL_STATES = ("checking", "downloading", "loading", "ready", "error")
STATUS_KEYS = ("state", "percent", "message", "downloaded_mb", "total_mb")
DEFAULT_MODEL_EXPECTED_BYTES: dict[str, int] = {
    "buffalo_l": 288_621_354,
    "buffalo_s": 159_000_000,
}

DEFAULT_STATE_MESSAGES: dict[str, str] = {
    "checking": "Checking face recognition files...",
    "downloading": "Downloading face recognition model...",
    "loading": "Loading face recognition into memory...",
    "ready": "Face recognition is ready",
    "error": "Could not prepare face recognition right now",
}

_UNSET = object()


def _network_exception_types() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = [
        ConnectionError,
        TimeoutError,
        socket.timeout,
        socket.gaierror,
        socket.herror,
        urllib.error.URLError,
    ]
    try:
        import requests.exceptions as req_exc

        types.extend((req_exc.ConnectionError, req_exc.Timeout))
    except ImportError:
        pass
    try:
        import urllib3.exceptions as u3_exc

        for name in ("TimeoutError", "NewConnectionError", "MaxRetryError", "ProtocolError"):
            cls = getattr(u3_exc, name, None)
            if isinstance(cls, type) and issubclass(cls, BaseException):
                types.append(cls)
    except ImportError:
        pass
    return tuple(types)


def _iter_exception_chain(exc: BaseException):
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        yield current
        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)


def map_model_load_error(exc: BaseException) -> str:
    """Map an internal exception to a safe, plain-language status message."""
    network_types = _network_exception_types()
    chain = list(_iter_exception_chain(exc))

    for item in chain:
        if isinstance(item, MemoryError):
            return "Not enough memory to load face recognition"
    for item in chain:
        if isinstance(item, OSError) and (
            getattr(item, "errno", None) == errno.ENOSPC
            or getattr(item, "winerror", None) == 112
        ):
            return "Not enough disk space"
    for item in chain:
        if isinstance(item, network_types):
            return "No internet connection"
    return "Could not prepare face recognition right now"


def bytes_to_mb(num_bytes: int) -> float:
    """Convert raw bytes to decimal megabytes with clean display precision."""
    if num_bytes <= 0:
        return 0.0
    mb = num_bytes / 1_000_000.0
    if mb >= 1.0:
        return round(mb, 1)
    rounded = round(mb, 4)
    return rounded if rounded > 0 else round(mb, 6)


def resolve_insightface_home(app: Flask) -> Path:
    """Resolve the InsightFace root directory from config, env, or user home."""
    configured = str(app.config.get("INSIGHTFACE_HOME", "") or "").strip()
    if not configured:
        configured = os.getenv("INSIGHTFACE_HOME", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path("~/.insightface").expanduser()


def get_expected_model_bytes(app: Flask, model_name: str) -> int:
    """Return configured expected archive size in bytes for a model."""
    configured = app.config.get("MODEL_EXPECTED_BYTES")
    if isinstance(configured, dict) and model_name in configured:
        try:
            return max(0, int(configured[model_name]))
        except (TypeError, ValueError):
            pass
    return DEFAULT_MODEL_EXPECTED_BYTES.get(model_name, 0)


def is_model_dir_ready(model_dir: Path) -> bool:
    """Return True when the extracted model directory exists and contains ONNX files."""
    try:
        return model_dir.is_dir() and any(model_dir.glob("*.onnx"))
    except OSError:
        return False


def measure_model_bytes(model_dir: Path, zip_path: Path) -> int:
    """Sum bytes across the downloaded archive and extracted model directory."""
    total = 0
    try:
        if zip_path.is_file():
            total += zip_path.stat().st_size
    except OSError:
        pass

    try:
        if model_dir.is_dir():
            for entry in model_dir.rglob("*"):
                try:
                    if entry.is_file():
                        total += entry.stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total


def estimate_download_progress(
    measured_bytes: int,
    expected_bytes: int,
) -> tuple[int, float | None, float | None]:
    """Estimate bounded 0..95 download percent and MB counters from disk bytes."""
    if expected_bytes <= 0:
        dl_mb = bytes_to_mb(measured_bytes) if measured_bytes > 0 else None
        return 0, dl_mb, None

    clamped = max(0, min(int(measured_bytes), int(expected_bytes)))
    percent = min(95, max(0, int((clamped / expected_bytes) * 95)))
    return percent, bytes_to_mb(clamped), bytes_to_mb(expected_bytes)


class ModelLoader:
    """Thread-safe controller managing non-blocking face-model preparation."""

    def __init__(
        self,
        app: Flask,
        *,
        load_fn: Callable[[Flask, str], Any] | None = None,
        recognizer_factory: Callable[[str], Any] | None = None,
        poll_interval: float = 0.2,
    ) -> None:
        self._app = app
        self._load_fn = load_fn
        self._recognizer_factory = recognizer_factory
        self._poll_interval = max(0.005, float(poll_interval))
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._state = "checking"
        self._percent = 0
        self._message = DEFAULT_STATE_MESSAGES["checking"]
        self._downloaded_mb: float | None = None
        self._total_mb: float | None = None
        self._warmup_ms: float | None = None
        self._history: list[str] = []
        self._sync_locked()

    @property
    def warmup_ms(self) -> float | None:
        with self._lock:
            return self._warmup_ms

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def history(self) -> list[str]:
        with self._lock:
            return list(self._history)

    def _sync_locked(self) -> None:
        self._app.extensions["model_ready"] = self._state == "ready"

    def set_state(
        self,
        state: str,
        *,
        percent: int | None = None,
        message: str | None = None,
        downloaded_mb: float | None | object = _UNSET,
        total_mb: float | None | object = _UNSET,
    ) -> dict[str, Any]:
        """Update model-loader state safely and synchronize app.extensions['model_ready']."""
        if state not in VALID_MODEL_STATES:
            raise ValueError(f"Unsupported model loader state: {state!r}")
        with self._lock:
            self._state = state
            if percent is not None:
                self._percent = max(0, min(100, int(percent)))
            self._message = (
                str(message)
                if message is not None
                else DEFAULT_STATE_MESSAGES.get(state, DEFAULT_STATE_MESSAGES["error"])
            )
            if downloaded_mb is not _UNSET:
                self._downloaded_mb = (
                    float(downloaded_mb) if downloaded_mb is not None else None
                )
            if total_mb is not _UNSET:
                self._total_mb = float(total_mb) if total_mb is not None else None
            if not self._history or self._history[-1] != state:
                self._history.append(state)
            self._sync_locked()
            return self.get_status()

    def get_status(self) -> dict[str, Any]:
        """Return only the 5 public status fields without internal details."""
        with self._lock:
            return {
                "state": self._state,
                "percent": self._percent,
                "message": self._message,
                "downloaded_mb": self._downloaded_mb,
                "total_mb": self._total_mb,
            }

    def start(self, *, background: bool = True) -> None:
        """Start model preparation, completing immediately for the mock backend."""
        backend = str(self._app.config.get("RECOGNIZER_BACKEND", "insightface")).strip().lower()
        if self._load_fn is None:
            recognizer = get_recognizer(self._app)
            if backend == "mock" or isinstance(recognizer, MockRecognizer):
                with self._lock:
                    self._warmup_ms = 0.0
                self.set_state(
                    "ready",
                    percent=100,
                    message=DEFAULT_STATE_MESSAGES["ready"],
                    downloaded_mb=None,
                    total_mb=None,
                )
                return

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self._state == "ready":
                return
            self.set_state(
                "checking",
                percent=0,
                message=DEFAULT_STATE_MESSAGES["checking"],
                downloaded_mb=None,
                total_mb=None,
            )
            if background:
                thread = threading.Thread(
                    target=self._run,
                    name="presence-model-loader",
                    daemon=True,
                )
                self._thread = thread
                thread.start()
                return

        self._run()

    def retry(self) -> bool:
        """Start a fresh background load attempt if currently in error state."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            if self._state != "error":
                return False
            self.set_state(
                "checking",
                percent=0,
                message=DEFAULT_STATE_MESSAGES["checking"],
                downloaded_mb=None,
                total_mb=None,
            )
            thread = threading.Thread(
                target=self._run,
                name="presence-model-loader",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for any active loading thread to finish."""
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout=timeout)
        return not thread.is_alive()

    def _active_model_name(self) -> str:
        raw = self._app.config.get(
            "FACE_MODEL",
            self._app.config.get("INSIGHTFACE_MODEL", "buffalo_l"),
        )
        return str(raw or "buffalo_l").strip() or "buffalo_l"

    def _build_fallback_recognizer(self, model_name: str) -> Any:
        if self._recognizer_factory is not None:
            return self._recognizer_factory(model_name)
        return InsightFaceRecognizer(model_name=model_name)

    def _run(self) -> None:
        model_name = self._active_model_name()
        started_at = time.perf_counter()
        try:
            try:
                self._load_model_attempt(model_name, recognizer=None)
            except MemoryError:
                self._app.logger.exception(
                    "Face model warm-up failed because memory was insufficient."
                )
                if model_name != "buffalo_l":
                    raise
                fallback_model = "buffalo_s"
                fallback_recognizer = self._build_fallback_recognizer(fallback_model)
                self.set_state(
                    "checking",
                    percent=0,
                    message=DEFAULT_STATE_MESSAGES["checking"],
                    downloaded_mb=None,
                    total_mb=None,
                )
                self._load_model_attempt(fallback_model, recognizer=fallback_recognizer)
                self._app.extensions["recognizer"] = fallback_recognizer
                self._app.config["FACE_MODEL"] = fallback_model
                self._app.config["INSIGHTFACE_MODEL"] = fallback_model
                self._app.logger.warning(
                    "Face model ready using buffalo_s after buffalo_l ran out of memory."
                )
        except Exception as exc:
            self._app.logger.exception("Face model preparation failed.")
            friendly_message = map_model_load_error(exc)
            with self._lock:
                capped_percent = min(99, max(0, self._percent))
                self.set_state(
                    "error",
                    percent=capped_percent,
                    message=friendly_message,
                )
            return
        except MemoryError as exc:
            self._app.logger.exception("Face model preparation ran out of memory.")
            friendly_message = map_model_load_error(exc)
            with self._lock:
                capped_percent = min(99, max(0, self._percent))
                self.set_state(
                    "error",
                    percent=capped_percent,
                    message=friendly_message,
                )
            return

        elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
        with self._lock:
            self._warmup_ms = elapsed_ms
            self.set_state(
                "ready",
                percent=100,
                message=DEFAULT_STATE_MESSAGES["ready"],
            )

    def _load_model_attempt(self, model_name: str, *, recognizer: Any | None) -> None:
        home = resolve_insightface_home(self._app)
        models_dir = home / "models"
        model_dir = models_dir / model_name
        zip_path = models_dir / f"{model_name}.zip"
        expected_bytes = get_expected_model_bytes(self._app, model_name)
        total_mb = bytes_to_mb(expected_bytes) if expected_bytes > 0 else None

        measured = measure_model_bytes(model_dir, zip_path)
        already_ready = is_model_dir_ready(model_dir)
        initial_pct, initial_dl_mb, _ = estimate_download_progress(measured, expected_bytes)

        self.set_state(
            "checking",
            percent=initial_pct if measured > 0 else 0,
            message=DEFAULT_STATE_MESSAGES["checking"],
            downloaded_mb=initial_dl_mb if measured > 0 else None,
            total_mb=total_mb,
        )

        if already_ready:
            self.set_state(
                "loading",
                percent=95,
                message=DEFAULT_STATE_MESSAGES["loading"],
                downloaded_mb=total_mb if total_mb is not None else initial_dl_mb,
                total_mb=total_mb,
            )
        else:
            self.set_state(
                "downloading",
                percent=initial_pct,
                message=DEFAULT_STATE_MESSAGES["downloading"],
                downloaded_mb=initial_dl_mb if initial_dl_mb is not None else 0.0,
                total_mb=total_mb,
            )

        done_event = threading.Event()
        monitor_thread = threading.Thread(
            target=self._monitor_progress,
            args=(done_event, model_dir, zip_path, expected_bytes, total_mb),
            name="presence-model-progress",
            daemon=True,
        )
        monitor_thread.start()
        try:
            with self._app.app_context():
                if self._load_fn is not None:
                    self._load_fn(self._app, model_name)
                else:
                    target = recognizer if recognizer is not None else get_recognizer(self._app)
                    if not isinstance(target, MockRecognizer):
                        import numpy as np

                        target.extract_embeddings(np.zeros((128, 128, 3), dtype=np.uint8))
        finally:
            done_event.set()
            monitor_thread.join(timeout=1.0)

        with self._lock:
            if self._state != "loading":
                dl_mb = self._downloaded_mb
                if total_mb is not None and (dl_mb is None or is_model_dir_ready(model_dir)):
                    dl_mb = total_mb
                self.set_state(
                    "loading",
                    percent=max(95, self._percent),
                    message=DEFAULT_STATE_MESSAGES["loading"],
                    downloaded_mb=dl_mb,
                    total_mb=total_mb,
                )

    def _monitor_progress(
        self,
        done_event: threading.Event,
        model_dir: Path,
        zip_path: Path,
        expected_bytes: int,
        total_mb: float | None,
    ) -> None:
        while not done_event.wait(self._poll_interval):
            measured = measure_model_bytes(model_dir, zip_path)
            ready_on_disk = is_model_dir_ready(model_dir)
            with self._lock:
                if self._state in ("ready", "error"):
                    return
                if self._state == "downloading":
                    dl_pct, dl_mb, dl_total = estimate_download_progress(
                        measured,
                        expected_bytes,
                    )
                    if ready_on_disk:
                        next_dl = dl_total if dl_total is not None else dl_mb
                        self.set_state(
                            "loading",
                            percent=95,
                            message=DEFAULT_STATE_MESSAGES["loading"],
                            downloaded_mb=next_dl,
                            total_mb=dl_total if dl_total is not None else total_mb,
                        )
                    else:
                        self.set_state(
                            "downloading",
                            percent=max(self._percent, dl_pct),
                            message=DEFAULT_STATE_MESSAGES["downloading"],
                            downloaded_mb=dl_mb if dl_mb is not None else self._downloaded_mb,
                            total_mb=dl_total if dl_total is not None else total_mb,
                        )
                elif self._state == "loading":
                    next_pct = min(99, max(95, self._percent + 1))
                    if next_pct != self._percent:
                        self.set_state(
                            "loading",
                            percent=next_pct,
                            message=DEFAULT_STATE_MESSAGES["loading"],
                        )


class ModelStatusRateLimiter:
    """Thread-safe sliding-window IP rate limiter for GET /api/model-status."""

    _MAX_TRACKED_KEYS = 4096

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def _prune_stale_locked(self, cutoff: float) -> None:
        stale_keys = [
            key
            for key, dq in self._hits.items()
            if not dq or dq[-1] <= cutoff
        ]
        for key in stale_keys:
            self._hits.pop(key, None)

    def allow(
        self,
        ip: str,
        *,
        max_requests: int,
        window_seconds: float,
    ) -> tuple[bool, int]:
        """Record a request if under limit; return (allowed, retry_after_seconds)."""
        if max_requests <= 0 or window_seconds <= 0:
            return True, 0
        key = ip or "unknown"
        now_mono = time.monotonic()
        cutoff = now_mono - window_seconds
        with self._lock:
            if key not in self._hits and len(self._hits) >= self._MAX_TRACKED_KEYS:
                self._prune_stale_locked(cutoff)
                while len(self._hits) >= self._MAX_TRACKED_KEYS:
                    self._hits.pop(next(iter(self._hits)), None)
            dq = self._hits[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= max_requests:
                oldest = dq[0]
                retry_after = max(1, int((oldest + window_seconds) - now_mono) + 1)
                return False, retry_after
            dq.append(now_mono)
            return True, 0


def get_model_status_rate_limiter(app: Flask | None = None) -> ModelStatusRateLimiter:
    """Return the app-scoped ModelStatusRateLimiter instance."""
    target_app = app or current_app
    limiter = target_app.extensions.get("model_status_rate_limiter")
    if limiter is None:
        limiter = ModelStatusRateLimiter()
        target_app.extensions["model_status_rate_limiter"] = limiter
    return limiter


def get_model_loader(app: Flask | None = None) -> ModelLoader | None:
    """Return the app-scoped ModelLoader if initialized."""
    target_app = app or current_app
    return target_app.extensions.get("model_loader")


def start_model_loader(
    app: Flask,
    *,
    background: bool = True,
    load_fn: Callable[[Flask, str], Any] | None = None,
    recognizer_factory: Callable[[str], Any] | None = None,
    poll_interval: float | None = None,
) -> ModelLoader:
    """Initialize and start the model loader on app.extensions['model_loader']."""
    effective_interval = (
        float(poll_interval)
        if poll_interval is not None
        else float(app.config.get("MODEL_LOADER_POLL_INTERVAL", 0.2))
    )
    loader = ModelLoader(
        app,
        load_fn=load_fn,
        recognizer_factory=recognizer_factory,
        poll_interval=effective_interval,
    )
    app.extensions["model_loader"] = loader
    loader.start(background=background)
    return loader


def wait_for_model_load(app: Flask | None = None, timeout: float | None = 300.0) -> bool:
    """Block until any active startup model-loading thread finishes."""
    loader = get_model_loader(app)
    if loader is None:
        return True
    return loader.wait(timeout=timeout)


def retry_model_loader(app: Flask | None = None) -> bool:
    """Trigger a retry if the model loader is currently in an error state."""
    target_app = app or current_app
    loader = get_model_loader(target_app)
    if loader is None:
        return False
    return loader.retry()


def is_model_ready(app: Flask | None = None) -> bool:
    """Return True only when the model loader and readiness flag agree the model is ready."""
    target_app = app or current_app
    loader = get_model_loader(target_app)
    flag = bool(target_app.extensions.get("model_ready", False))
    if loader is not None:
        return flag and loader.state == "ready"
    return flag


def get_model_status(app: Flask | None = None) -> dict[str, Any]:
    """Return the safe public status dictionary for GET /api/model-status."""
    target_app = app or current_app
    loader = get_model_loader(target_app)
    if loader is not None:
        return loader.get_status()
    ready = bool(target_app.extensions.get("model_ready", False))
    state = "ready" if ready else "loading"
    return {
        "state": state,
        "percent": 100 if ready else 0,
        "message": DEFAULT_STATE_MESSAGES[state],
        "downloaded_mb": None,
        "total_mb": None,
    }
