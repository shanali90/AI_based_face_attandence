"""Tests for the protected Presence admin page shell."""

from __future__ import annotations

from app.extensions import db
from app.models.admin import Admin
from app.services.security import hash_password
from tests.conftest import fetch_csrf_token


def _login(client, username: str, password: str) -> None:
    response = client.post(
        "/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRFToken": fetch_csrf_token(client)},
    )
    assert response.status_code == 200


def test_login_and_protected_admin_page_routes(client, seeded_admin):
    login_page = client.get("/admin/login")
    assert login_page.status_code == 200
    assert b"Welcome back" in login_page.data
    assert b"TestAdminPassword" not in login_page.data
    assert b"<script src=" in login_page.data
    assert b"<script>" not in login_page.data

    expired = client.get("/admin/attendance")
    assert expired.status_code == 302
    assert "/admin/login?expired=1" in expired.headers["Location"]

    _login(client, seeded_admin.username, seeded_admin.password)
    for path in (
        "/admin/today",
        "/admin/attendance",
        "/admin/people",
        "/admin/people/register",
        "/admin/kiosks",
        "/admin/holidays",
        "/admin/audit",
        "/admin/settings",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert b"Skip to content" in response.data
        assert b"sidebar-nav" in response.data
        assert "default-src 'self'" in response.headers["Content-Security-Policy"]


def test_viewer_cannot_open_registration_wizard(app, client):
    with app.app_context():
        db.session.add(
            Admin(
                username="viewer",
                password_hash=hash_password("ViewerPass!123"),
                role="viewer",
                active=True,
            )
        )
        db.session.commit()

    _login(client, "viewer", "ViewerPass!123")
    response = client.get("/admin/people/register")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/people")
    people_page = client.get("/admin/people")
    assert b'data-read-only="1"' in people_page.data


def test_registration_shell_marks_debug_mode_for_debug_overlay(app, client, seeded_admin):
    _login(client, seeded_admin.username, seeded_admin.password)

    app.debug = False
    production_page = client.get("/admin/people/register")
    assert b'data-debug="0"' in production_page.data

    app.debug = True
    development_page = client.get("/admin/people/register")
    assert b'data-debug="1"' in development_page.data
