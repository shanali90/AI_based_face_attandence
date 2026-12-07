"""Development and WSGI entry point for Presence."""

from __future__ import annotations

import os

from app import create_app
from app.extensions import db

app = create_app()

if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    debug = os.getenv("FLASK_DEBUG", "0") == "1"
    app.run(
        host="127.0.0.1",
        port=int(os.getenv("PORT", "5000")),
        debug=debug,
        use_reloader=False,
    )
