"""Safe support diagnostics summary with secret and biometric redaction."""

from __future__ import annotations

import platform
import re
from pathlib import Path
from typing import Any

from flask import Flask
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.extensions import db
from app.models.attendance import AttendanceRecord
from app.models.face_encoding import FaceEncoding
from app.models.kiosk import Kiosk
from app.models.user import User
from app.services.encryption import EncryptionConfigurationError, resolve_fernet_key
from app.services.model_loader import get_model_status, wait_for_model_load
from app.services.settings import EDITABLE_SETTING_KEYS, get_setting
from app.timezone import now_karachi

APP_VERSION = "1.0.0"

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"gAAAAA[A-Za-z0-9_=-]{20,}"), "[REDACTED_FERNET]"),
    (re.compile(r"prs_kiosk_[A-Za-z0-9_-]{8,}"), "[REDACTED_KIOSK_TOKEN]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}"), r"\1[REDACTED]"),
    (
        re.compile(
            r"(?i)\b(SECRET_KEY|FERNET_KEY|CRON_SECRET|SMTP_PASSWORD|PASSWORD|TOKEN|API_KEY)\b\s*[:=]\s*['\"]?[^\s,;'\"]+"
        ),
        r"\1=[REDACTED]",
    ),
    # Redact serialized float embedding vectors of 8+ numbers
    (re.compile(r"\[(?:\s*-?\d+\.\d+(?:e[+-]?\d+)?\s*,){7,}\s*-?\d+\.\d+(?:e[+-]?\d+)?\s*\]", re.IGNORECASE), "[REDACTED_VECTOR]"),
    # Redact SQLite / Windows paths to app user directories if present in stack messages
    (re.compile(r"(?i)sqlite:///[^\s]+"), "sqlite:///[PATH]"),
)


def redact_sensitive_text(text: str, app: Flask | None = None) -> str:
    """Scrub secret keys, bearer/kiosk tokens, Fernet blobs, and embedding vectors."""
    cleaned = str(text or "")
    if app is not None:
        for secret_key in ("SECRET_KEY", "FERNET_KEY", "CRON_SECRET", "SMTP_PASSWORD", "SMTP_USERNAME"):
            raw_val = str(app.config.get(secret_key, "") or "").strip()
            if len(raw_val) >= 6 and raw_val in cleaned:
                cleaned = cleaned.replace(raw_val, "[REDACTED]")
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _sqlite_size_label(app: Flask) -> tuple[str, str]:
    dialect = db.engine.dialect.name
    raw_db = db.engine.url.database
    if not raw_db or raw_db == ":memory:":
        return dialect, ":memory: (in-memory)"
    path = Path(raw_db)
    if not path.is_absolute():
        path = Path(app.instance_path) / path
    if not path.is_file():
        return dialect, f"{path.name} (not created)"
    size_bytes = path.stat().st_size
    if size_bytes >= 1024 * 1024:
        return dialect, f"{size_bytes / (1024 * 1024):.2f} MB ({size_bytes} bytes)"
    return dialect, f"{size_bytes / 1024:.1f} KB ({size_bytes} bytes)"


def _recent_redacted_log_lines(app: Flask, *, max_lines: int = 15) -> list[str]:
    """Read tail lines (preferring error/warning entries) from instance log files if present."""
    instance_dir = Path(app.instance_path)
    candidates: list[Path] = []
    for rel in (Path("presence.log"), Path("app.log"), Path("error.log")):
        p = instance_dir / rel
        if p.is_file():
            candidates.append(p)
    logs_dir = instance_dir / "logs"
    if logs_dir.is_dir():
        candidates.extend(sorted(logs_dir.glob("*.log"), key=lambda item: item.stat().st_mtime, reverse=True))

    seen: set[Path] = set()
    lines: list[str] = []
    for path in candidates:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        error_lines = [
            line
            for line in raw_lines
            if any(token in line.upper() for token in ("ERROR", "EXCEPTION", "CRITICAL", "WARNING", "FAIL"))
        ]
        chosen = (error_lines or raw_lines)[-max_lines:]
        for line in chosen:
            lines.append(f"[{path.name}] {redact_sensitive_text(line, app)}")
        if len(lines) >= max_lines:
            break
    return lines[-max_lines:]


