"""Tests for authentication, Argon2 hashing, CSRF, cookies, lockout, and security headers."""

from __future__ import annotations

from cryptography.fernet import Fernet

from app import create_app
from app.extensions import db
from app.models.admin import Admin
from app.models.audit_log import AuditLog
from app.services.security import hash_password, verify_password
from app.services.seed import seed_first_admin
from app.timezone import KARACHI_TZ
from seed import main as seed_main
from tests.conftest import fetch_csrf_token


def test_argon2_hashing_and_verification(app):
    with app.app_context():
        password = "CorrectHorseBatteryStaple!2026"
        hash_one = hash_password(password)
        hash_two = hash_password(password)

        assert hash_one.startswith("$argon2id$")
        assert hash_two.startswith("$argon2id$")
        assert hash_one != hash_two
        assert password not in hash_one

        assert verify_password(hash_one, password) is True
        assert verify_password(hash_one, "wrong-password") is False
        assert verify_password("not-a-valid-hash", password) is False


def test_seed_first_admin_is_idempotent_and_records_karachi_audit(app):
    with app.app_context():
        admin_1, created_1 = seed_first_admin("firstadmin", "StrongPass!123", role="superadmin")
        admin_2, created_2 = seed_first_admin("firstadmin", "DifferentPass!999", role="admin")
        admin_3, created_3 = seed_first_admin("secondadmin", "AnotherPass!999", role="admin")

        assert created_1 is True
        assert created_2 is False
        assert created_3 is False
        assert admin_1.id == admin_2.id == admin_3.id
        assert Admin.query.count() == 1
        assert verify_password(admin_1.password_hash, "StrongPass!123") is True

        audit = AuditLog.query.filter_by(action="admin.seeded").one()
        assert audit.timestamp.tzinfo == KARACHI_TZ


