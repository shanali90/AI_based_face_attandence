"""Tests for benchmark-recognition, calibration-report, and recognizer runtime settings."""

from __future__ import annotations

import os

from app import create_app
from app.extensions import db
from app.models.face_encoding import FaceEncoding
from app.models.user import User
from app.services.encryption import encrypt_embedding
from app.services.recognizer import InsightFaceRecognizer, MockRecognizer, select_onnx_providers
from app.timezone import now_karachi


def _seed_user_with_embeddings(employee_id: str, name: str, embeddings: list) -> None:
    user = User(
        name=name,
        employee_id=employee_id,
        consent_version="v2",
        consent_at=now_karachi(),
        active=True,
    )
    db.session.add(user)
    db.session.flush()
    for emb in embeddings:
        db.session.add(FaceEncoding(user_id=user.id, encrypted_blob=encrypt_embedding(emb)))


def test_calibration_report_handles_insufficient_and_sufficient_enrollments(app):
    runner = app.test_cli_runner()

    # Empty DB: explains what is missing without failing or writing files.
    res_empty = runner.invoke(args=["calibration-report"])
    assert res_empty.exit_code == 0
    assert "Need at least 2 enrolled users" in res_empty.output
    assert "Need at least 1 enrolled user with 2 or more poses" in res_empty.output

    # Two distinct users with two poses each -> reports genuine/impostor stats & guidance.
    with app.app_context():
        a0 = MockRecognizer.embedding_for_identity("calib-user-a")
        a1 = MockRecognizer.embedding_for_identity("calib-user-a", pose_variation=0.25, pose_slot=1)
        b0 = MockRecognizer.embedding_for_identity("calib-user-b")
        b1 = MockRecognizer.embedding_for_identity("calib-user-b", pose_variation=0.25, pose_slot=2)
        _seed_user_with_embeddings("CAL-1", "User Alpha", [a0, a1])
        _seed_user_with_embeddings("CAL-2", "User Beta", [b0, b1])
        db.session.commit()

    res_ok = runner.invoke(args=["calibration-report"])
    assert res_ok.exit_code == 0
    assert "Enrolled users with embeddings : 2" in res_ok.output
    assert "Genuine pairs (same person)    : count=2" in res_ok.output
    assert "Impostor pairs (diff people)   : count=4" in res_ok.output
    assert "MATCH_THRESHOLD" in res_ok.output
    assert "SAME_PERSON_THRESHOLD" in res_ok.output
    # Ensure no per-person names or raw vector coordinates leak.
    assert "User Alpha" not in res_ok.output
    assert "CAL-1" not in res_ok.output


def test_benchmark_recognition_cli_and_configurable_detector_options():
    app = create_app(
        "testing",
        config_overrides={
            "FACE_DET_SIZE": 480,
            "ORT_INTRA_OP_THREADS": 4,
        },
    )
    runner = app.test_cli_runner()
    res = runner.invoke(args=["benchmark-recognition"])
    assert res.exit_code == 0
    assert "Presence Recognition Benchmark" in res.output
    assert "Gallery match (40 users / 200 poses)" in res.output
    assert "Gallery match (200 users / 1000 poses)" in res.output
    assert "Gallery match (1000 users / 5000 poses)" in res.output
    assert "Full POST /api/recognize" in res.output
    assert "Face steady -> challenge" in res.output

    # Verify configured provider preference never includes cloud Azure stub and propagates det_size/threads.
    providers = select_onnx_providers()
    assert "AzureExecutionProvider" not in providers
    assert "CPUExecutionProvider" in providers
    assert app.config["FACE_DET_SIZE"] == 480
    assert app.config["ORT_INTRA_OP_THREADS"] == 4

    # Verify InsightFace backend builder picks up FACE_DET_SIZE & ORT_INTRA_OP_THREADS without init.
    ins_app = create_app(
        "testing",
        config_overrides={
            "RECOGNIZER_BACKEND": "insightface",
            "FACE_DET_SIZE": 480,
            "ORT_INTRA_OP_THREADS": 4,
        },
    )
    recognizer = ins_app.extensions["recognizer"]
    assert isinstance(recognizer, InsightFaceRecognizer)
    assert recognizer.det_size == (480, 480)
    assert recognizer.intra_op_threads == 4
    assert os.cpu_count() is None or app.config["ORT_INTRA_OP_THREADS"] >= 0


def test_diagnostics_cli_prints_safe_summary_and_redacts_secrets(tmp_path):
    secret_val = "super-secret-value-never-print-123456"
    fernet_secret = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG="
    cron_secret = "cron-bearer-secret-99999"
    smtp_pw = "smtp-secret-pw-8888"

    app = create_app(
        "testing",
        config_overrides={
            "SECRET_KEY": secret_val,
            "FERNET_KEY": fernet_secret,
            "CRON_SECRET": cron_secret,
            "SMTP_PASSWORD": smtp_pw,
        },
    )
    app.instance_path = str(tmp_path)
    log_file = tmp_path / "presence.log"
    fake_vector = ", ".join(["0.1234"] * 12)
    log_file.write_text(
        "\n".join(
            [
                f"ERROR Failed startup with FERNET_KEY={fernet_secret} SECRET_KEY={secret_val}",
                f"ERROR Kiosk token prs_kiosk_abc123def456 rejected; blob gAAAAABm1234567890abcdefg12345 vector [{fake_vector}]",
            ]
        ),
        encoding="utf-8",
    )

    runner = app.test_cli_runner()
    res = runner.invoke(args=["diagnostics"])
    assert res.exit_code == 0
    out = res.output
    assert "Presence Support Diagnostics Summary" in out
    assert "FACE_MODEL / State" in out
    assert "Users" in out
    assert "Kiosks" in out
    assert "Attendance rows" in out
    assert "WORK_START" in out
    assert "TIME_FORMAT" in out
    assert secret_val not in out
    assert fernet_secret not in out
    assert cron_secret not in out
    assert smtp_pw not in out
    assert "prs_kiosk_abc123def456" not in out
    assert "gAAAAABm1234567890abcdefg12345" not in out
    assert "0.1234, 0.1234" not in out
    assert "[REDACTED]" in out
    assert "[REDACTED_KIOSK_TOKEN]" in out
    assert "[REDACTED_FERNET]" in out
    assert "[REDACTED_VECTOR]" in out

