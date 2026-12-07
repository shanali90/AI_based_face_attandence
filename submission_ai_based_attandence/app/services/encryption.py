"""Fernet encryption service for biometric facial embeddings.

Raw images are never persisted; only serialized, L2-normalized embedding
vectors encrypted with a Fernet symmetric key from configuration (.env) are
stored in the database.
"""

from __future__ import annotations

import os
import struct
from collections.abc import Sequence

import numpy as np
from cryptography.fernet import Fernet
from flask import current_app, has_app_context

_PAYLOAD_MAGIC = b"PRS1"
_HEADER_FORMAT = "<4sI"
_HEADER_SIZE = struct.calcsize(_HEADER_FORMAT)

_PLACEHOLDER_PREFIX = "replace-with-"


class EncryptionError(Exception):
    """Base error for biometric encryption failures."""


class EncryptionConfigurationError(EncryptionError, ValueError):
    """Raised when FERNET_KEY is missing or malformed."""


def generate_fernet_key() -> str:
    """Generate a new URL-safe base64-encoded 32-byte Fernet key."""
    return Fernet.generate_key().decode("ascii")


def resolve_fernet_key(explicit_key: str | bytes | None = None) -> bytes:
    """Resolve and validate the Fernet key from explicit arg, app config, or env."""
    raw_key: str | bytes | None = explicit_key
    if raw_key is None and has_app_context():
        raw_key = current_app.config.get("FERNET_KEY")
    if not raw_key:
        raw_key = os.getenv("FERNET_KEY")

    if not raw_key:
        raise EncryptionConfigurationError(
            "FERNET_KEY is not configured. Set a valid Fernet key in .env."
        )

    if isinstance(raw_key, str):
        raw_str = raw_key.strip()
        if not raw_str or raw_str.startswith(_PLACEHOLDER_PREFIX):
            raise EncryptionConfigurationError(
                "FERNET_KEY is missing or still set to a placeholder value."
            )
        key_bytes = raw_str.encode("ascii")
    elif isinstance(raw_key, (bytes, bytearray)):
        key_bytes = bytes(raw_key)
    else:
        raise EncryptionConfigurationError("FERNET_KEY must be str or bytes.")

    try:
        # Instantiating Fernet validates exact 32-byte urlsafe base64 format.
        Fernet(key_bytes)
    except Exception as exc:
        raise EncryptionConfigurationError("FERNET_KEY is not a valid Fernet key.") from exc

    return key_bytes


def _get_fernet(explicit_key: str | bytes | None = None) -> Fernet:
    return Fernet(resolve_fernet_key(explicit_key))


def encrypt_embedding(
    embedding: Sequence[float] | np.ndarray,
    key: str | bytes | None = None,
) -> bytes:
    """Serialize a 1-D float embedding vector and encrypt it with Fernet."""
    vector = np.asarray(embedding, dtype="<f4")
    if vector.ndim != 1 or vector.size == 0:
        raise ValueError("Face embedding must be a non-empty 1-D vector.")
    if not np.all(np.isfinite(vector)):
        raise ValueError("Face embedding contains non-finite values (NaN or Inf).")

    header = struct.pack(_HEADER_FORMAT, _PAYLOAD_MAGIC, int(vector.size))
    payload = header + vector.tobytes()
    return _get_fernet(key).encrypt(payload)


def decrypt_embedding(
    encrypted_blob: bytes | bytearray | memoryview | str,
    key: str | bytes | None = None,
) -> np.ndarray:
    """Decrypt a Fernet-encrypted embedding blob into a float32 NumPy vector."""
    if isinstance(encrypted_blob, str):
        token = encrypted_blob.encode("ascii")
    elif isinstance(encrypted_blob, (bytes, bytearray, memoryview)):
        token = bytes(encrypted_blob)
    else:
        raise TypeError("encrypted_blob must be bytes-like or ASCII string.")

    if not token:
        raise ValueError("encrypted_blob cannot be empty.")

    payload = _get_fernet(key).decrypt(token)

    if len(payload) < _HEADER_SIZE:
        raise EncryptionError("Decrypted embedding payload is truncated.")

    magic, dim = struct.unpack(_HEADER_FORMAT, payload[:_HEADER_SIZE])
    if magic != _PAYLOAD_MAGIC:
        raise EncryptionError("Decrypted embedding payload has invalid magic header.")

    expected_bytes = _HEADER_SIZE + dim * 4
    if dim == 0 or len(payload) != expected_bytes:
        raise EncryptionError("Decrypted embedding payload length mismatch.")

    return np.frombuffer(payload[_HEADER_SIZE:], dtype="<f4").copy()
