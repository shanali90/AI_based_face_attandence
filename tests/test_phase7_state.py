from __future__ import annotations

import json
from collections import deque
from datetime import timedelta

import numpy as np
from cryptography.fernet import Fernet

from app import create_app
from app.extensions import db
from app.models.admin import Admin
from app.models.face_encoding import FaceEncoding
from app.models.recognition_state import RecognitionState as RecognitionStateRecord
from app.models.registration_session import RegistrationSession
from app.services.recognizer import l2_normalize
from app.services.registration import finish_registration, get_registration_store
from app.services.seed import seed_first_admin
from app.services.state_store import (
    DatabaseStateStore,
    KioskRecognitionState,
    LivenessChallenge,
    get_state_store,
)
from app.timezone import now_karachi


def _file_app(database_path, key: str, **overrides):
    uri = "sqlite:///" + str(database_path).replace("\\", "/")
    return create_app(
        "testing",
        config_overrides={
            "SQLALCHEMY_DATABASE_URI": uri,
            "FERNET_KEY": key,
            **overrides,
        },
    )


def test_registration_metadata_survives_app_restart_and_can_finish(tmp_path):
    key = Fernet.generate_key().decode("ascii")
    database_path = tmp_path / "restart.db"
    first_app = _file_app(database_path, key)
    with first_app.app_context():
        db.create_all()
        admin, _ = seed_first_admin(
            username="restart-admin",
            password="RestartPass!123",
            role="superadmin",
        )
        pending = get_registration_store().create(
            admin_id=admin.id,
            name="Restart Person",
            employee_id="RST-001",
            consent_version="v2",
            ttl_seconds=600,
        )
        session_id = pending.session_id
        db.session.commit()
        stored_session = RegistrationSession.query.one()
        assert set(json.loads(stored_session.payload)) == {
            "name",
            "employee_id",
            "consent_version",
            "consent_at",
        }
        assert stored_session.accepted_pose_count == 0
        assert stored_session.baseline_yaw is None
        assert stored_session.baseline_pitch is None
        db.session.remove()
        db.engine.dispose()

    restarted_app = _file_app(database_path, key)
    with restarted_app.app_context():
        db.create_all()
        admin = Admin.query.filter_by(username="restart-admin").one()
        status, pending = get_registration_store().get(session_id)
        assert status == "ok"
        assert pending is not None
        assert pending.name == "Restart Person"
        assert pending.accepted_pose_count == 0

        poses = ("front", "left", "right", "up", "down")
        for index, pose in enumerate(poses):
            embedding = np.zeros(512, dtype=np.float32)
            embedding[0] = 1.0
            if index:
                embedding[index + 10] = 0.05 * index
            get_registration_store().add_pose(
                session_id,
                pose,
                l2_normalize(embedding),
            )
        result = finish_registration(session_id=session_id, admin=admin)
        assert result.status_code == 201
        assert result.payload["encodings_count"] == 5
        assert FaceEncoding.query.count() == 5
        assert RegistrationSession.query.count() == 0
        db.session.remove()
        db.engine.dispose()


def test_registration_session_expires_lazily(tmp_path):
    key = Fernet.generate_key().decode("ascii")
    app = _file_app(tmp_path / "expired.db", key)
    with app.app_context():
        db.create_all()
        admin, _ = seed_first_admin(
            username="expired-admin",
            password="ExpiredPass!123",
            role="superadmin",
        )
        pending = get_registration_store().create(
            admin_id=admin.id,
            name="Expired Person",
            employee_id="EXP-001",
            consent_version="v2",
            ttl_seconds=1,
        )
        db.session.commit()
        db.session.remove()
        status, loaded = get_registration_store().get(
            pending.session_id,
            now=pending.expires_at + timedelta(seconds=1),
        )
        assert status == "expired"
        assert loaded is None
        assert RegistrationSession.query.count() == 0


def test_database_kiosk_state_persists_safe_fields_only(tmp_path):
    key = Fernet.generate_key().decode("ascii")
    database_path = tmp_path / "kiosk-state.db"
    first_app = _file_app(database_path, key, STATE_STORE="db")
    with first_app.app_context():
        db.create_all()
        state = KioskRecognitionState(
            matched_user_id=7,
            streak=2,
            streak_started_at=now_karachi(),
            last_frame_at=now_karachi(),
            recent_frame_hashes=deque(["safe-sha256-hash"]),
            recent_frame_fingerprints=deque([b"not-persisted-frame-data"]),
            challenge=LivenessChallenge(
                challenge_type="turn_left",
                nonce="nonce",
                user_id=7,
                issued_at=now_karachi(),
                deadline=now_karachi() + timedelta(seconds=5),
                baseline_yaw=0.1,
            ),
        )
        store = get_state_store()
        assert isinstance(store, DatabaseStateStore)
        store.set("kiosk:7:session:test", state, ttl_seconds=60)
        db.session.commit()
        assert b"not-persisted-frame-data" not in RecognitionStateRecord.query.one().payload.encode()
        db.session.remove()
        db.engine.dispose()

    restarted_app = _file_app(database_path, key, STATE_STORE="db")
    with restarted_app.app_context():
        restored = get_state_store().get("kiosk:7:session:test")
        assert restored is not None
        assert restored.matched_user_id == 7
        assert restored.streak == 2
        assert list(restored.recent_frame_hashes) == ["safe-sha256-hash"]
        assert list(restored.recent_frame_fingerprints) == []
        assert restored.challenge is not None
        assert restored.challenge.challenge_type == "turn_left"

