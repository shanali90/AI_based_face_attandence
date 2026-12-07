"""Kiosk token management, authentication, and per-kiosk rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from flask import Flask, current_app

from app.extensions import db
from app.models.admin import Admin
from app.models.kiosk import Kiosk
from app.services.audit import record_audit
from app.timezone import now_karachi


def hash_kiosk_token(plain_token: str) -> str:
    """Return the SHA-256 hex digest of a kiosk bearer token."""
    return hashlib.sha256(plain_token.encode("utf-8")).hexdigest()


def generate_kiosk_token() -> str:
    """Generate a high-entropy kiosk API token."""
    return f"prs_kiosk_{secrets.token_urlsafe(32)}"


def create_kiosk(
    *,
    name: str,
    admin: Admin,
    ip: str | None = None,
) -> tuple[Kiosk, str]:
    """Create an active kiosk terminal and return (kiosk, one_time_plain_token)."""
    clean_name = (name or "").strip()
    if not clean_name or len(clean_name) > 120:
        raise ValueError("Kiosk name must be 1-120 characters.")

    if Kiosk.query.filter_by(name=clean_name).first() is not None:
        raise ValueError(f"Kiosk named {clean_name!r} already exists.")

    plain_token = generate_kiosk_token()
    kiosk = Kiosk(
        name=clean_name,
        token_hash=hash_kiosk_token(plain_token),
        token_prefix=plain_token[:14],
        active=True,
    )
    db.session.add(kiosk)
    db.session.flush()

    record_audit(
        actor=f"admin:{admin.username}",
        action="kiosk.created",
        target=f"kiosk:{kiosk.id}",
        ip=ip,
        details={"name": kiosk.name, "token_prefix": kiosk.token_prefix},
    )
    db.session.commit()
    return kiosk, plain_token


def list_kiosks() -> list[Kiosk]:
    """Return all registered kiosks ordered by creation time."""
    return Kiosk.query.order_by(Kiosk.id.asc()).all()


def revoke_kiosk(
    *,
    kiosk_id: int,
    admin: Admin,
    ip: str | None = None,
) -> Kiosk | None:
    """Revoke a kiosk token by marking the kiosk inactive."""
    kiosk = db.session.get(Kiosk, kiosk_id)
    if kiosk is None:
        return None

    if kiosk.active:
        kiosk.active = False
        kiosk.revoked_at = now_karachi()
        record_audit(
            actor=f"admin:{admin.username}",
            action="kiosk.revoked",
            target=f"kiosk:{kiosk.id}",
            ip=ip,
            details={"name": kiosk.name},
        )
        db.session.commit()
    return kiosk


def authenticate_kiosk_token(plain_token: str | None) -> Kiosk | None:
    """Validate X-Kiosk-Token against active kiosks using constant-time digest comparison."""
    if not plain_token or not isinstance(plain_token, str):
        return None
    token = plain_token.strip()
    if not token:
        return None

    candidate_hash = hash_kiosk_token(token)
    kiosk = Kiosk.query.filter_by(token_hash=candidate_hash).first()
    if kiosk is None or not kiosk.active:
        return None
    if not hmac.compare_digest(kiosk.token_hash, candidate_hash):
        return None
    return kiosk


class KioskRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by kiosk_id."""

    _MAX_TRACKED_KEYS = 4096

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def _prune_stale_locked(self, cutoff: float) -> None:
        stale_keys = [
            key
            for key, dq in self._hits.items()
            if not dq or dq[-1] <= cutoff
        ]
        for key in stale_keys:
            self._hits.pop(key, None)

    def allow(
        self,
        kiosk_id: int,
        *,
        max_requests: int,
        window_seconds: float,
    ) -> tuple[bool, int]:
        """Record a request if under limit; return (allowed, retry_after_seconds)."""
        now_mono = time.monotonic()
        cutoff = now_mono - window_seconds
        with self._lock:
            if kiosk_id not in self._hits and len(self._hits) >= self._MAX_TRACKED_KEYS:
                self._prune_stale_locked(cutoff)
                while len(self._hits) >= self._MAX_TRACKED_KEYS:
                    self._hits.pop(next(iter(self._hits)), None)
            dq = self._hits[kiosk_id]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= max_requests:
                oldest = dq[0]
                retry_after = max(1, int((oldest + window_seconds) - now_mono) + 1)
                return False, retry_after
            dq.append(now_mono)
            return True, 0


def get_kiosk_rate_limiter(app: Flask | None = None) -> KioskRateLimiter:
    """Return the app-scoped KioskRateLimiter instance."""
    target_app = app or current_app
    limiter = target_app.extensions.get("kiosk_rate_limiter")
    if limiter is None:
        limiter = KioskRateLimiter()
        target_app.extensions["kiosk_rate_limiter"] = limiter
    return limiter
