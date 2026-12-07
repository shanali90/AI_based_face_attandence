"""Pytest fixtures for Presence Phase 1 test suite."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from cryptography.fernet import Fernet
from flask.testing import FlaskClient

from app import create_app
from app.extensions import db
from app.services.seed import seed_first_admin


class HTTPSFlaskClient(FlaskClient):
    """Test client defaulting to HTTPS so Secure cookies and HSTS are exercised."""

    def open(self, *args, **kwargs):
        kwargs.setdefault("base_url", "https://localhost")
        return super().open(*args, **kwargs)


@dataclass(frozen=True, slots=True)
class SeededAdminInfo:
    id: int
    username: str
    role: str
    password: str


@pytest.fixture()
def fernet_key() -> str:
    """Return a fresh valid Fernet key for each test."""
    return Fernet.generate_key().decode("ascii")


@pytest.fixture()
def app(fernet_key: str):
    """Create an isolated Flask application with an in-memory SQLite database."""
    application = create_app(
        "testing",
        config_overrides={
            "FERNET_KEY": fernet_key,
        },
    )
    application.test_client_class = HTTPSFlaskClient
    with application.app_context():
        db.create_all()
    yield application
    with application.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    """Return an HTTPS-emulating Flask test client."""
    test_client = app.test_client()
    test_client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    return test_client


@pytest.fixture()
def seeded_admin(app) -> SeededAdminInfo:
    """Create and return the initial superadmin metadata plus plaintext password."""
    password = "TestAdminPassword!123"
    with app.app_context():
        admin, created = seed_first_admin(
            username="admin",
            password=password,
            role="superadmin",
        )
        assert created is True
        return SeededAdminInfo(
            id=admin.id,
            username=admin.username,
            role=admin.role,
            password=password,
        )


def fetch_csrf_token(client) -> str:
    """Request a session-bound CSRF token from /auth/csrf-token."""
    resp = client.get("/auth/csrf-token")
    assert resp.status_code == 200
    return resp.get_json()["csrf_token"]