def test_seed_script_cli_creates_admin(tmp_path, monkeypatch):
    db_file = tmp_path / "seed_test.db"
    monkeypatch.setenv("FLASK_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("SECRET_KEY", "seed-script-test-secret-key-32-chars")
    monkeypatch.setenv("FERNET_KEY", Fernet.generate_key().decode("ascii"))

    exit_code = seed_main(["--username", "cliadmin", "--password", "CliAdminPass!123"])
    assert exit_code == 0

    # Re-running is idempotent
    exit_code_again = seed_main(["--username", "cliadmin", "--password", "CliAdminPass!123"])
    assert exit_code_again == 0

    app = create_app("development")
    with app.app_context():
        admins = Admin.query.all()
        assert len(admins) == 1
        assert admins[0].username == "cliadmin"
        assert verify_password(admins[0].password_hash, "CliAdminPass!123") is True
        db.session.remove()
        db.engine.dispose()


def test_csrf_enforced_on_state_changing_endpoints(client, seeded_admin):
    # Missing CSRF token on login -> 400
    resp = client.post(
        "/auth/login",
        json={"username": seeded_admin.username, "password": seeded_admin.password},
    )
    assert resp.status_code == 400
    assert "CSRF" in resp.get_json()["error"]

    # Invalid CSRF token on login -> 400
    resp_bad = client.post(
        "/auth/login",
        json={"username": seeded_admin.username, "password": seeded_admin.password},
        headers={"X-CSRFToken": "invalid-csrf-token"},
    )
    assert resp_bad.status_code == 400

    # Missing CSRF token on /api/recognize -> 400
    resp_api = client.post("/api/recognize", data=b"not-checked-before-csrf")
    assert resp_api.status_code == 400


def test_login_session_cookies_protected_routes_and_logout(client, seeded_admin):
    # Protected routes reject unauthenticated access
    assert client.get("/admin/status").status_code == 401
    assert client.get("/auth/me").status_code == 401

    csrf_token = fetch_csrf_token(client)
    pre_login_cookie = client.get_cookie("presence_session", domain="localhost").value
    login_resp = client.post(
        "/auth/login",
        json={"username": seeded_admin.username, "password": seeded_admin.password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert login_resp.status_code == 200
    body = login_resp.get_json()
    assert body["authenticated"] is True
    assert body["admin"]["username"] == "admin"
    post_login_cookie = client.get_cookie("presence_session", domain="localhost").value
    assert post_login_cookie != pre_login_cookie

    # Verify secure session cookie attributes
    set_cookies = login_resp.headers.getlist("Set-Cookie")
    session_cookies = [c for c in set_cookies if c.startswith("presence_session=")]
    assert session_cookies, f"Expected presence_session cookie, got {set_cookies}"
    cookie_header = session_cookies[-1]
    assert "HttpOnly" in cookie_header
    assert "Secure" in cookie_header
    assert "SameSite=Lax" in cookie_header

    # Protected routes succeed while logged in
    admin_resp = client.get("/admin/status")
    assert admin_resp.status_code == 200
    assert admin_resp.get_json()["timezone"] == "Asia/Karachi"

    me_resp = client.get("/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.get_json()["admin"]["username"] == "admin"

    # Logout without CSRF fails, logout with CSRF clears session
    assert client.post("/auth/logout").status_code == 400
    new_csrf = fetch_csrf_token(client)
    logout_resp = client.post("/auth/logout", headers={"X-CSRFToken": new_csrf})
    assert logout_resp.status_code == 200
    assert logout_resp.get_json()["authenticated"] is False

    # Protected route rejects after logout
    assert client.get("/admin/status").status_code == 401


def test_login_rate_limiting_and_account_lockout(app, client, seeded_admin):
    max_attempts = app.config["LOGIN_MAX_ATTEMPTS"]
    csrf_token = fetch_csrf_token(client)

    for _ in range(max_attempts - 1):
        resp = client.post(
            "/auth/login",
            json={"username": seeded_admin.username, "password": "wrong-password"},
            headers={"X-CSRFToken": csrf_token},
        )
        assert resp.status_code == 401

    # Attempt reaching threshold triggers lockout -> 429
    locked_resp = client.post(
        "/auth/login",
        json={"username": seeded_admin.username, "password": "wrong-password"},
        headers={"X-CSRFToken": csrf_token},
    )
    assert locked_resp.status_code == 429
    assert int(locked_resp.headers["Retry-After"]) > 0

    # Even the correct password must be rejected during lockout
    still_locked = client.post(
        "/auth/login",
        json={"username": seeded_admin.username, "password": seeded_admin.password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert still_locked.status_code == 429

    # Even from a different IP, account-level DB lockout holds
    client.environ_base["REMOTE_ADDR"] = "10.20.30.40"
    other_ip_csrf = fetch_csrf_token(client)
    other_ip_resp = client.post(
        "/auth/login",
        json={"username": seeded_admin.username, "password": seeded_admin.password},
        headers={"X-CSRFToken": other_ip_csrf},
    )
    assert other_ip_resp.status_code == 429

    with app.app_context():
        admin = db.session.get(Admin, seeded_admin.id)
        assert admin is not None
        assert admin.is_locked() is True
        assert admin.locked_until.tzinfo == KARACHI_TZ

        lock_audit = AuditLog.query.filter_by(action="auth.login.locked").first()
        assert lock_audit is not None
        assert lock_audit.timestamp.tzinfo == KARACHI_TZ


def test_ip_rate_limiting_for_unknown_usernames(app, client):
    max_attempts = app.config["LOGIN_MAX_ATTEMPTS"]
    csrf_token = fetch_csrf_token(client)

    for idx in range(max_attempts - 1):
        resp = client.post(
            "/auth/login",
            json={"username": f"nonexistent_{idx}", "password": "bad"},
            headers={"X-CSRFToken": csrf_token},
        )
        assert resp.status_code == 401

    blocked = client.post(
        "/auth/login",
        json={"username": "nonexistent_final", "password": "bad"},
        headers={"X-CSRFToken": csrf_token},
    )
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_security_headers_present(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "camera=(self)" in resp.headers["Permissions-Policy"]
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    assert resp.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert resp.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert "Strict-Transport-Security" in resp.headers
    assert "no-store" in resp.headers["Cache-Control"]


def test_inactive_admin_cannot_authenticate(app, client, seeded_admin):
    with app.app_context():
        admin = db.session.get(Admin, seeded_admin.id)
        assert admin is not None
        admin.active = False
        db.session.commit()

    csrf_token = fetch_csrf_token(client)
    resp = client.post(
        "/auth/login",
        json={"username": seeded_admin.username, "password": seeded_admin.password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert resp.status_code == 401
    assert client.get("/admin/status").status_code == 401


def test_production_config_requires_explicit_secrets(monkeypatch):
    import pytest

    monkeypatch.setenv("SECRET_KEY", "replace-with-a-64-char-random-secret-key")
    monkeypatch.delenv("FERNET_KEY", raising=False)
    with pytest.raises(RuntimeError):
        create_app("production")
