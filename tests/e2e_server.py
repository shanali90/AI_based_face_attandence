"""Isolated test server used by Playwright; stores its SQLite DB in the temp folder."""

from __future__ import annotations

import atexit
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app
from app.extensions import db
from app.services.demo_seed import seed_demo_data
from app.services.recognizer import FaceDetection, MockRecognizer, l2_normalize
from app.services.seed import seed_first_admin

POSE_CODES = {50: "front", 90: "left", 130: "right", 170: "up", 210: "down"}


def detect_mock_face(image: np.ndarray) -> list[FaceDetection]:
    marker = int(image[4, 4, 2])
    pose_code = min(POSE_CODES, key=lambda value: abs(value - marker))
    pose = POSE_CODES[pose_code]
    identity_code = max(0, min(511, int(image[4, image.shape[1] - 5, 1])))
    nose_x, nose_y = {
        "front": (320.0, 225.0),
        "left": (356.0, 225.0),
        "right": (284.0, 225.0),
        "up": (320.0, 198.0),
        "down": (320.0, 252.0),
    }[pose]
    landmarks = np.array(
        [
            [260.0, 180.0],
            [380.0, 180.0],
            [nose_x, nose_y],
            [278.0, 300.0],
            [362.0, 300.0],
        ],
        dtype=np.float32,
    )
    embedding = np.zeros(512, dtype=np.float32)
    embedding[identity_code] = 1.0
    return [
        FaceDetection(
            bbox=(50, 40, 590, 440),
            det_score=0.99,
            embedding=l2_normalize(embedding),
            landmarks=landmarks,
        )
    ]

password = os.environ.get("PRESENCE_E2E_PASSWORD", "")
if not password:
    raise RuntimeError("PRESENCE_E2E_PASSWORD is required to start the browser test server.")

with tempfile.NamedTemporaryFile(prefix="presence-playwright-", suffix=".db", delete=False) as database_file:
    database_path = database_file.name
database_uri = "sqlite:///" + database_path.replace("\\", "/")

app = create_app(
    "testing",
    config_overrides={
        "SQLALCHEMY_DATABASE_URI": database_uri,
        "SESSION_COOKIE_SECURE": False,
        "FERNET_KEY": Fernet.generate_key().decode("ascii"),
    },
)

with app.app_context():
    db.create_all()
    seed_first_admin("e2e-admin", password, role="superadmin")
    seed_demo_data()
    app.extensions["recognizer"] = MockRecognizer(detector_fn=detect_mock_face)


def cleanup_database() -> None:
    with app.app_context():
        db.session.remove()
        db.engine.dispose()
    if os.path.exists(database_path):
        os.remove(database_path)


atexit.register(cleanup_database)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5180, debug=False, use_reloader=False, threaded=True)
