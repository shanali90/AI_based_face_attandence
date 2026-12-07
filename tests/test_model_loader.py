"""Unit and integration tests for background face-model loading, APIs, and 503 guards."""

from __future__ import annotations

import errno
import socket
import threading
import time
import urllib.error

import cv2
import numpy as np
import pytest
from cryptography.fernet import Fernet
from flask import render_template_string

from app import create_app
from app.consent import CONSENT_VERSION
from app.extensions import db
from app.models.admin import Admin
from app.models.audit_log import AuditLog
from app.services.kiosk import create_kiosk
from app.services.model_loader import (
    STATUS_KEYS,
    estimate_download_progress,
    get_model_loader,
    get_model_status,
    is_model_ready,
    retry_model_loader,
    start_model_loader,
    wait_for_model_load,
)
from app.services.recognizer import MockRecognizer
from app.services.security import hash_password
from tests.conftest import fetch_csrf_token


def _login(client, username: str, password: str) -> str:
    csrf = fetch_csrf_token(client)
    resp = client.post(
        "/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRFToken": csrf},
    )
    assert resp.status_code == 200
    return fetch_csrf_token(client)


def _dummy_png_bytes() -> bytes:
    frame = np.full((120, 120, 3), 128, dtype=np.uint8)
    ok, buf = cv2.imencode(".png", frame)
    assert ok
    return buf.tobytes()


def test_mock_backend_is_immediately_ready_and_exposes_template_context(app):
    assert app.extensions["model_ready"] is True
    assert is_model_ready(app) is True

    status = get_model_status(app)
    assert set(status.keys()) == set(STATUS_KEYS)
    assert status["state"] == "ready"
    assert status["percent"] == 100

    with app.test_request_context("/"):
        assert render_template_string("{{ model_ready }}") == "True"
        get_model_loader(app).set_state("downloading", percent=40)
        assert app.extensions["model_ready"] is False
        assert render_template_string("{{ model_ready }}") == "False"


def test_model_loader_progresses_checking_downloading_loading_ready_with_byte_estimation(
    app, tmp_path
):
    app.config["INSIGHTFACE_HOME"] = str(tmp_path)
    app.config["FACE_MODEL"] = "buffalo_l"
    app.config["MODEL_EXPECTED_BYTES"] = {"buffalo_l": 10_000_000}

    download_observed = threading.Event()
    loading_observed = threading.Event()
    allow_extract = threading.Event()
    allow_finish = threading.Event()

    def scripted_load(target_app, model_name: str) -> None:
        assert model_name == "buffalo_l"
        models_dir = tmp_path / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        zip_path = models_dir / "buffalo_l.zip"
        zip_path.write_bytes(b"x" * 4_500_000)
        assert allow_extract.wait(timeout=5.0)

        model_dir = models_dir / "buffalo_l"
        model_dir.mkdir(parents=True, exist_ok=True)
        (model_dir / "det_10g.onnx").write_bytes(b"onnx")
        assert allow_finish.wait(timeout=5.0)

    loader = start_model_loader(
        app,
        background=True,
        poll_interval=0.01,
        load_fn=scripted_load,
    )

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = loader.get_status()
        if st["state"] == "downloading" and st["downloaded_mb"] == 4.5:
            assert 0 < st["percent"] <= 95
            assert st["total_mb"] == 10.0
            assert app.extensions["model_ready"] is False
            download_observed.set()
            break
        time.sleep(0.01)
    assert download_observed.is_set(), f"Never observed downloading state: {loader.get_status()}"

    allow_extract.set()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = loader.get_status()
        if st["state"] == "loading" and st["percent"] >= 96:
            assert 95 <= st["percent"] <= 99
            assert st["total_mb"] == 10.0
            assert st["downloaded_mb"] is not None
            assert app.extensions["model_ready"] is False
            loading_observed.set()
            break
        time.sleep(0.01)
    assert loading_observed.is_set(), f"Never observed loading state: {loader.get_status()}"

    allow_finish.set()
    assert wait_for_model_load(app, timeout=5.0) is True
    final_status = loader.get_status()
    assert final_status["state"] == "ready"
    assert final_status["percent"] == 100
    assert app.extensions["model_ready"] is True
    assert loader.history == ["checking", "downloading", "loading", "ready"]


