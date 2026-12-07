"""Authentication, Argon2id hashing, login rate limiting/lockout, and HTTP security headers."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import wraps

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from flask import Flask, Response, current_app, g, has_app_context, jsonify, request, session

from app.extensions import db
from app.models.admin import Admin
from app.services.audit import get_client_ip, record_audit
from app.timezone import now_karachi


def _build_password_hasher() -> PasswordHasher:
    if has_app_context():
        return PasswordHasher(
            time_cost=int(current_app.config.get("ARGON2_TIME_COST", 3)),
            memory_cost=int(current_app.config.get("ARGON2_MEMORY_COST", 65536)),
            parallelism=int(current_app.config.get("ARGON2_PARALLELISM", 4)),
        )
    return PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)


# Precomputed dummy Argon2 hash used to equalize work when username does not exist.
_DUMMY_ARGON2_HASH = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(
    "dummy-constant-time-mitigation-secret"
)


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    if not isinstance(plain_password, str) or not plain_password:
        raise ValueError("Password must be a non-empty string.")
    return _build_password_hasher().hash(plain_password)


def verify_password(password_hash: str, plain_password: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    if not password_hash or not isinstance(plain_password, str) or not plain_password:
        return False
    try:
        return _build_password_hasher().verify(password_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Return True if an Argon2 hash should be upgraded to current parameters."""
    try:
        return _build_password_hasher().check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


class LoginRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter with temporary lockout."""

    _MAX_TRACKED_KEYS = 10000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}

    def _prune(self, key: str, now_mono: float, window_seconds: int) -> None:
        dq = self._attempts[key]
        cutoff = now_mono - window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            self._attempts.pop(key, None)

    def _evict_expired_or_oldest_locked(self, now_mono: float, window_seconds: int) -> None:
        expired_locks = [k for k, until in self._locked_until.items() if now_mono >= until]
        for key in expired_locks:
            self._locked_until.pop(key, None)
        for key in list(self._attempts):
            self._prune(key, now_mono, window_seconds)
        while len(self._attempts) > self._MAX_TRACKED_KEYS:
            self._attempts.pop(next(iter(self._attempts)), None)
        while len(self._locked_until) > self._MAX_TRACKED_KEYS:
            self._locked_until.pop(next(iter(self._locked_until)), None)

    def check(self, ip: str, username: str) -> tuple[bool, int]:
        """Check whether (ip, username) or ip is currently locked out."""
        now_mono = time.monotonic()
        with self._lock:
            for key in self._keys(ip, username):
                until = self._locked_until.get(key)
                if until is not None:
                    if until > now_mono:
                        return False, max(1, int(until - now_mono) + 1)
                    self._locked_until.pop(key, None)
                    self._attempts.pop(key, None)
        return True, 0

    def record_failure(
        self,
        ip: str,
        username: str,
        max_attempts: int,
        window_seconds: int,
        lockout_seconds: int,
    ) -> int:
        """Record a failed login attempt and return lockout seconds if triggered."""
        now_mono = time.monotonic()
        triggered_retry_after = 0
        with self._lock:
            if len(self._attempts) >= self._MAX_TRACKED_KEYS or len(self._locked_until) >= self._MAX_TRACKED_KEYS:
                self._evict_expired_or_oldest_locked(now_mono, window_seconds)
            for key in self._keys(ip, username):
                self._prune(key, now_mono, window_seconds)
                self._attempts[key].append(now_mono)
                if len(self._attempts[key]) >= max_attempts:
                    self._locked_until[key] = now_mono + lockout_seconds
                    triggered_retry_after = max(triggered_retry_after, lockout_seconds)
        return triggered_retry_after

    def record_success(self, ip: str, username: str) -> None:
        """Clear rate-limit counters for this IP/username pair on successful login."""
        with self._lock:
            for key in self._keys(ip, username):
                self._attempts.pop(key, None)
                self._locked_until.pop(key, None)

    @staticmethod
    def _keys(ip: str, username: str) -> tuple[str, str]:
        safe_ip = ip or "unknown"
        safe_user = (username or "").strip().lower()
        return (f"ip:{safe_ip}", f"ip_user:{safe_ip}:{safe_user}")


def get_login_rate_limiter(app: Flask | None = None) -> LoginRateLimiter:
    """Return the app-scoped LoginRateLimiter instance."""
    target_app = app or current_app
    limiter = target_app.extensions.get("login_rate_limiter")
    if limiter is None:
        limiter = LoginRateLimiter()
        target_app.extensions["login_rate_limiter"] = limiter
    return limiter


@dataclass(slots=True)
class AuthResult:
    """Outcome of an admin authentication attempt."""

    success: bool
    status_code: int
    admin: Admin | None = None
    error: str | None = None
    locked: bool = False
    retry_after: int = 0


def authenticate_admin(
    username: str,
    password: str,
    ip: str | None = None,
) -> AuthResult:
    """Authenticate an admin with Argon2 verification, rate limiting, and lockout."""
    client_ip = ip if ip is not None else (get_client_ip() or "unknown")
    clean_username = (username or "").strip()
    limiter = get_login_rate_limiter()

    max_attempts = int(current_app.config.get("LOGIN_MAX_ATTEMPTS", 5))
    window_seconds = int(current_app.config.get("LOGIN_WINDOW_SECONDS", 300))
    lockout_seconds = int(current_app.config.get("LOGIN_LOCKOUT_SECONDS", 900))
    now = now_karachi()

    allowed, retry_after = limiter.check(client_ip, clean_username)
    if not allowed:
        record_audit(
            actor=f"admin:{clean_username or 'unknown'}",
            action="auth.login.rate_limited",
            target=clean_username or None,
            ip=client_ip,
            details={"retry_after": retry_after},
            commit=True,
        )
        return AuthResult(
            success=False,
            status_code=429,
            error="Too many failed login attempts. Please try again later.",
            locked=True,
            retry_after=retry_after,
        )

    admin = (
        Admin.query.filter_by(username=clean_username).first()
        if clean_username
        else None
    )

    if admin is not None and admin.is_locked(now):
        remaining = max(1, int((admin.locked_until - now).total_seconds()))
        record_audit(
            actor=f"admin:{admin.username}",
            action="auth.login.locked_attempt",
            target=f"admin:{admin.id}",
            ip=client_ip,
            details={"retry_after": remaining},
            commit=True,
        )
        return AuthResult(
            success=False,
            status_code=429,
            error="Account temporarily locked due to repeated failed login attempts.",
            locked=True,
            retry_after=remaining,
        )

    if admin is None or not admin.active:
        # Run dummy Argon2 check to reduce username-enumeration timing signal.
        verify_password(_DUMMY_ARGON2_HASH, password or "")
        ip_lock_seconds = limiter.record_failure(
            client_ip, clean_username, max_attempts, window_seconds, lockout_seconds
        )
        record_audit(
            actor=f"admin:{clean_username or 'unknown'}",
            action="auth.login.failed",
            target=clean_username or None,
            ip=client_ip,
            details={"reason": "unknown_or_inactive"},
            commit=True,
        )
        if ip_lock_seconds > 0:
            return AuthResult(
                success=False,
                status_code=429,
                error="Too many failed login attempts. Please try again later.",
                locked=True,
                retry_after=ip_lock_seconds,
            )
        return AuthResult(
            success=False,
            status_code=401,
            error="Invalid username or password.",
        )

    if not verify_password(admin.password_hash, password):
        if (
            admin.last_failed_login_at is None
            or (now - admin.last_failed_login_at).total_seconds() > window_seconds
        ):
            admin.failed_login_attempts = 0

        admin.failed_login_attempts += 1
        admin.last_failed_login_at = now

        ip_lock_seconds = limiter.record_failure(
            client_ip, clean_username, max_attempts, window_seconds, lockout_seconds
        )

        if admin.failed_login_attempts >= max_attempts:
            admin.locked_until = now + timedelta(seconds=lockout_seconds)
            record_audit(
                actor=f"admin:{admin.username}",
                action="auth.login.locked",
                target=f"admin:{admin.id}",
                ip=client_ip,
                details={
                    "failed_attempts": admin.failed_login_attempts,
                    "lockout_seconds": lockout_seconds,
                },
                commit=True,
            )
            return AuthResult(
                success=False,
                status_code=429,
                error="Account temporarily locked due to repeated failed login attempts.",
                locked=True,
                retry_after=lockout_seconds,
            )

        record_audit(
            actor=f"admin:{admin.username}",
            action="auth.login.failed",
            target=f"admin:{admin.id}",
            ip=client_ip,
            details={"failed_attempts": admin.failed_login_attempts},
            commit=True,
        )
        if ip_lock_seconds > 0:
            return AuthResult(
                success=False,
                status_code=429,
                error="Too many failed login attempts. Please try again later.",
                locked=True,
                retry_after=ip_lock_seconds,
            )
        return AuthResult(
            success=False,
            status_code=401,
            error="Invalid username or password.",
        )

    # Valid credentials
    if needs_rehash(admin.password_hash):
        admin.password_hash = hash_password(password)
    admin.failed_login_attempts = 0
    admin.last_failed_login_at = None
    admin.locked_until = None
    admin.last_login_at = now

    limiter.record_success(client_ip, clean_username)
    record_audit(
        actor=f"admin:{admin.username}",
        action="auth.login.success",
        target=f"admin:{admin.id}",
        ip=client_ip,
        commit=True,
    )
    return AuthResult(success=True, status_code=200, admin=admin)


def login_admin_session(admin: Admin) -> None:
    """Establish a hardened authenticated session (rotates session to prevent fixation)."""
    session.clear()
    g.pop("csrf_token", None)
    session.permanent = True
    session["admin_id"] = admin.id
    session["admin_username"] = admin.username
    session["admin_role"] = admin.role
    session["authenticated_at"] = now_karachi().isoformat()


def logout_admin_session() -> None:
    """Clear the current admin session."""
    session.clear()
    g.pop("csrf_token", None)


def admin_required(view: Callable) -> Callable:
    """Require an active authenticated admin session."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        admin_id = session.get("admin_id")
        if not admin_id:
            return jsonify({"error": "Authentication required."}), 401

        admin = db.session.get(Admin, admin_id)
        if admin is None or not admin.active:
            session.clear()
            return jsonify({"error": "Authentication required."}), 401

        g.current_admin = admin
        return view(*args, **kwargs)

    return wrapped


def role_required(*allowed_roles: str) -> Callable:
    """Require an authenticated admin whose role is in allowed_roles."""

    def decorator(view: Callable) -> Callable:
        @wraps(view)
        @admin_required
        def wrapped(*args, **kwargs):
            if g.current_admin.role not in allowed_roles:
                return jsonify({"error": "Insufficient permissions."}), 403
            return view(*args, **kwargs)

        return wrapped

    return decorator


def apply_security_headers(response: Response) -> Response:
    """Attach defensive HTTP security headers to every response."""
    if not current_app.config.get("SECURITY_HEADERS_ENABLED", True):
        return response

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(self), microphone=(), geolocation=()",
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self'; "
            "img-src 'self' data: blob:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        ),
    )
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")

    if request.is_secure:
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )

    if request.path.startswith(("/auth", "/admin", "/api")):
        response.headers.setdefault(
            "Cache-Control",
            "no-store, no-cache, must-revalidate, max-age=0",
        )
        response.headers.setdefault("Pragma", "no-cache")

    return response
