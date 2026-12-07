"""Blueprint registration package for Presence."""

from flask import Flask

from app.blueprints.admin import admin_bp
from app.blueprints.api import api_bp
from app.blueprints.auth import auth_bp
from app.blueprints.kiosk import kiosk_bp


def register_blueprints(app: Flask) -> None:
    """Register all modular blueprints on the Flask application."""
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(kiosk_bp)
    app.register_blueprint(api_bp)


__all__ = [
    "admin_bp",
    "api_bp",
    "auth_bp",
    "kiosk_bp",
    "register_blueprints",
]
