"""Authentication blueprint for Presence admin sessions."""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request
from flask_wtf.csrf import generate_csrf

from app.services.audit import record_audit
from app.services.security import (
    admin_required,
    authenticate_admin,
    login_admin_session,
    logout_admin_session,
)

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


@auth_bp.get("/csrf-token")
def get_csrf_token():
    """Return a CSRF token bound to the current session cookie."""
    token = generate_csrf()
    return jsonify({"csrf_token": token}), 200


@auth_bp.post("/login")
def login():
    """Authenticate an administrator using Argon2id and rate-limited lockout."""
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form

    username = str(payload.get("username", "")).strip()
    password = str(payload.get("password", ""))

    if not username or not password:
        return jsonify({"error": "Username and password are required."}), 400

    result = authenticate_admin(username=username, password=password)
    if not result.success or result.admin is None:
        response = jsonify({"error": result.error})
        if result.locked and result.retry_after > 0:
            response.headers["Retry-After"] = str(result.retry_after)
        return response, result.status_code

    login_admin_session(result.admin)
    return (
        jsonify(
            {
                "authenticated": True,
                "admin": {
                    "id": result.admin.id,
                    "username": result.admin.username,
                    "role": result.admin.role,
                },
            }
        ),
        200,
    )


@auth_bp.post("/logout")
@admin_required
def logout():
    """Log out the current authenticated administrator."""
    admin = g.current_admin
    record_audit(
        actor=f"admin:{admin.username}",
        action="auth.logout",
        target=f"admin:{admin.id}",
        commit=True,
    )
    logout_admin_session()
    return jsonify({"authenticated": False}), 200


@auth_bp.get("/me")
@admin_required
def current_admin():
    """Return metadata for the currently authenticated administrator."""
    admin = g.current_admin
    return (
        jsonify(
            {
                "admin": {
                    "id": admin.id,
                    "username": admin.username,
                    "role": admin.role,
                    "last_login_at": (
                        admin.last_login_at.isoformat() if admin.last_login_at else None
                    ),
                }
            }
        ),
        200,
    )
