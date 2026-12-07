from __future__ import annotations

import sqlite3
from datetime import timedelta

from cryptography.fernet import Fernet
from flask import abort

from app import create_app
from app.extensions import db
from app.models.unknown_event import UnknownEvent
from app.timezone import now_karachi


def _app_with_database(database_path, key: str, config_name: str = "testing", **overrides):
    uri = "sqlite:///" + str(database_path).replace("\\", "/")
    return create_app(
        config_name,
        config_overrides={
            "SQLALCHEMY_DATABASE_URI": uri,
            "FERNET_KEY": key,
            **overrides,
        },
    )


def test_public_health_is_minimal_and_admin_health_is_protected(client, seeded_admin):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert set(health.get_json()) == {"status", "model_ready"}
    assert health.get_json()["model_ready"] is True
    assert client.get("/admin/health").status_code == 401
    with client.session_transaction() as browser_session:
        browser_session["admin_id"] = seeded_admin.id
    admin_health = client.get("/admin/health")
    assert admin_health.status_code == 200
    assert {
        "model_ready",
        "database_size_bytes",
        "last_kiosk_heartbeat",
        "latest_cron_run",
    } == set(admin_health.get_json())


def test_friendly_error_pages_do_not_expose_exception_details(app, client, caplog):
    app.config["PROPAGATE_EXCEPTIONS"] = False

    @app.get("/_test/forbidden")
    def forbidden_page():
        abort(403)

    @app.get("/_test/rate-limited")
    def rate_limited_page():
        abort(429)

    @app.get("/_test/raises")
    def raises_error():
        raise RuntimeError("private traceback detail")

    for path, status, expected in (
        ("/_missing", 404, "Page not found"),
        ("/_test/forbidden", 403, "Access not allowed"),
        ("/_test/rate-limited", 429, "Please wait a moment"),
    ):
        response = client.get(path)
        assert response.status_code == status
        assert expected in response.get_data(as_text=True)
    failed = client.get("/_test/raises")
    assert failed.status_code == 500
    assert "Something went wrong" in failed.get_data(as_text=True)
    assert "private traceback detail" not in failed.get_data(as_text=True)
    assert "RuntimeError: private traceback detail" in caplog.text


def test_security_check_passes_for_production_configuration():
    key = Fernet.generate_key().decode("ascii")
    app = create_app(
        "production",
        config_overrides={
            "SECRET_KEY": "production-test-secret-" + ("s" * 40),
            "FERNET_KEY": key,
            "RECOGNIZER_BACKEND": "mock",
        },
    )
    result = app.test_cli_runner().invoke(args=["security-check"])
    assert result.exit_code == 0, result.output
    assert all(line.startswith("PASS ") for line in result.output.splitlines())
    assert "FERNET_KEY" in result.output
    client = app.test_client()
    csrf = client.get("/auth/csrf-token", base_url="https://localhost").get_json()[
        "csrf_token"
    ]
    hidden_debug_route = client.post(
        "/api/debug/pose-calibration",
        json={"axis": "yaw"},
        headers={"X-CSRFToken": csrf},
        base_url="https://localhost",
    )
    assert hidden_debug_route.status_code == 404


def test_face_model_name_is_configurable(app):
    from app.services.recognizer import InsightFaceRecognizer, build_recognizer

    app.config.update(RECOGNIZER_BACKEND="insightface", FACE_MODEL="buffalo_s")
    recognizer = build_recognizer(app)
    assert isinstance(recognizer, InsightFaceRecognizer)
    assert recognizer.model_name == "buffalo_s"


def test_backup_db_creates_timestamped_sqlite_copy(tmp_path):
    key = Fernet.generate_key().decode("ascii")
    app = _app_with_database(tmp_path / "source.db", key)
    with app.app_context():
        db.create_all()
    result = app.test_cli_runner().invoke(
        args=["backup-db", "--output-dir", str(tmp_path / "backups")]
    )
    assert result.exit_code == 0, result.output
    backups = list((tmp_path / "backups").glob("presence-*.sqlite3"))
    assert len(backups) == 1
    connection = sqlite3.connect(str(backups[0]))
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    finally:
        connection.close()
    assert "users" in tables
    assert "registration_sessions" in tables


def test_purge_unknown_events_deletes_only_older_events(app):
    cutoff_old = now_karachi() - timedelta(days=40)
    with app.app_context():
        db.session.add_all(
            [
                UnknownEvent(timestamp=cutoff_old, last_seen_at=cutoff_old),
                UnknownEvent(timestamp=now_karachi(), last_seen_at=now_karachi()),
            ]
        )
        db.session.commit()
    result = app.test_cli_runner().invoke(args=["purge-unknown-events", "--days", "30"])
    assert result.exit_code == 0, result.output
    assert "Purged 1 unknown events" in result.output
    with app.app_context():
        assert UnknownEvent.query.count() == 1