def test_estimate_download_progress_bounds_percent_and_clamps_oversized_bytes():
    pct_zero, dl_zero, total = estimate_download_progress(0, 288_621_354)
    assert pct_zero == 0
    assert dl_zero == 0.0
    assert total == 288.6

    pct_mid, dl_mid, _ = estimate_download_progress(144_310_677, 288_621_354)
    assert 0 < pct_mid <= 95
    assert dl_mid == 144.3

    pct_over, dl_over, _ = estimate_download_progress(999_999_999, 288_621_354)
    assert pct_over == 95
    assert dl_over == 288.6


def test_model_loader_skips_download_when_model_already_cached(app, tmp_path):
    app.config["INSIGHTFACE_HOME"] = str(tmp_path)
    app.config["FACE_MODEL"] = "buffalo_l"
    model_dir = tmp_path / "models" / "buffalo_l"
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "det_10g.onnx").write_bytes(b"cached")

    loader = start_model_loader(
        app,
        background=True,
        poll_interval=0.01,
        load_fn=lambda _app, _name: time.sleep(0.03),
    )
    assert wait_for_model_load(app, timeout=5.0) is True
    assert loader.get_status()["state"] == "ready"
    assert loader.history == ["checking", "loading", "ready"]


def test_model_loader_memory_error_fallback_from_buffalo_l_to_buffalo_s(app, tmp_path):
    app.config["INSIGHTFACE_HOME"] = str(tmp_path)
    app.config["FACE_MODEL"] = "buffalo_l"
    app.config["INSIGHTFACE_MODEL"] = "buffalo_l"

    calls: list[str] = []
    fallback_recognizer = MockRecognizer()

    def oom_on_large(_app, model_name: str) -> None:
        calls.append(model_name)
        if model_name == "buffalo_l":
            raise MemoryError("insufficient RAM for buffalo_l")

    loader = start_model_loader(
        app,
        background=True,
        poll_interval=0.01,
        load_fn=oom_on_large,
        recognizer_factory=lambda _name: fallback_recognizer,
    )
    assert wait_for_model_load(app, timeout=5.0) is True
    assert calls == ["buffalo_l", "buffalo_s"]
    assert loader.get_status()["state"] == "ready"
    assert app.extensions["model_ready"] is True
    assert app.extensions["recognizer"] is fallback_recognizer
    assert app.config["FACE_MODEL"] == "buffalo_s"
    assert app.config["INSIGHTFACE_MODEL"] == "buffalo_s"


@pytest.mark.parametrize(
    ("exc_factory", "expected_message"),
    [
        (
            lambda: ConnectionError("Connection aborted to C:\\Users\\secret\\buffalo_l"),
            "No internet connection",
        ),
        (
            lambda: urllib.error.URLError("Name resolution failed at /var/cache/secret"),
            "No internet connection",
        ),
        (lambda: TimeoutError("timed out fetching weights"), "No internet connection"),
        (lambda: socket.gaierror("getaddrinfo failed"), "No internet connection"),
        (
            lambda: OSError(errno.ENOSPC, "No space left on device /home/secret"),
            "Not enough disk space",
        ),
        (
            lambda: MemoryError("Failed allocating 512MB tensor"),
            "Not enough memory to load face recognition",
        ),
        (
            lambda: RuntimeError("Traceback at C:\\Users\\alice\\insightface\\app.py"),
            "Could not prepare face recognition right now",
        ),
    ],
)
def test_model_loader_maps_errors_to_plain_language_without_leaking_paths(
    app, client, tmp_path, exc_factory, expected_message
):
    app.config["INSIGHTFACE_HOME"] = str(tmp_path)
    app.config["FACE_MODEL"] = "buffalo_s"

    def failing_load(_app, _name: str) -> None:
        raise exc_factory()

    start_model_loader(
        app,
        background=True,
        poll_interval=0.01,
        load_fn=failing_load,
    )
    assert wait_for_model_load(app, timeout=5.0) is True
    assert app.extensions["model_ready"] is False

    resp = client.get("/api/model-status")
    assert resp.status_code == 200
    body = resp.get_json()
    assert set(body.keys()) == set(STATUS_KEYS)
    assert body["state"] == "error"
    assert body["message"] == expected_message
    raw = resp.get_data(as_text=True)
    for forbidden in ("Traceback", "C:\\", "/var/", "/home/", "insightface", "alice", "secret"):
        assert forbidden not in raw


