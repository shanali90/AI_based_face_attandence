"""Kiosk blueprint serving the live camera attendance terminal UI and status check."""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, render_template, request

from app.time_format import get_time_format
from app.timezone import KARACHI_TZ_NAME, now_karachi

kiosk_bp = Blueprint("kiosk", __name__, url_prefix="/kiosk")


@kiosk_bp.get("", strict_slashes=False)
@kiosk_bp.get("/", strict_slashes=False)
def kiosk_page():
    """Serve the kiosk camera terminal UI."""
    is_dev_or_test = bool(current_app.debug or current_app.testing)
    mock_mode = is_dev_or_test and request.args.get("mock") == "1"
    initial_mock_state = request.args.get("state", "no_face") if mock_mode else ""
    return (
        render_template(
            "kiosk/index.html",
            mock_mode=mock_mode,
            initial_mock_state=initial_mock_state,
            streak_required=int(current_app.config.get("STREAK_REQUIRED", 3)),
            liveness_timeout=float(current_app.config.get("LIVENESS_TIMEOUT_SECONDS", 6.0)),
            max_dimension=int(current_app.config.get("RECOGNIZE_MAX_DIMENSION", 640)),
            time_format=get_time_format(),
        ),
        200,
    )


@kiosk_bp.get("/status")
def kiosk_status():
    """Return kiosk readiness and Asia/Karachi server timestamp."""
    return (
        jsonify(
            {
                "service": "kiosk",
                "status": "ready",
                "timezone": KARACHI_TZ_NAME,
                "time_format": get_time_format(),
                "server_time": now_karachi().isoformat(),
            }
        ),
        200,
    )
