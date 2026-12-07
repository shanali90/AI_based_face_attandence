"""Flask application factory for Presence."""

from __future__ import annotations

import os
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import click
from flask import Flask, abort, jsonify, render_template, request
from flask_wtf.csrf import CSRFError
from werkzeug.exceptions import HTTPException

from app.blueprints import register_blueprints
from app.config import CONFIG_MAP
from app.extensions import db, init_extensions
from app.models.unknown_event import UnknownEvent
from app.services.attendance import mark_absent_for_date
from app.services.benchmark import format_benchmark_report, run_recognition_benchmark
from app.services.calibration import build_calibration_report, format_calibration_report
from app.services.diagnostics import build_diagnostics_summary, format_diagnostics_summary
from app.services.encryption import EncryptionConfigurationError, resolve_fernet_key
from app.services.enrollment_integrity import check_all_user_enrollments
from app.services.model_loader import start_model_loader, wait_for_model_load
from app.services.pose_conventions import load_pose_calibration
from app.services.security import apply_security_headers
from app.services.seed import seed_first_admin
from app.services.settings import capture_settings_defaults
from app.time_format import get_time_format
from app.timezone import now_karachi


def _validate_production_secrets(app: Flask) -> None:
    secret_key = str(app.config.get("SECRET_KEY", "")).strip()
    if (
        len(secret_key) < 32
        or secret_key.startswith(("replace-with-", "dev-insecure-"))
    ):
        raise RuntimeError(
            "SECRET_KEY must contain at least 32 characters of random data in production."
        )


def _validate_fernet_key(app: Flask) -> None:
    try:
        resolve_fernet_key(app.config.get("FERNET_KEY"))
    except (EncryptionConfigurationError, UnicodeError) as exc:
        raise RuntimeError(
            "FERNET_KEY is missing or invalid. Generate one with "
            '`python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"` and set FERNET_KEY in .env.'
        ) from exc


def create_app(
    config_name: str | None = None,
    config_overrides: dict[str, Any] | None = None,
) -> Flask:
    """Create and configure the Presence Flask application."""
    resolved_name = (config_name or os.getenv("FLASK_ENV") or "default").strip().lower()
    if resolved_name not in CONFIG_MAP:
        resolved_name = "default"

    app = Flask(__name__)
    app.config.from_object(CONFIG_MAP[resolved_name])

    if resolved_name != "testing":
        if os.getenv("SECRET_KEY"):
            app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]
        if os.getenv("FERNET_KEY"):
            app.config["FERNET_KEY"] = os.environ["FERNET_KEY"]
        if os.getenv("DATABASE_URL"):
            app.config["SQLALCHEMY_DATABASE_URI"] = os.environ["DATABASE_URL"]
        if os.getenv("CRON_SECRET"):
            app.config["CRON_SECRET"] = os.environ["CRON_SECRET"]

    load_pose_calibration(app)

    if config_overrides:
        app.config.update(config_overrides)

    capture_settings_defaults(app)

    if str(app.config.get("STATE_STORE", "memory")).strip().lower() not in {"memory", "db"}:
        raise RuntimeError("STATE_STORE must be either 'memory' or 'db'.")

    if resolved_name != "testing":
        _validate_fernet_key(app)

    if resolved_name == "production" and not app.config.get("TESTING"):
        _validate_production_secrets(app)

    init_extensions(app)

    # Ensure all ORM models are registered with SQLAlchemy metadata.
    from app import models as _models  # noqa: F401

    register_blueprints(app)
    start_model_loader(app)

    @app.context_processor
    def inject_model_ready() -> dict[str, Any]:
        return {
            "model_ready": bool(app.extensions.get("model_ready", False)),
            "time_format": get_time_format(),
        }

    app.after_request(apply_security_headers)

    @app.errorhandler(CSRFError)
    def handle_csrf_error(exc: CSRFError):
        return jsonify({"error": "CSRF token missing or invalid.", "detail": exc.description}), 400

    def render_error(status: int, title: str, message: str):
        if request.path.startswith(("/api", "/auth")):
            return jsonify({"error": message}), status
        return render_template(
            "errors/error.html",
            status=status,
            title=title,
            message=message,
        ), status

    @app.errorhandler(403)
    def handle_forbidden(_exc: HTTPException):
        return render_error(403, "Access not allowed", "You do not have permission to view this page.")

    @app.errorhandler(404)
    def handle_not_found(_exc: HTTPException):
        return render_error(404, "Page not found", "That page may have moved or the address may be incorrect.")

    @app.errorhandler(429)
    def handle_rate_limit(_exc: HTTPException):
        return render_error(429, "Please wait a moment", "Too many requests. Wait briefly, then try again.")

    @app.errorhandler(500)
    def handle_internal_error(exc: HTTPException):
        original = getattr(exc, "original_exception", None)
        if original is not None:
            app.logger.error(
                "Unhandled request exception",
                exc_info=(type(original), original, original.__traceback__),
            )
        return render_error(500, "Something went wrong", "The server could not complete this request. Please try again later.")

    @app.get("/_design")
    def design_system_page():
        """Serve the static design-system showcase in development and testing only."""
        if not (app.debug or app.testing):
            abort(404)
        return render_template("design_system.html"), 200

    _register_cli_commands(app)
    return app


def _register_cli_commands(app: Flask) -> None:
    @app.cli.command("init-db")
    def init_db_command() -> None:
        """Create all database tables."""
        db.create_all()
        click.echo("Initialized Presence database tables.")

    @app.cli.command("seed-admin")
    @click.option("--username", default=lambda: os.getenv("SEED_ADMIN_USERNAME") or None)
    @click.option("--password", default=lambda: os.getenv("SEED_ADMIN_PASSWORD", ""))
    @click.option("--role", default=lambda: os.getenv("SEED_ADMIN_ROLE", "superadmin"))
    def seed_admin_command(username: str, password: str, role: str) -> None:
        """Seed the initial admin user."""
        db.create_all()
        if not username:
            username = click.prompt("Admin username")
        if not password:
            password = click.prompt("Admin password", hide_input=True, confirmation_prompt=True)
        admin, created = seed_first_admin(username=username, password=password, role=role)
        if created:
            click.echo(f"Created initial admin '{admin.username}' with role '{admin.role}'.")
        else:
            click.echo(f"Admin '{admin.username}' already exists; skipping.")

    @app.cli.command("mark-absent")
    @click.option("--date", "date_str", default=None, help="Target date in YYYY-MM-DD (Asia/Karachi).")
    def mark_absent_command(date_str: str | None) -> None:
        """Mark active users without attendance records as absent for the target date."""
        db.create_all()
        target_date = date.fromisoformat(date_str) if date_str else None
        result = mark_absent_for_date(target_date=target_date, actor="cli:mark-absent")
        click.echo(
            f"mark-absent [{result['date']}]: status={result['status']} "
            f"marked_count={result['marked_count']}"
        )

    @app.cli.command("seed-demo")
    def seed_demo_command() -> None:
        """Create synthetic screenshot/demo records without biometric data."""
        if not (app.debug or app.testing):
            raise click.ClickException("seed-demo is available only in development or testing.")
        db.create_all()
        from app.services.demo_seed import seed_demo_data

        result = seed_demo_data()
        click.echo(
            "Seeded demo data: "
            + ", ".join(f"{key}={value}" for key, value in result.items())
            + ". No biometric data was created."
        )

    @app.cli.command("security-check")
    def security_check_command() -> None:
        """Print deployment security configuration checks without exposing secrets."""
        wait_for_model_load(app, timeout=300)
        secret_key = str(app.config.get("SECRET_KEY", "")).strip()
        try:
            resolve_fernet_key(app.config.get("FERNET_KEY"))
            fernet_valid = True
        except (EncryptionConfigurationError, UnicodeError):
            fernet_valid = False
        source_root = Path(__file__).resolve().parent

        def contains_audit_event(relative_path: str, event_name: str) -> bool:
            return event_name in (source_root / relative_path).read_text(encoding="utf-8")

        with app.test_client() as health_client:
            public_health = health_client.get("/api/health").get_json() or {}
        checks = (
            ("Production mode (DEBUG off)", not app.debug and not app.config.get("TESTING")),
            ("Face model ready at startup", bool(app.extensions.get("model_ready"))),
            ("SECRET_KEY configured (32+ characters)", len(secret_key) >= 32),
            ("FERNET_KEY valid", fernet_valid),
            (
                "Secure session cookies",
                bool(app.config.get("SESSION_COOKIE_SECURE"))
                and bool(app.config.get("SESSION_COOKIE_HTTPONLY"))
                and app.config.get("SESSION_COOKIE_SAMESITE") in {"Lax", "Strict"},
            ),
            ("CSRF enabled", bool(app.config.get("WTF_CSRF_ENABLED"))),
            ("Security headers enabled", bool(app.config.get("SECURITY_HEADERS_ENABLED"))),
            (
                "SQL parameter values hidden from engine logs",
                bool(app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {}).get("hide_parameters")),
            ),
            (
                "Login rate limiting enabled",
                int(app.config.get("LOGIN_MAX_ATTEMPTS", 0)) > 0
                and int(app.config.get("LOGIN_WINDOW_SECONDS", 0)) > 0,
            ),
            (
                "Kiosk rate limiting enabled",
                int(app.config.get("KIOSK_RATE_LIMIT_MAX_REQUESTS", 0)) > 0
                and int(app.config.get("KIOSK_RATE_LIMIT_WINDOW_SECONDS", 0)) > 0
                and int(app.config.get("RECOGNIZE_MAX_FRAME_BYTES", 0)) > 0,
            ),
            (
                "Registration preview rate limiting enabled",
                int(app.config.get("POSE_PREVIEW_MAX_REQUESTS", 0)) > 0
                and float(app.config.get("POSE_PREVIEW_WINDOW_SECONDS", 0)) > 0
            ),
            (
                "No default admin credentials configured",
                not app.config.get("DEFAULT_ADMIN_USERNAME")
                and not app.config.get("DEFAULT_ADMIN_PASSWORD"),
            ),
            (
                "Public health response contains no biometric fields",
                set(public_health) == {"status", "model_ready"},
            ),
            (
                "Successful login is audit-logged",
                contains_audit_event("services/security.py", "auth.login.success"),
            ),
            (
                "Manual attendance edits are audit-logged",
                contains_audit_event("services/attendance.py", "attendance.manual_update"),
            ),
            (
                "Biometric deletion is audit-logged",
                contains_audit_event("services/registration.py", "user.data_deleted"),
            ),
            (
                "Report exports are audit-logged",
                contains_audit_event("blueprints/api.py", "report.export"),
            ),
            (
                "Kiosk creation and revocation are audit-logged",
                contains_audit_event("services/kiosk.py", "kiosk.created")
                and contains_audit_event("services/kiosk.py", "kiosk.revoked"),
            ),
            (
                "Debug-only calibration is hidden",
                not app.debug
                and any(
                    rule.rule == "/api/debug/pose-calibration"
                    for rule in app.url_map.iter_rules()
                ),
            ),
        )
        failed = False
        for label, passed in checks:
            click.echo(f"{'PASS' if passed else 'FAIL'} {label}")
            failed = failed or not passed
        if failed:
            raise click.exceptions.Exit(1)

    @app.cli.command("backup-db")
    @click.option(
        "--output-dir",
        type=click.Path(path_type=Path, file_okay=False, dir_okay=True),
        default=None,
        help="Backup directory (default: instance/backups).",
    )
    def backup_db_command(output_dir: Path | None) -> None:
        """Create a consistent timestamped SQLite database backup."""
        if db.engine.dialect.name != "sqlite":
            raise click.ClickException("backup-db currently supports SQLite databases only.")
        source_path = db.engine.url.database
        if not source_path or source_path == ":memory:":
            raise click.ClickException("The configured SQLite database has no file to back up.")
        source_path = Path(source_path)
        if not source_path.is_absolute():
            source_path = Path(app.instance_path) / source_path
        if not source_path.is_file():
            raise click.ClickException(f"SQLite database file was not found: {source_path}")
        directory = output_dir or (Path(app.instance_path) / "backups")
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = now_karachi().strftime("%Y%m%d-%H%M%S")
        backup_path = directory / f"presence-{timestamp}.sqlite3"
        source = sqlite3.connect(str(source_path))
        destination = sqlite3.connect(str(backup_path))
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        click.echo(f"SQLite backup created: {backup_path}")

    @app.cli.command("purge-unknown-events")
    @click.option("--days", type=click.IntRange(min=1), required=True)
    def purge_unknown_events_command(days: int) -> None:
        """Delete unknown-face event metadata older than the retention period."""
        cutoff = now_karachi() - timedelta(days=days)
        deleted = UnknownEvent.query.filter(UnknownEvent.timestamp < cutoff).delete(
            synchronize_session=False
        )
        db.session.commit()
        click.echo(f"Purged {deleted} unknown events older than {days} days.")

    @app.cli.command("check-enrollments")
    def check_enrollments_command() -> None:
        """Verify stored face embeddings per user belong to a single identity."""
        db.create_all()
        checks = check_all_user_enrollments()
        if not checks:
            click.echo("No users found.")
            return

        name_w = max(len("User"), *(len(c.name) for c in checks))
        emp_w = max(len("Employee ID"), *(len(c.employee_id) for c in checks))
        sim_w = len("Min Similarity")
        header = f"{'User':<{name_w}}  {'Employee ID':<{emp_w}}  {'Min Similarity':<{sim_w}}  Status"
        click.echo(header)
        click.echo("-" * len(header))
        for item in checks:
            sim_str = f"{item.min_similarity:.4f}" if item.min_similarity is not None else "N/A"
            status_str = "MIXED (needs re-enrollment)" if item.is_mixed else "OK"
            click.echo(
                f"{item.name:<{name_w}}  {item.employee_id:<{emp_w}}  {sim_str:<{sim_w}}  {status_str}"
            )

    @app.cli.command("benchmark-recognition")
    def benchmark_recognition_command() -> None:
        """Benchmark warm-up, detect+embed, gallery matching, and /api/recognize latency."""
        report = run_recognition_benchmark(app)
        click.echo(format_benchmark_report(report))

    @app.cli.command("calibration-report")
    def calibration_report_command() -> None:
        """Compute genuine vs impostor similarity distributions from stored embeddings only."""
        report = build_calibration_report(app)
        click.echo(format_calibration_report(report))

    @app.cli.command("diagnostics")
    def diagnostics_command() -> None:
        """Print a safe support summary excluding secrets and biometric data."""
        summary = build_diagnostics_summary(app)
        click.echo(format_diagnostics_summary(summary))
