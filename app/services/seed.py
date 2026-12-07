"""Seed helper to create the initial administrator account idempotently."""

from __future__ import annotations

from app.extensions import db
from app.models.admin import VALID_ADMIN_ROLES, Admin
from app.services.audit import record_audit
from app.services.security import hash_password

MIN_ADMIN_PASSWORD_LENGTH = 8


def seed_first_admin(
    username: str,
    password: str,
    role: str = "superadmin",
    *,
    allow_if_any_exists: bool = False,
) -> tuple[Admin, bool]:
    """Create the first Admin record using Argon2id password hashing.

    Returns (admin, created). If an admin already exists (by username, or any
    admin when allow_if_any_exists is False), returns (existing_admin, False)
    without modifying the existing account.
    """
    clean_username = (username or "").strip()
    if not clean_username:
        raise ValueError("Admin username must not be empty.")
    if not password or len(password) < MIN_ADMIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Admin password must be at least {MIN_ADMIN_PASSWORD_LENGTH} characters."
        )
    if role not in VALID_ADMIN_ROLES:
        raise ValueError(f"Invalid role {role!r}; expected one of {VALID_ADMIN_ROLES}.")

    existing_by_name = Admin.query.filter_by(username=clean_username).first()
    if existing_by_name is not None:
        return existing_by_name, False

    if not allow_if_any_exists:
        existing_any = Admin.query.order_by(Admin.id.asc()).first()
        if existing_any is not None:
            return existing_any, False

    admin = Admin(
        username=clean_username,
        password_hash=hash_password(password),
        role=role,
        active=True,
    )
    db.session.add(admin)
    db.session.flush()

    record_audit(
        actor="cli:seed",
        action="admin.seeded",
        target=f"admin:{admin.username}",
        ip="127.0.0.1",
        details={"role": admin.role},
    )
    db.session.commit()
    return admin, True
