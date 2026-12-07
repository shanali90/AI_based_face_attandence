"""Tests for safe, idempotent demo data seeding."""

from datetime import timedelta

from app.extensions import db
from app.models.attendance import AttendanceRecord
from app.models.face_encoding import FaceEncoding
from app.models.holiday import Holiday
from app.models.kiosk import Kiosk
from app.models.unknown_event import UnknownEvent
from app.models.user import User
from app.services.attendance import parse_working_days
from app.services.demo_seed import DEMO_PEOPLE, seed_demo_data
from app.timezone import today_karachi


def test_seed_demo_is_idempotent_and_never_creates_biometrics(app):
    runner = app.test_cli_runner()
    first = runner.invoke(args=["seed-demo"])
    assert first.exit_code == 0, first.output
    assert "No biometric data was created." in first.output

    with app.app_context():
        assert User.query.filter(User.employee_id.like("DEMO-%")).count() == 40
        assert AttendanceRecord.query.count() > 400
        assert FaceEncoding.query.count() == 0
        assert Kiosk.query.filter(Kiosk.name.in_(("Main entrance", "Staff entrance"))).count() == 2
        assert Holiday.query.filter_by(name="Demo Founders Day").count() == 1
        assert UnknownEvent.query.count() == 1


def test_demo_seed_generates_realistic_attendance_distribution(app):
    runner = app.test_cli_runner()
    with app.app_context():
        seed_demo_data()
        today = today_karachi()
        start = today - timedelta(days=29)
        working_days = parse_working_days(app.config["WORKING_DAYS"])
        holidays = {
            day
            for (day,) in db.session.query(Holiday.date)
            .filter(Holiday.date >= start, Holiday.date <= today)
            .all()
        }
        expected_dates = [
            start + timedelta(days=offset)
            for offset in range(30)
            if (start + timedelta(days=offset)).weekday() in working_days
            and (start + timedelta(days=offset)) not in holidays
        ]
        users = (
            User.query.filter(User.employee_id.like("DEMO-%"))
            .order_by(User.employee_id.asc())
            .all()
        )
        assert len(users) == len(DEMO_PEOPLE) == 40

        rates = []
        late_count = 0
        manual_count = 0
        for user in users:
            records = AttendanceRecord.query.filter(
                AttendanceRecord.user_id == user.id,
                AttendanceRecord.date >= start,
                AttendanceRecord.date <= today,
            ).all()
            assert len(records) == len(expected_dates)
            rates.append(
                sum(record.status in {"present", "late"} for record in records)
                / len(expected_dates)
            )
            late_count += sum(record.status == "late" for record in records)
            manual_count += sum(record.source == "manual" for record in records)

        assert all(0.85 <= rate <= 0.98 for rate in rates[:-4])
        assert all(0.60 <= rate <= 0.75 for rate in rates[-4:])
        assert 0 < late_count < len(users) * 4
        assert 0 < manual_count < len(users)

    second = runner.invoke(args=["seed-demo"])
    assert second.exit_code == 0, second.output
    with app.app_context():
        assert User.query.filter(User.employee_id.like("DEMO-%")).count() == 40
        assert AttendanceRecord.query.count() > 400
        assert FaceEncoding.query.count() == 0
        assert Kiosk.query.filter(Kiosk.name.in_(("Main entrance", "Staff entrance"))).count() == 2
        assert Holiday.query.filter_by(name="Demo Founders Day").count() == 1
        assert UnknownEvent.query.count() == 1