def test_retry_model_loader_recovers_from_error_and_is_idempotent(app, tmp_path):
    app.config["INSIGHTFACE_HOME"] = str(tmp_path)
    attempt_gate = threading.Event()
    should_fail = True

    def load_with_toggle(_app, _name: str) -> None:
        if should_fail:
            raise ConnectionError("offline")
        assert attempt_gate.wait(timeout=5.0)

    loader = start_model_loader(
        app,
        background=True,
        poll_interval=0.01,
        load_fn=load_with_toggle,
    )
    assert wait_for_model_load(app, timeout=5.0) is True
    assert loader.state == "error"

    should_fail = False
    assert retry_model_loader(app) is True
    # Calling retry again while the retry thread is active must be idempotent.
    assert retry_model_loader(app) is False

    attempt_gate.set()
    assert wait_for_model_load(app, timeout=5.0) is True
    assert loader.state == "ready"
    assert app.extensions["model_ready"] is True

    # Calling retry when already ready must also be a safe no-op.
    assert retry_model_loader(app) is False


def test_model_status_endpoint_contract_and_rate_limit(app, client):
    app.config["MODEL_STATUS_RATE_LIMIT_MAX_REQUESTS"] = 4
    app.config["MODEL_STATUS_RATE_LIMIT_WINDOW_SECONDS"] = 10.0

    for _ in range(4):
        resp = client.get("/api/model-status")
        assert resp.status_code == 200
        body = resp.get_json()
        assert set(body.keys()) == set(STATUS_KEYS)
        assert body["state"] == "ready"
        assert body["percent"] == 100

    limited = client.get("/api/model-status")
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1

    # Another client IP is tracked independently.
    other_ip_resp = client.get("/api/model-status", environ_base={"REMOTE_ADDR": "10.10.10.2"})
    assert other_ip_resp.status_code == 200


def test_model_retry_endpoint_requires_admin_auth_and_csrf_and_records_audit(
    app, client, seeded_admin, tmp_path
):
    with app.app_context():
        db.session.add(
            Admin(
                username="viewer-user",
                password_hash=hash_password("ViewerPass!123"),
                role="viewer",
                active=True,
            )
        )
        db.session.commit()

    # Missing CSRF -> 400
    assert client.post("/api/model-retry").status_code == 400

    # Unauthenticated with CSRF -> 401
    anon_csrf = fetch_csrf_token(client)
    assert (
        client.post("/api/model-retry", headers={"X-CSRFToken": anon_csrf}).status_code == 401
    )

    # Viewer with CSRF -> 403
    viewer_csrf = _login(client, "viewer-user", "ViewerPass!123")
    assert (
        client.post("/api/model-retry", headers={"X-CSRFToken": viewer_csrf}).status_code == 403
    )

    # Logout and login as superadmin
    logout_csrf = fetch_csrf_token(client)
    client.post("/auth/logout", headers={"X-CSRFToken": logout_csrf})
    admin_csrf = _login(client, seeded_admin.username, seeded_admin.password)

    # Missing CSRF while authenticated -> 400
    assert client.post("/api/model-retry").status_code == 400

    # When already ready -> 200 idempotent response + audit event
    ready_resp = client.post("/api/model-retry", headers={"X-CSRFToken": admin_csrf})
    assert ready_resp.status_code == 200
    assert ready_resp.get_json()["state"] == "ready"
    assert ready_resp.get_json()["retrying"] is False

    # Put loader into error state via failing startup load, then retry via API -> 202
    app.config["INSIGHTFACE_HOME"] = str(tmp_path)
    should_fail = True

    def toggle_load(_app, _name: str) -> None:
        if should_fail:
            raise TimeoutError("network timeout")

    start_model_loader(app, background=True, poll_interval=0.01, load_fn=toggle_load)
    assert wait_for_model_load(app, timeout=5.0) is True
    assert get_model_loader(app).state == "error"

    should_fail = False
    retry_resp = client.post(
        "/api/model-retry",
        headers={"X-CSRFToken": fetch_csrf_token(client)},
    )
    assert retry_resp.status_code == 202
    assert retry_resp.get_json()["retrying"] is True

    assert wait_for_model_load(app, timeout=5.0) is True
    assert get_model_loader(app).state == "ready"

    with app.app_context():
        audits = AuditLog.query.filter_by(action="model.retry").all()
        assert len(audits) == 2


