"""Audit logging helper recording actions with Asia/Karachi timestamps."""

from __future__ import annotations

import json
from typing import Any

from flask import has_request_context, request

from app.extensions import db
from app.models.audit_log import AuditLog
from app.timezone import now_karachi


def get_client_ip() -> str | None:
    """Return the direct client IP address when inside a Flask request context."""
    if not has_request_context():
        return None
    return request.remote_addr


def record_audit(
    actor: str,
    action: str,
    target: str | None = None,
    ip: str | None = None,
    details: dict[str, Any] | str | None = None,
    commit: bool = False,
) -> AuditLog:
    """Create an AuditLog entry timestamped in Asia/Karachi."""
    serialized_details: str | None
    if isinstance(details, dict):
        serialized_details = json.dumps(details, sort_keys=True, default=str)
    else:
        serialized_details = details

    entry = AuditLog(
        actor=actor,
        action=action,
        target=target,
        ip=ip if ip is not None else get_client_ip(),
        details=serialized_details,
        timestamp=now_karachi(),
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry
