from datetime import date, datetime

from app.extensions import db
from app.models import AttendanceRecord, DailySummary, Holiday, User
from app.timezone import KARACHI_TZ
from tests.conftest import fetch_csrf_token

REFERENCE_DATE = date(2026, 12, 8)
SUMMARY_DATE = date(2026, 12, 4)


def _seed_summary_records():
    for index, status in enumerate(("present", "late", "manual", "absent"), start=1):
        user = User(name=f"Summary Person {index}", employee_id=f"SUMMARY-{index}")
        db.session.add(user)
        db.session.flush()
        db.session.add(
            AttendanceRecord(
                user_id=user.id,
                date=SUMMARY_DATE,
                check_in=datetime(2026, 12, 4, 9, 0, tzinfo=KARACHI_TZ),
                status=status,
                source="manual" if status == "manual" else "auto",
                flagged=status == "manual",
            )
        )
    db.session.add(Holiday(date=date(2026, 12, 7), name="Observed holiday"))
    db.session.commit()


def _cron_headers():
    return {"Authorization": "Bearer summary-secret"}


def _login(client, admin):
    csrf_token = fetch_csrf_token(client)
    response = client.post(
        "/auth/login",
        json={"username": admin.username, "password": admin.password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert response.status_code == 200


def test_daily_summary_requires_configured_bearer_secret(app, client):
    app.config["CRON_SECRET"] = "summary-secret"
    assert client.post("/api/cron/daily-summary").status_code == 401
    assert (
        client.post(
            "/api/cron/daily-summary",
            headers={"Authorization": "Bearer wrong-secret"},
        ).status_code
        == 401
    )

    app.config["CRON_SECRET"] = ""
    unavailable = client.post("/api/cron/daily-summary")
    assert unavailable.status_code == 503
    assert "CRON_SECRET" in unavailable.get_json()["error"]


def test_daily_summary_skips_weekends_and_holidays_and_is_idempotent(
    app, client, seeded_admin, monkeypatch
):
    from app.services import daily_summary

    app.config["CRON_SECRET"] = "summary-secret"
    monkeypatch.setattr(daily_summary, "today_karachi", lambda: REFERENCE_DATE)
    with app.app_context():
        _seed_summary_records()

    first = client.post("/api/cron/daily-summary", headers=_cron_headers())
    assert first.status_code == 201
    first_payload = first.get_json()
    assert first_payload["summary"] == {
        "date": SUMMARY_DATE.isoformat(),
        "present": 2,
        "late": 1,
        "absent": 1,
    }
    assert first_payload["email_sent"] is False

    second = client.post("/api/cron/daily-summary", headers=_cron_headers())
    assert second.status_code == 200
    assert second.get_json()["created"] is False
    with app.app_context():
        assert DailySummary.query.count() == 1
        assert DailySummary.query.one().date == SUMMARY_DATE

    _login(client, seeded_admin)
    dashboard = client.get("/api/dashboard/today?date=2026-12-08")
    assert dashboard.status_code == 200
    recent = dashboard.get_json()["recent_days"]
    assert recent == [first_payload["summary"]]
    assert "Summary Person" not in str(recent)


def test_daily_summary_email_contains_counts_only_and_sends_once(
    app, client, monkeypatch
):
    from app.services import daily_summary

    app.config.update(
        CRON_SECRET="summary-secret",
        SMTP_HOST="smtp.example.test",
        SMTP_PORT=587,
        SMTP_USE_TLS=False,
        SMTP_USERNAME="",
        SMTP_PASSWORD="",
        SMTP_FROM="presence@example.test",
        ADMIN_ALERT_EMAILS="ops@example.test",
    )
    monkeypatch.setattr(daily_summary, "today_karachi", lambda: REFERENCE_DATE)
    with app.app_context():
        _seed_summary_records()

    sent_messages = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("smtp.example.test", 587, 10)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return False

        def send_message(self, message):
            sent_messages.append(message)

    monkeypatch.setattr(daily_summary.smtplib, "SMTP", FakeSMTP)

    first = client.post("/api/cron/daily-summary", headers=_cron_headers())
    second = client.post("/api/cron/daily-summary", headers=_cron_headers())
    assert first.status_code == 201
    assert first.get_json()["email_sent"] is True
    assert second.status_code == 200
    assert second.get_json()["email_sent"] is False
    assert len(sent_messages) == 1
    body = sent_messages[0].get_content()
    assert "Present: 2" in body
    assert "Late: 1" in body
    assert "Absent: 1" in body
    assert "Summary Person" not in body

    with app.app_context():
        assert DailySummary.query.one().email_sent_at is not None
