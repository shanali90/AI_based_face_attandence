"""Tests for Fernet encryption of face embeddings and zero raw-photo storage."""

from __future__ import annotations

import numpy as np
import pytest
from cryptography.fernet import Fernet, InvalidToken

from app import create_app
from app.extensions import db
from app.models.face_encoding import FaceEncoding
from app.models.user import User
from app.services.encryption import (
    EncryptionConfigurationError,
    decrypt_embedding,
    encrypt_embedding,
    generate_fernet_key,
)
from app.timezone import now_karachi


def test_fernet_encrypt_decrypt_roundtrip_and_non_deterministic_ciphertext(app):
    with app.app_context():
        rng = np.random.default_rng(42)
        embedding = rng.standard_normal(512).astype(np.float32)

        blob_1 = encrypt_embedding(embedding)
        blob_2 = encrypt_embedding(embedding)

        assert isinstance(blob_1, bytes)
        assert blob_1 != blob_2
        assert embedding.tobytes() not in blob_1

        recovered = decrypt_embedding(blob_1)
        assert recovered.dtype == np.float32
        assert recovered.shape == (512,)
        assert np.array_equal(recovered, embedding)


def test_decrypt_rejects_wrong_key_and_tampered_ciphertext(app):
    with app.app_context():
        embedding = np.linspace(-1.0, 1.0, 512, dtype=np.float32)
        blob = encrypt_embedding(embedding)

        wrong_key = generate_fernet_key()
        with pytest.raises(InvalidToken):
            decrypt_embedding(blob, key=wrong_key)

        tampered = bytearray(blob)
        tampered[-1] ^= 0xFF
        with pytest.raises(InvalidToken):
            decrypt_embedding(bytes(tampered))


def test_missing_or_invalid_fernet_key_fails_loudly(app, monkeypatch):
    monkeypatch.delenv("FERNET_KEY", raising=False)
    with app.app_context():
        app.config["FERNET_KEY"] = ""
        with pytest.raises(EncryptionConfigurationError):
            encrypt_embedding([0.1, 0.2, 0.3])

        app.config["FERNET_KEY"] = "replace-with-32-byte-urlsafe-base64-fernet-key"
        with pytest.raises(EncryptionConfigurationError):
            encrypt_embedding([0.1, 0.2, 0.3])

        app.config["FERNET_KEY"] = "not-valid-base64-key"
        with pytest.raises(EncryptionConfigurationError):
            encrypt_embedding([0.1, 0.2, 0.3])


@pytest.mark.parametrize("key", ["", "not-a-valid-key"])
def test_development_app_refuses_to_start_without_valid_fernet_key(monkeypatch, key):
    monkeypatch.delenv("FERNET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="FERNET_KEY is missing or invalid"):
        create_app("development", config_overrides={"FERNET_KEY": key})


def test_encrypt_rejects_invalid_vectors(app):
    with app.app_context():
        with pytest.raises(ValueError):
            encrypt_embedding([])

        with pytest.raises(ValueError):
            encrypt_embedding(np.zeros((2, 256), dtype=np.float32))

        with pytest.raises(ValueError):
            encrypt_embedding(np.array([0.1, np.nan, 0.3], dtype=np.float32))

        with pytest.raises(ValueError):
            encrypt_embedding(np.array([0.1, np.inf, 0.3], dtype=np.float32))


def test_face_encoding_model_persistence_cascade_and_no_raw_photo_columns(app):
    # Verify schema does not contain raw image/photo storage columns
    column_names = set(FaceEncoding.__table__.columns.keys())
    assert column_names == {"id", "user_id", "encrypted_blob", "created_at"}

    with app.app_context():
        user = User(
            name="Mariam Noor",
            employee_id="EMP-401",
            consent_version="v1.0",
            consent_at=now_karachi(),
            active=True,
        )
        db.session.add(user)
        db.session.commit()

        vec = np.arange(512, dtype=np.float32) / 512.0
        enc = FaceEncoding(user_id=user.id, encrypted_blob=encrypt_embedding(vec))
        db.session.add(enc)
        db.session.commit()

        stored = FaceEncoding.query.filter_by(user_id=user.id).one()
        assert isinstance(stored.encrypted_blob, bytes)
        assert np.array_equal(decrypt_embedding(stored.encrypted_blob), vec)

        # Deleting user must cascade-delete encrypted face encodings (GDPR/consent deletion)
        db.session.delete(user)
        db.session.commit()
        assert FaceEncoding.query.filter_by(user_id=user.id).count() == 0
        assert isinstance(Fernet(app.config["FERNET_KEY"].encode("ascii")), Fernet)
