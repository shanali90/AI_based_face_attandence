"""StateStore interface and in-memory implementation for kiosk recognition sessions."""

from __future__ import annotations

import json
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from flask import Flask, current_app

from app.extensions import db
from app.models.recognition_state import RecognitionState as RecognitionStateRecord
from app.timezone import now_karachi


@dataclass(slots=True)
class LivenessChallenge:
    """Active challenge-response liveness prompt tied to a single matched user."""

    challenge_type: str  # "turn_left" | "turn_right" | "blink"
    nonce: str
    user_id: int
    issued_at: datetime
    deadline: datetime
    baseline_yaw: float | None = None
    baseline_pitch: float | None = None
    baseline_ear: float | None = None


@dataclass(slots=True)
class KioskRecognitionState:
    """Per-(kiosk, session) temporal confirmation, replay, and liveness state."""

    matched_user_id: int | None = None
    streak: int = 0
    streak_started_at: datetime | None = None
    last_frame_at: datetime | None = None
    recent_frame_hashes: deque[str] = field(default_factory=deque)
    recent_frame_fingerprints: deque[bytes] = field(default_factory=deque)
    challenge: LivenessChallenge | None = None

    def reset_streak(self) -> None:
        """Reset temporal confirmation streak without erasing replay history."""
        self.matched_user_id = None
        self.streak = 0
        self.streak_started_at = None

    def clear_challenge(self) -> None:
        """Clear any active liveness challenge and reset streak."""
        self.challenge = None
        self.reset_streak()


class StateStore(ABC):
    """Abstract state store for per-kiosk recognition sessions."""

    @abstractmethod
    def get(self, key: str) -> KioskRecognitionState | None:
        """Retrieve state for key, or None if missing/expired."""

    @abstractmethod
    def set(
        self,
        key: str,
        state: KioskRecognitionState,
        ttl_seconds: int | None = None,
    ) -> None:
        """Persist state under key with optional TTL."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Remove state for key if present."""


class InMemoryStateStore(StateStore):
    """Thread-safe in-memory StateStore with TTL eviction."""

    _MAX_ENTRIES = 4096

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[KioskRecognitionState, float | None]] = {}

    def _prune_expired_locked(self, now_mono: float) -> None:
        expired = [
            k
            for k, (_, expires_mono) in self._entries.items()
            if expires_mono is not None and now_mono >= expires_mono
        ]
        for k in expired:
            self._entries.pop(k, None)

    def get(self, key: str) -> KioskRecognitionState | None:
        now_mono = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            state, expires_mono = entry
            if expires_mono is not None and now_mono >= expires_mono:
                self._entries.pop(key, None)
                return None
            return state

    def set(
        self,
        key: str,
        state: KioskRecognitionState,
        ttl_seconds: int | None = None,
    ) -> None:
        now_mono = time.monotonic()
        expires_mono = (now_mono + ttl_seconds) if ttl_seconds is not None else None
        with self._lock:
            self._prune_expired_locked(now_mono)
            if key not in self._entries:
                while len(self._entries) >= self._MAX_ENTRIES:
                    self._entries.pop(next(iter(self._entries)), None)
            self._entries[key] = (state, expires_mono)

    def delete(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)


class DatabaseStateStore(StateStore):
    """Persist kiosk counters and replay hashes, never frames or embeddings."""

    @staticmethod
    def _serialize(state: KioskRecognitionState) -> str:
        challenge = state.challenge
        payload = {
            "matched_user_id": state.matched_user_id,
            "streak": state.streak,
            "streak_started_at": (
                state.streak_started_at.isoformat() if state.streak_started_at else None
            ),
            "last_frame_at": state.last_frame_at.isoformat() if state.last_frame_at else None,
            "recent_frame_hashes": list(state.recent_frame_hashes),
            "challenge": (
                {
                    "challenge_type": challenge.challenge_type,
                    "nonce": challenge.nonce,
                    "user_id": challenge.user_id,
                    "issued_at": challenge.issued_at.isoformat(),
                    "deadline": challenge.deadline.isoformat(),
                    "baseline_yaw": challenge.baseline_yaw,
                    "baseline_pitch": challenge.baseline_pitch,
                    "baseline_ear": challenge.baseline_ear,
                }
                if challenge
                else None
            ),
        }
        return json.dumps(payload, separators=(",", ":"), allow_nan=False)

    @staticmethod
    def _deserialize(payload: str) -> KioskRecognitionState:
        values = json.loads(payload)
        challenge_data = values.get("challenge")
        challenge = (
            LivenessChallenge(
                challenge_type=challenge_data["challenge_type"],
                nonce=challenge_data["nonce"],
                user_id=int(challenge_data["user_id"]),
                issued_at=datetime.fromisoformat(challenge_data["issued_at"]),
                deadline=datetime.fromisoformat(challenge_data["deadline"]),
                baseline_yaw=challenge_data.get("baseline_yaw"),
                baseline_pitch=challenge_data.get("baseline_pitch"),
                baseline_ear=challenge_data.get("baseline_ear"),
            )
            if challenge_data
            else None
        )
        return KioskRecognitionState(
            matched_user_id=values.get("matched_user_id"),
            streak=int(values.get("streak", 0)),
            streak_started_at=(
                datetime.fromisoformat(values["streak_started_at"])
                if values.get("streak_started_at")
                else None
            ),
            last_frame_at=(
                datetime.fromisoformat(values["last_frame_at"])
                if values.get("last_frame_at")
                else None
            ),
            recent_frame_hashes=deque(values.get("recent_frame_hashes", [])),
            challenge=challenge,
        )

    def get(self, key: str) -> KioskRecognitionState | None:
        record = db.session.get(RecognitionStateRecord, key)
        if record is None:
            return None
        if record.expires_at is not None and now_karachi() >= record.expires_at:
            db.session.delete(record)
            db.session.flush()
            return None
        return self._deserialize(record.payload)

    def set(
        self,
        key: str,
        state: KioskRecognitionState,
        ttl_seconds: int | None = None,
    ) -> None:
        record = db.session.get(RecognitionStateRecord, key)
        if record is None:
            record = RecognitionStateRecord(key=key, payload="")
            db.session.add(record)
        record.payload = self._serialize(state)
        record.expires_at = (
            now_karachi() + timedelta(seconds=ttl_seconds)
            if ttl_seconds is not None
            else None
        )
        db.session.flush()

    def delete(self, key: str) -> None:
        record = db.session.get(RecognitionStateRecord, key)
        if record is not None:
            db.session.delete(record)
            db.session.flush()


def get_state_store(app: Flask | None = None) -> StateStore:
    """Return the configured StateStore instance for the Flask application."""
    target_app = app or current_app
    store = target_app.extensions.get("recognition_state_store")
    if store is None:
        mode = str(target_app.config.get("STATE_STORE", "memory")).strip().lower()
        if mode == "memory":
            store = InMemoryStateStore()
        elif mode == "db":
            store = DatabaseStateStore()
        else:
            raise ValueError("STATE_STORE must be either 'memory' or 'db'.")
        target_app.extensions["recognition_state_store"] = store
    return store