def test_recognize_and_register_return_503_until_model_ready_while_auth_and_health_hold(
    app, client, seeded_admin
):
    with app.app_context():
        admin_obj = db.session.get(Admin, seeded_admin.id)
        _, kiosk_token = create_kiosk(name="Gate-503", admin=admin_obj)
        db.session.add(
            Admin(
                username="viewer-503",
                password_hash=hash_password("ViewerPass!123"),
                role="viewer",
                active=True,
            )
        )
        db.session.commit()

    loader = get_model_loader(app)
    loader.set_state("downloading", percent=35, downloaded_mb=100.0, total_mb=288.6)
    assert app.extensions["model_ready"] is False

    # /api/health contract stays intact while loading.
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.get_json() == {"status": "degraded", "model_ready": False}

    # Unauthenticated /api/recognize still returns 401 before 503.
    csrf = fetch_csrf_token(client)
    unauth_recog = client.post(
        "/api/recognize",
        data=_dummy_png_bytes(),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf},
    )
    assert unauth_recog.status_code == 401

    invalid_recog = client.post(
        "/api/recognize",
        data=_dummy_png_bytes(),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf, "X-Kiosk-Token": "prs_kiosk_wrong"},
    )
    assert invalid_recog.status_code == 401

    # Valid kiosk gets clean 503 while model is loading.
    recog_503 = client.post(
        "/api/recognize",
        data=_dummy_png_bytes(),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": csrf, "X-Kiosk-Token": kiosk_token},
    )
    assert recog_503.status_code == 503
    assert recog_503.get_json() == {
        "state": "downloading",
        "message": "Face model is still loading",
    }

    # Unauthenticated /api/register/* still returns 401 before 503.
    for path in (
        "/api/register/start",
        "/api/register/frame",
        "/api/register/pose-preview",
        "/api/register/finish",
    ):
        resp = client.post(path, json={}, headers={"X-CSRFToken": csrf})
        assert resp.status_code == 401, path

    # Viewer still gets 403 before 503.
    viewer_csrf = _login(client, "viewer-503", "ViewerPass!123")
    for path in (
        "/api/register/start",
        "/api/register/frame",
        "/api/register/pose-preview",
        "/api/register/finish",
    ):
        resp = client.post(path, json={}, headers={"X-CSRFToken": viewer_csrf})
        assert resp.status_code == 403, path

    client.post("/auth/logout", headers={"X-CSRFToken": fetch_csrf_token(client)})
    admin_csrf = _login(client, seeded_admin.username, seeded_admin.password)

    # Authenticated admin gets 503 on all /api/register/* endpoints until ready.
    start_503 = client.post(
        "/api/register/start",
        json={"name": "Sara", "employee_id": "EMP-503", "consent": True, "consent_version": CONSENT_VERSION},
        headers={"X-CSRFToken": admin_csrf},
    )
    frame_503 = client.post(
        "/api/register/frame",
        data=_dummy_png_bytes(),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": admin_csrf},
    )
    preview_503 = client.post(
        "/api/register/pose-preview",
        data=_dummy_png_bytes(),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": admin_csrf},
    )
    finish_503 = client.post(
        "/api/register/finish",
        json={"session_id": "missing"},
        headers={"X-CSRFToken": admin_csrf},
    )
    for resp in (start_503, frame_503, preview_503, finish_503):
        assert resp.status_code == 503
        assert resp.get_json() == {
            "state": "downloading",
            "message": "Face model is still loading",
        }

    # Transition back to ready: endpoints resume normally.
    loader.set_state("ready", percent=100)
    assert client.get("/api/health").get_json() == {"status": "ok", "model_ready": True}

    start_ok = client.post(
        "/api/register/start",
        json={"name": "Sara", "employee_id": "EMP-503", "consent": True, "consent_version": CONSENT_VERSION},
        headers={"X-CSRFToken": admin_csrf},
    )
    assert start_ok.status_code == 201

    recog_ok = client.post(
        "/api/recognize",
        data=_dummy_png_bytes(),
        content_type="application/octet-stream",
        headers={"X-CSRFToken": admin_csrf, "X-Kiosk-Token": kiosk_token},
    )
    assert recog_ok.status_code == 200


def test_security_check_waits_for_background_model_loader():
    key = Fernet.generate_key().decode("ascii")
    prod_app = create_app(
        "production",
        config_overrides={
            "SECRET_KEY": "production-test-secret-" + ("s" * 40),
            "FERNET_KEY": key,
            "RECOGNIZER_BACKEND": "mock",
        },
    )

    gate = threading.Event()
    start_model_loader(
        prod_app,
        background=True,
        poll_interval=0.01,
        load_fn=lambda _app, _name: gate.wait(timeout=5.0),
    )
    assert prod_app.extensions["model_ready"] is False

    releaser = threading.Timer(0.05, gate.set)
    releaser.start()
    try:
        result = prod_app.test_cli_runner().invoke(args=["security-check"])
    finally:
        releaser.cancel()

    assert result.exit_code == 0, result.output
    assert "PASS Face model ready at startup" in result.output