def build_diagnostics_summary(app: Flask, *, wait_model: bool = True) -> dict[str, Any]:
    """Assemble an operational diagnostics summary free of secrets and biometric data."""
    if wait_model:
        wait_for_model_load(app, timeout=30)

    model_status = get_model_status(app)
    dialect, db_size = _sqlite_size_label(app)

    counts: dict[str, int | str]
    try:
        counts = {
            "users_total": int(User.query.count()),
            "users_active": int(User.query.filter_by(active=True).count()),
            "kiosks_total": int(Kiosk.query.count()),
            "kiosks_active": int(Kiosk.query.filter_by(active=True).count()),
            "attendance_rows": int(AttendanceRecord.query.count()),
            "face_encoding_rows": int(FaceEncoding.query.count()),
        }
    except (OperationalError, ProgrammingError):
        counts = {
            "users_total": "uninitialized",
            "users_active": "uninitialized",
            "kiosks_total": "uninitialized",
            "kiosks_active": "uninitialized",
            "attendance_rows": "uninitialized",
            "face_encoding_rows": "uninitialized",
        }

    settings_snapshot = {
        key: get_setting(key, app.config.get(key))
        for key in EDITABLE_SETTING_KEYS
    }
    runtime_policy = {
        "RECOGNIZER_BACKEND": app.config.get("RECOGNIZER_BACKEND"),
        "FACE_MODEL": app.config.get("FACE_MODEL"),
        "FACE_DET_SIZE": app.config.get("FACE_DET_SIZE"),
        "ORT_INTRA_OP_THREADS": app.config.get("ORT_INTRA_OP_THREADS"),
        "RECOGNIZE_MAX_DIMENSION": app.config.get("RECOGNIZE_MAX_DIMENSION"),
        "STATE_STORE": app.config.get("STATE_STORE"),
        "MATCH_THRESHOLD": app.config.get("MATCH_THRESHOLD"),
        "MATCH_MARGIN": app.config.get("MATCH_MARGIN"),
        "SAME_PERSON_THRESHOLD": app.config.get("SAME_PERSON_THRESHOLD"),
        "USER_DATA_DELETE_MODE": app.config.get("USER_DATA_DELETE_MODE"),
    }

    secret_key = str(app.config.get("SECRET_KEY", "") or "").strip()
    cron_secret = str(app.config.get("CRON_SECRET", "") or "").strip()
    try:
        resolve_fernet_key(app.config.get("FERNET_KEY"))
        fernet_ok = True
    except (EncryptionConfigurationError, UnicodeError):
        fernet_ok = False

    secret_flags = {
        "SECRET_KEY_configured": bool(secret_key and not secret_key.startswith(("replace-with-", "dev-insecure-"))),
        "FERNET_KEY_valid": fernet_ok,
        "CRON_SECRET_configured": bool(cron_secret and not cron_secret.startswith("replace-with-")),
        "SMTP_HOST_configured": bool(str(app.config.get("SMTP_HOST", "") or "").strip()),
    }

    return {
        "generated_at": now_karachi().isoformat(),
        "app_version": APP_VERSION,
        "flask_env": "testing" if app.config.get("TESTING") else ("development" if app.debug else "production"),
        "python_version": platform.python_version(),
        "os": platform.platform(),
        "face_model": str(app.config.get("FACE_MODEL", "buffalo_l")),
        "model_state": model_status.get("state"),
        "model_message": model_status.get("message"),
        "db_dialect": dialect,
        "db_size": db_size,
        "counts": counts,
        "settings": settings_snapshot,
        "runtime_policy": runtime_policy,
        "secret_flags": secret_flags,
        "recent_error_logs": _recent_redacted_log_lines(app),
    }


def format_diagnostics_summary(summary: dict[str, Any]) -> str:
    """Format diagnostics summary into clean copy-pasteable support text."""
    lines = [
        "Presence Support Diagnostics Summary",
        "=" * 60,
        f"Generated At       : {summary['generated_at']}",
        f"App Version        : {summary['app_version']} ({summary['flask_env']})",
        f"Python / OS        : {summary['python_version']} | {summary['os']}",
        f"FACE_MODEL / State : {summary['face_model']} ({summary['model_state']}) - {summary['model_message']}",
        f"Database           : {summary['db_dialect']} | size={summary['db_size']}",
        "",
        "Row Counts",
        f"  Users            : {summary['counts']['users_total']} total ({summary['counts']['users_active']} active)",
        f"  Kiosks           : {summary['counts']['kiosks_total']} total ({summary['counts']['kiosks_active']} active)",
        f"  Attendance rows  : {summary['counts']['attendance_rows']}",
        f"  Face encodings   : {summary['counts']['face_encoding_rows']}",
        "",
        "Effective Settings (secrets excluded)",
    ]
    for key, val in summary["settings"].items():
        lines.append(f"  {key:<28}: {val}")
    for key, val in summary["runtime_policy"].items():
        lines.append(f"  {key:<28}: {val}")
    lines.append("")
    lines.append("Credential Readiness (boolean only)")
    for key, val in summary["secret_flags"].items():
        lines.append(f"  {key:<28}: {'yes' if val else 'no'}")
    lines.append("")
    lines.append("Recent Error Log Lines (secrets & biometrics redacted)")
    if summary["recent_error_logs"]:
        for entry in summary["recent_error_logs"]:
            lines.append(f"  {entry}")
    else:
        lines.append("  No log file found on disk (application logs errors to stderr/WSGI output).")
    return "\n".join(lines)
