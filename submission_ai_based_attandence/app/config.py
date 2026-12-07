"""Application configuration classes loaded from environment variables."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return float(raw)


class Config:
    """Base configuration with secure defaults."""

    APP_NAME = "Presence"
    APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Asia/Karachi")
    TIME_FORMAT = os.getenv("TIME_FORMAT", "12h").strip().lower() or "12h"

    SECRET_KEY = os.getenv("SECRET_KEY", "")
    FERNET_KEY = os.getenv("FERNET_KEY", "")

    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL", "sqlite:///presence.db")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"hide_parameters": True}

    # Session cookie hardening
    SESSION_COOKIE_NAME = os.getenv("SESSION_COOKIE_NAME", "presence_session")
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", True)
    SESSION_COOKIE_HTTPONLY = _env_bool("SESSION_COOKIE_HTTPONLY", True)
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")
    PERMANENT_SESSION_LIFETIME = timedelta(
        seconds=_env_int("PERMANENT_SESSION_LIFETIME_SECONDS", 28800)
    )
    SESSION_REFRESH_EACH_REQUEST = True

    # CSRF protection (Flask-WTF)
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600
    WTF_CSRF_SSL_STRICT = _env_bool("WTF_CSRF_SSL_STRICT", False)
    WTF_CSRF_HEADERS = ["X-CSRFToken", "X-CSRF-Token"]

    # Security headers
    SECURITY_HEADERS_ENABLED = True

    # Login rate limiting & account lockout
    LOGIN_MAX_ATTEMPTS = _env_int("LOGIN_MAX_ATTEMPTS", 5)
    LOGIN_WINDOW_SECONDS = _env_int("LOGIN_WINDOW_SECONDS", 300)
    LOGIN_LOCKOUT_SECONDS = _env_int("LOGIN_LOCKOUT_SECONDS", 900)

    # Argon2id parameters
    ARGON2_TIME_COST = _env_int("ARGON2_TIME_COST", 3)
    ARGON2_MEMORY_COST = _env_int("ARGON2_MEMORY_COST", 65536)
    ARGON2_PARALLELISM = _env_int("ARGON2_PARALLELISM", 4)

    # Face recognition (InsightFace / ArcFace)
    RECOGNIZER_BACKEND = os.getenv("RECOGNIZER_BACKEND", "insightface")
    FACE_MODEL = os.getenv("FACE_MODEL", os.getenv("INSIGHTFACE_MODEL", "buffalo_l")).strip()
    INSIGHTFACE_MODEL = FACE_MODEL
    INSIGHTFACE_HOME = os.getenv("INSIGHTFACE_HOME", "").strip()
    FACE_DET_SIZE = max(160, _env_int("FACE_DET_SIZE", 640))
    ORT_INTRA_OP_THREADS = max(
        0,
        _env_int("ORT_INTRA_OP_THREADS", min(6, max(2, (os.cpu_count() or 4) // 2))),
    )
    MODEL_STATUS_RATE_LIMIT_MAX_REQUESTS = _env_int("MODEL_STATUS_RATE_LIMIT_MAX_REQUESTS", 60)
    MODEL_STATUS_RATE_LIMIT_WINDOW_SECONDS = _env_float("MODEL_STATUS_RATE_LIMIT_WINDOW_SECONDS", 10.0)
    MODEL_EXPECTED_BYTES = {
        "buffalo_l": _env_int("MODEL_EXPECTED_BYTES_BUFFALO_L", 288_621_354),
        "buffalo_s": _env_int("MODEL_EXPECTED_BYTES_BUFFALO_S", 159_000_000),
    }
    STATE_STORE = os.getenv("STATE_STORE", "memory").strip().lower()
    RECOGNITION_THRESHOLD = _env_float("RECOGNITION_THRESHOLD", 0.45)
    MATCH_THRESHOLD = _env_float("MATCH_THRESHOLD", RECOGNITION_THRESHOLD)
    MATCH_MARGIN = _env_float("MATCH_MARGIN", 0.08)

    # Kiosk authentication, rate limiting & frame guard
    KIOSK_RATE_LIMIT_MAX_REQUESTS = _env_int("KIOSK_RATE_LIMIT_MAX_REQUESTS", 120)
    KIOSK_RATE_LIMIT_WINDOW_SECONDS = _env_int("KIOSK_RATE_LIMIT_WINDOW_SECONDS", 10)
    RECOGNIZE_MAX_FRAME_BYTES = _env_int("RECOGNIZE_MAX_FRAME_BYTES", 2 * 1024 * 1024)
    RECOGNIZE_MAX_DIMENSION = _env_int("RECOGNIZE_MAX_DIMENSION", 640)
    RECOGNIZE_MIN_FACE_AREA_RATIO = _env_float("RECOGNIZE_MIN_FACE_AREA_RATIO", 0.02)
    RECOGNIZE_REJECT_MULTIPLE_FACES = _env_bool("RECOGNIZE_REJECT_MULTIPLE_FACES", False)

    # Temporal confirmation & replay protection
    STREAK_REQUIRED = _env_int("STREAK_REQUIRED", 3)
    STREAK_WINDOW_SECONDS = _env_float("STREAK_WINDOW_SECONDS", 5.0)
    REPLAY_HISTORY_SIZE = _env_int("REPLAY_HISTORY_SIZE", 10)
    REPLAY_MAX_MAD = _env_float("REPLAY_MAX_MAD", 1.5)
    STATE_STORE_TTL_SECONDS = _env_int("STATE_STORE_TTL_SECONDS", 120)

    # Liveness challenge
    LIVENESS_TIMEOUT_SECONDS = _env_float("LIVENESS_TIMEOUT_SECONDS", 6.0)
    LIVENESS_BLINK_EAR_THRESHOLD = _env_float("LIVENESS_BLINK_EAR_THRESHOLD", 0.21)
    LIVENESS_BLINK_MIN_DROP = _env_float("LIVENESS_BLINK_MIN_DROP", 0.05)
    LIVENESS_MATCH_THRESHOLD = _env_float("LIVENESS_MATCH_THRESHOLD", 0.40)

    # Unknown face alert merging
    UNKNOWN_MERGE_WINDOW_SECONDS = _env_int("UNKNOWN_MERGE_WINDOW_SECONDS", 30)

    # Registration, duplicate protection & data retention
    REGISTRATION_SESSION_TTL_SECONDS = _env_int("REGISTRATION_SESSION_TTL_SECONDS", 600)
    MIN_REGISTRATION_POSES = _env_int("MIN_REGISTRATION_POSES", 5)
    REGISTRATION_MAX_FRAME_BYTES = _env_int("REGISTRATION_MAX_FRAME_BYTES", 2 * 1024 * 1024)
    POSE_PREVIEW_MAX_REQUESTS = _env_int("POSE_PREVIEW_MAX_REQUESTS", 5)
    POSE_PREVIEW_WINDOW_SECONDS = _env_float("POSE_PREVIEW_WINDOW_SECONDS", 1.0)
    DUPLICATE_THRESHOLD = _env_float("DUPLICATE_THRESHOLD", 0.50)
    SAME_PERSON_THRESHOLD = _env_float("SAME_PERSON_THRESHOLD", 0.40)
    USER_DATA_DELETE_MODE = os.getenv("USER_DATA_DELETE_MODE", "anonymize").strip().lower()

    # Registration frame quality thresholds
    QUALITY_MIN_DET_SCORE = _env_float("QUALITY_MIN_DET_SCORE", 0.65)
    QUALITY_MIN_FACE_AREA_RATIO = _env_float("QUALITY_MIN_FACE_AREA_RATIO", 0.04)
    QUALITY_MIN_BLUR_VARIANCE = _env_float("QUALITY_MIN_BLUR_VARIANCE", 50.0)
    QUALITY_MIN_BRIGHTNESS = _env_float("QUALITY_MIN_BRIGHTNESS", 45.0)
    QUALITY_MAX_BRIGHTNESS = _env_float("QUALITY_MAX_BRIGHTNESS", 220.0)
    QUALITY_FRONT_MAX_YAW_SCORE = _env_float("QUALITY_FRONT_MAX_YAW_SCORE", 0.15)
    QUALITY_YAW_MIN = _env_float("QUALITY_YAW_MIN", 0.20)
    QUALITY_PITCH_MIN = _env_float("QUALITY_PITCH_MIN", 0.12)
    QUALITY_FRONT_DELTA_MAX = _env_float("QUALITY_FRONT_DELTA_MAX", 0.03)
    QUALITY_YAW_DRIFT_MAX = _env_float("QUALITY_YAW_DRIFT_MAX", 0.12)
    QUALITY_PITCH_DRIFT_MAX = _env_float("QUALITY_PITCH_DRIFT_MAX", 0.072)
    QUALITY_YAW_MAX_DELTA = _env_float("QUALITY_YAW_MAX_DELTA", 0.55)
    QUALITY_PITCH_MAX_DELTA = _env_float("QUALITY_PITCH_MAX_DELTA", 0.40)
    QUALITY_MAX_ROLL_DRIFT_DEG = _env_float("QUALITY_MAX_ROLL_DRIFT_DEG", 12.0)
    YAW_SIGN = 1
    PITCH_SIGN = 1

    # Attendance policy (Asia/Karachi)
    WORK_START = os.getenv("WORK_START", os.getenv("WORKDAY_START_TIME", "09:00"))
    LATE_AFTER = _env_int("LATE_AFTER", _env_int("LATE_AFTER_MINUTES", 15))
    WORK_END = os.getenv("WORK_END", "17:00")
    WORKING_DAYS = os.getenv("WORKING_DAYS", "0,1,2,3,4")
    MIN_CHECKOUT_GAP_MINUTES = _env_int("MIN_CHECKOUT_GAP_MINUTES", 60)
    KIOSK_MODE = os.getenv("KIOSK_MODE", "auto").strip().lower()
    CRON_SECRET = os.getenv("CRON_SECRET", "")
    SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT = _env_int("SMTP_PORT", 587)
    SMTP_USE_TLS = _env_bool("SMTP_USE_TLS", True)
    SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM = os.getenv("SMTP_FROM", "").strip()
    ADMIN_ALERT_EMAILS = os.getenv("ADMIN_ALERT_EMAILS", "")
    # Backward-compatible aliases
    WORKDAY_START_TIME = WORK_START
    LATE_AFTER_MINUTES = LATE_AFTER


class DevelopmentConfig(Config):
    """Local development configuration."""

    DEBUG = _env_bool("FLASK_DEBUG", True)
    SECRET_KEY = os.getenv("SECRET_KEY") or "dev-insecure-fallback-change-in-env"


class ProductionConfig(Config):
    """Production configuration requiring explicit cryptographic secrets."""

    DEBUG = False
    TESTING = False
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_HTTPONLY = True


class TestingConfig(Config):
    """Isolated in-memory configuration for pytest."""

    TESTING = True
    DEBUG = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SECRET_KEY = "testing-secret-key-at-least-32-bytes-long"
    FERNET_KEY = Fernet.generate_key().decode("ascii")
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    WTF_CSRF_ENABLED = True
    RECOGNIZER_BACKEND = "mock"
    LOGIN_MAX_ATTEMPTS = 5
    LOGIN_WINDOW_SECONDS = 300
    LOGIN_LOCKOUT_SECONDS = 900
    # Lower Argon2 cost in tests for fast test execution while still exercising real Argon2id
    ARGON2_TIME_COST = 1
    ARGON2_MEMORY_COST = 8192
    ARGON2_PARALLELISM = 1


CONFIG_MAP: dict[str, type[Config]] = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
    "default": DevelopmentConfig,
}
