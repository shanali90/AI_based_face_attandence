from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from openpyxl import load_workbook
from pypdf import PdfReader

from app.extensions import db
from app.models.admin import Admin
from app.models.attendance import AttendanceRecord
from app.models.audit_log import AuditLog
from app.models.holiday import Holiday
from app.models.user import User
from app.services.report_exports import build_report_export
from app.services.reports import build_daily_report, build_monthly_report
from app.services.security import hash_password
from app.timezone import today_karachi
from tests.conftest import fetch_csrf_token

KARACHI = ZoneInfo("Asia/Karachi")


def _user(user_id: int, name: str, created: date, *, active: bool = True, employee_id: str | None = None):
    return SimpleNamespace(
        id=user_id,
        name=name,
        employee_id=employee_id or f"EMP-{user_id}",
        active=active,
        created_at=datetime.combine(created, datetime.min.time(), tzinfo=KARACHI),
    )


def _record(
    user_id: int | None,
    day: date,
    status: str,
    *,
    check_in: datetime | None = None,
    check_out: datetime | None = None,
    source: str = "auto",
    flagged: bool = False,
    record_id: int = 1,
):
    return SimpleNamespace(
        id=record_id,
        user_id=user_id,
        date=day,
        status=status,
        check_in=check_in,
        check_out=check_out,
        source=source,
        flagged=flagged,
    )


def test_daily_report_handles_attendance_holiday_off_day_and_missing_checkout():
    day = date(2025, 5, 5)
    users = [
        _user(1, "Late Person", date(2025, 1, 1)),
        _user(2, "Manual Person", date(2025, 1, 1)),
        _user(3, "Absent Person", date(2025, 1, 1)),
        _user(4, "Not Yet Enrolled", date(2025, 5, 6)),
    ]
    records = [
        _record(
            1,
            day,
            "late",
            check_in=datetime(2025, 5, 5, 9, 25, tzinfo=KARACHI),
            check_out=datetime(2025, 5, 5, 17, 0, tzinfo=KARACHI),
            record_id=1,
        ),
        _record(
            2,
            day,
            "manual",
            check_in=datetime(2025, 5, 5, 9, 0, tzinfo=KARACHI),
            source="manual",
            flagged=True,
            record_id=2,
        ),
    ]
    report = build_daily_report(
        day,
        users=users,
        attendance_records=records,
        holidays={day},
        working_days={0, 1, 2, 3, 4},
    )

    rows = {row["name"]: row for row in report["rows"]}
    assert rows["Late Person"]["status"] == "late"
    assert rows["Late Person"]["worked_hours"] == 7.58
    assert rows["Manual Person"]["status"] == "present"
    assert rows["Manual Person"]["source"] == "manual"
    assert rows["Manual Person"]["flagged"] is True
    assert rows["Manual Person"]["worked_hours"] == "No check-out"
    assert rows["Absent Person"]["status"] == "holiday"
    assert "Not Yet Enrolled" not in rows

    off_day_report = build_daily_report(
        date(2025, 5, 4),
        users=users,
        attendance_records=[],
        holidays=set(),
        working_days={0, 1, 2, 3, 4},
    )
    assert {row["status"] for row in off_day_report["rows"]} == {"off-day"}


def test_monthly_report_excludes_holiday_off_days_and_pre_creation_days():
    month = date(2025, 3, 1)
    new_user = _user(10, "New Starter", date(2025, 3, 10))
    records = [
        _record(
            10,
            date(2025, 3, 10),
            "present",
            check_in=datetime(2025, 3, 10, 9, 0, tzinfo=KARACHI),
            check_out=datetime(2025, 3, 10, 17, 0, tzinfo=KARACHI),
            record_id=10,
        ),
        _record(
            10,
            date(2025, 3, 11),
            "late",
            check_in=datetime(2025, 3, 11, 9, 30, tzinfo=KARACHI),
            check_out=datetime(2025, 3, 11, 17, 0, tzinfo=KARACHI),
            record_id=11,
        ),
        _record(
            10,
            date(2025, 3, 12),
            "manual",
            check_in=datetime(2025, 3, 12, 9, 30, tzinfo=KARACHI),
            source="manual",
            flagged=True,
            record_id=12,
        ),
    ]
    report = build_monthly_report(
        month,
        users=[new_user],
        attendance_records=records,
        holidays={date(2025, 3, 3)},
        working_days={0, 1, 2, 3, 4},
    )

    row = report["rows"][0]
    assert row["days_present"] == 2
    assert row["days_late"] == 1
    assert row["days_absent"] == 13
    assert row["manual_entries"] == 1
    assert row["total_worked_hours"] == 15.5
    assert row["average_check_in_time"] == "9:20 AM"
    assert row["expected_working_days"] == 16
    assert row["attendance_percent"] == 18.75
    assert row["days"][0]["status"] == "off"
    assert row["days"][9]["status"] == "present"
    assert row["days"][11]["status"] == "present"


def test_monthly_zero_expected_days_is_na_and_removed_user_history_is_kept():
    month = date(2025, 6, 1)
    user = _user(20, "No Workdays", date(2025, 6, 1))
    removed_record = _record(
        None,
        date(2025, 6, 2),
        "late",
        check_in=datetime(2025, 6, 2, 9, 20, tzinfo=KARACHI),
        record_id=21,
    )

    zero_days = build_monthly_report(
        month,
        users=[user],
        attendance_records=[],
        holidays=set(),
        working_days=set(),
    )
    assert zero_days["rows"][0]["attendance_percent"] == "N/A"
    assert zero_days["rows"][0]["expected_working_days"] == 0

    removed = build_monthly_report(
        month,
        users=[],
        attendance_records=[removed_record],
        holidays=set(),
        working_days={0, 1, 2, 3, 4},
    )
    assert len(removed["rows"]) == 1
    assert removed["rows"][0]["name"] == "Removed user"
    assert removed["rows"][0]["days_late"] == 1


def test_anonymized_user_history_is_labeled_removed_without_employee_identifier():
    day = date(2025, 6, 3)
    removed_user = _user(
        30,
        "Deleted User 30",
        date(2025, 1, 1),
        active=False,
        employee_id="ANON-30-a1b2c3d4",
    )
    report = build_daily_report(
        day,
        users=[removed_user],
        attendance_records=[
            _record(
                30,
                day,
                "late",
                check_in=datetime(2025, 6, 3, 9, 20, tzinfo=KARACHI),
            )
        ],
        holidays=set(),
        working_days={0, 1, 2, 3, 4},
    )
    assert report["rows"][0]["name"] == "Removed user"
    assert report["rows"][0]["employee_id"] is None
    assert report["rows"][0]["status"] == "late"
    no_history_for_day = build_daily_report(
        day,
        users=[removed_user],
        attendance_records=[],
        holidays=set(),
        working_days={0, 1, 2, 3, 4},
    )
    assert no_history_for_day["rows"] == []


def _login(client, username: str, password: str) -> None:
    csrf_token = fetch_csrf_token(client)
    response = client.post(
        "/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRFToken": csrf_token},
    )
    assert response.status_code == 200


def _seed_report_data(app, employee_id: str = "EMP-REPORT"):
    with app.app_context():
        person = User(
            name="Present Person",
            employee_id=employee_id,
            active=True,
            created_at=datetime(2025, 1, 1, tzinfo=KARACHI),
        )
        db.session.add(person)
        db.session.flush()
        db.session.add(
            AttendanceRecord(
                user_id=person.id,
                date=date(2025, 5, 5),
                check_in=datetime(2025, 5, 5, 9, 0, tzinfo=KARACHI),
                check_out=datetime(2025, 5, 5, 17, 0, tzinfo=KARACHI),
                status="present",
                source="auto",
                flagged=False,
            )
        )
        db.session.add(Holiday(date=date(2025, 5, 6), name="Founders Day"))
        db.session.commit()
        return person.id


def _assert_no_biometric_data(value):
    if isinstance(value, dict):
        forbidden = {"embedding", "face_encoding", "face_image", "biometric_data", "image"}
        assert not forbidden.intersection(key.casefold() for key in value)
        for nested in value.values():
            _assert_no_biometric_data(nested)
    elif isinstance(value, list):
        for nested in value:
            _assert_no_biometric_data(nested)


def test_report_apis_require_auth_and_viewer_can_read_and_export(app, client, seeded_admin):
    person_id = _seed_report_data(app)
    assert client.get("/api/reports/daily?date=2025-05-05").status_code == 401

    with app.app_context():
        db.session.add(
            Admin(
                username="report-viewer",
                password_hash=hash_password("ViewerPass!123"),
                role="viewer",
                active=True,
            )
        )
        db.session.commit()

    _login(client, "report-viewer", "ViewerPass!123")
    daily = client.get("/api/reports/daily?date=2025-05-05")
    monthly = client.get("/api/reports/monthly?month=2025-05")
    assert daily.status_code == 200
    assert monthly.status_code == 200
    assert daily.get_json()["rows"][0]["user_id"] == person_id
    assert any(row["name"] == "Present Person" for row in monthly.get_json()["rows"])
    _assert_no_biometric_data(daily.get_json())
    _assert_no_biometric_data(monthly.get_json())

    exported = client.get("/api/reports/export?type=daily&date=2025-05-05&format=csv")
    assert exported.status_code == 200
    assert exported.headers["Content-Disposition"].endswith(
        'filename=presence-daily-2025-05-05.csv'
    )
    assert exported.data.startswith(b"\xef\xbb\xbf")


def test_report_api_rejects_bad_and_future_periods_with_clear_messages(app, client, seeded_admin):
    _login(client, seeded_admin.username, seeded_admin.password)
    bad_date = client.get("/api/reports/daily?date=2025-02-31")
    assert bad_date.status_code == 400
    assert "YYYY-MM-DD" in bad_date.get_json()["error"]

    bad_future_date = today_karachi() + timedelta(days=1)
    future_date = client.get(f"/api/reports/daily?date={bad_future_date.isoformat()}")
    assert future_date.status_code == 400
    assert "future" in future_date.get_json()["error"].casefold()

    future = (today_karachi().replace(day=1))
    if future.month == 12:
        future = future.replace(year=future.year + 1, month=1)
    else:
        future = future.replace(month=future.month + 1)
    future_month = client.get(f"/api/reports/monthly?month={future:%Y-%m}")
    assert future_month.status_code == 400
    assert "future" in future_month.get_json()["error"].casefold()

    invalid_export = client.get("/api/reports/export?type=weekly&format=csv")
    assert invalid_export.status_code == 400
    assert "type" in invalid_export.get_json()["error"].casefold()


def test_all_export_formats_are_openable_and_audited_without_report_contents(app, client, seeded_admin):
    _seed_report_data(app)
    _login(client, seeded_admin.username, seeded_admin.password)
    exports = {
        "csv": ("text/csv", ".csv"),
        "xlsx": ("spreadsheetml.sheet", ".xlsx"),
        "pdf": ("application/pdf", ".pdf"),
    }
    results = {}
    for extension, (content_type, suffix) in exports.items():
        response = client.get(
            f"/api/reports/export?type=daily&date=2025-05-05&format={extension}"
        )
        assert response.status_code == 200
        assert content_type in response.headers["Content-Type"]
        assert len(response.data) > 100
        assert response.headers["Content-Disposition"].endswith(
            f"filename=presence-daily-2025-05-05{suffix}"
        )
        results[extension] = response.data

    workbook = load_workbook(io.BytesIO(results["xlsx"]), data_only=True)
    sheet = workbook["Report"]
    sheet_text = " ".join(
        str(cell.value) for row in sheet.iter_rows() for cell in row if cell.value is not None
    )
    assert "Daily Attendance Report" in sheet_text
    assert "Present Person" in sheet_text
    assert 8 in [cell.value for row in sheet.iter_rows() for cell in row]
    headers = [cell.value for cell in sheet[5]]
    status_cell = sheet.cell(6, headers.index("Status") + 1)
    assert status_cell.fill.fgColor.rgb.endswith("E3F3E9")

    pdf_text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(results["pdf"])).pages)
    assert "Daily Attendance Report" in pdf_text
    assert "Present Person" in pdf_text
    assert "8" in pdf_text

    monthly_xlsx = client.get(
        "/api/reports/export?type=monthly&month=2025-05&format=xlsx"
    )
    monthly_book = load_workbook(io.BytesIO(monthly_xlsx.data), data_only=True)
    assert "Summary" in monthly_book.sheetnames
    monthly_summary = " ".join(
        str(cell.value)
        for row in monthly_book["Summary"].iter_rows()
        for cell in row
        if cell.value is not None
    )
    assert "Monthly Attendance Summary" in monthly_summary
    assert "Present Person" in " ".join(
        str(cell.value)
        for row in monthly_book["Report"].iter_rows()
        for cell in row
        if cell.value is not None
    )
    monthly_pdf = client.get(
        "/api/reports/export?type=monthly&month=2025-05&format=pdf"
    )
    monthly_pdf_text = "\n".join(
        page.extract_text() or ""
        for page in PdfReader(io.BytesIO(monthly_pdf.data)).pages
    )
    assert "Monthly Attendance Report" in monthly_pdf_text
    assert "Present Person" in monthly_pdf_text
    assert "8" in monthly_pdf_text
    assert "Generated:" in monthly_pdf_text and "PKT" in monthly_pdf_text
    assert "\ufffd" not in monthly_pdf_text

    with app.app_context():
        logs = AuditLog.query.filter_by(action="report.export").order_by(AuditLog.id).all()
        assert len(logs) == 5
        for log in logs:
            details = json.loads(log.details)
            assert details["format"] in exports
            assert details["type"] in {"daily", "monthly"}
            assert details["period"] in {"2025-05-05", "2025-05"}
            assert "Present Person" not in log.details
            assert "embedding" not in log.details.casefold()


def test_csv_and_xlsx_exports_neutralize_formula_injection(app, client, seeded_admin):
    _seed_report_data(app, employee_id="+SUM(1,1)")
    with app.app_context():
        person = User.query.filter_by(employee_id="+SUM(1,1)").one()
        person.name = "=HYPERLINK(\"https://example.invalid\",\"click\")"
        db.session.commit()
    _login(client, seeded_admin.username, seeded_admin.password)

    csv_response = client.get(
        "/api/reports/export?type=daily&date=2025-05-05&format=csv"
    )
    csv_rows = list(csv.reader(io.StringIO(csv_response.data.decode("utf-8-sig"))))
    header_row = next(index for index, row in enumerate(csv_rows) if row and row[0] == "Name")
    assert csv_rows[header_row + 1][0].startswith("'=")
    assert csv_rows[header_row + 1][1].startswith("'+")

    xlsx_response = client.get(
        "/api/reports/export?type=daily&date=2025-05-05&format=xlsx"
    )
    workbook = load_workbook(io.BytesIO(xlsx_response.data), data_only=False)
    sheet = workbook["Report"]
    headers = [cell.value for cell in sheet[5]]
    name_col = headers.index("Name") + 1
    employee_col = headers.index("Employee ID") + 1
    assert sheet.cell(6, name_col).value.startswith("'=")
    assert sheet.cell(6, employee_col).value.startswith("'+")


def test_exports_use_human_periods_generated_time_and_one_decimal_hours():
    report = {
        "type": "monthly",
        "month": "2026-11",
        "timezone": "Asia/Karachi",
        "generated_at": "2026-12-07T10:44:59.876543+05:00",
        "summary": {
            "days_present": 12,
            "days_late": 3,
            "days_absent": 1,
            "manual_entries": 2,
            "total_worked_hours": 123.04,
            "expected_working_days": 20,
            "attendance_percent": 75.0,
        },
        "rows": [
            {
                "name": "Hours Person",
                "employee_id": "EMP-1",
                "days_present": 12,
                "days_late": 3,
                "days_absent": 1,
                "manual_entries": 2,
                "total_worked_hours": 8.0,
                "average_check_in_time": "08:45",
                "attendance_percent": 75.0,
                "days": [{"status": "present", "label": "November 1: present"}],
            }
        ],
    }

    csv_bytes = build_report_export(report, "csv")
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    csv_rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
    assert csv_rows[1] == ["Period: November 2026"]
    assert csv_rows[2] == ["Generated: 7 Dec 2026, 10:44 AM PKT"]
    csv_header_index = next(index for index, row in enumerate(csv_rows) if row and row[0] == "Name")
    csv_headers = csv_rows[csv_header_index]
    csv_data = csv_rows[csv_header_index + 1]
    assert csv_data[csv_headers.index("Total worked hours")] == "8.0"
    assert csv_data[csv_headers.index("Average check-in")] == "8:45 AM"

    workbook = load_workbook(io.BytesIO(build_report_export(report, "xlsx")), data_only=False)
    sheet = workbook["Report"]
    assert sheet["A2"].value == "Period: November 2026"
    assert sheet["A3"].value == "Generated: 7 Dec 2026, 10:44 AM PKT"
    headers = [cell.value for cell in sheet[5]]
    worked_cell = sheet.cell(6, headers.index("Total worked hours") + 1)
    assert worked_cell.value == 8.0
    assert worked_cell.number_format == "0.0"
    assert worked_cell.alignment.horizontal == "right"
    avg_cell = sheet.cell(6, headers.index("Average check-in") + 1)
    assert avg_cell.value == "8:45 AM"
    assert avg_cell.alignment.horizontal == "right"
    summary_sheet = workbook["Summary"]
    summary_worked_row = next(
        row[0].row
        for row in summary_sheet.iter_rows(min_row=6)
        if row[0].value == "Total worked hours"
    )
    assert summary_sheet.cell(summary_worked_row, 2).number_format == "0.0"

    pdf_text = "\n".join(
        page.extract_text() or ""
        for page in PdfReader(io.BytesIO(build_report_export(report, "pdf"))).pages
    )
    assert "Period: November 2026" in pdf_text
    assert "Generated: 7 Dec 2026, 10:44 AM PKT" in pdf_text
    assert "Present\n12" in pdf_text
    assert "Worked hours\n123.0" in pdf_text
    assert "Hours Person" in pdf_text
    assert "8.0" in pdf_text
    assert "8:45 AM" in pdf_text

    daily_report = {
        "type": "daily",
        "date": "2026-12-07",
        "generated_at": "2026-12-07T10:44:59.876543+05:00",
        "summary": {
            "present": 1,
            "late": 0,
            "absent": 0,
            "attendance_percent": 100.0,
        },
        "rows": [
            {
                "name": "Hours Person",
                "employee_id": "EMP-1",
                "status": "present",
                "check_in": "08:45",
                "check_out": "17:00",
                "worked_hours": 8.04,
                "source": "auto",
                "flagged": False,
            }
        ],
    }
    daily_csv = build_report_export(daily_report, "csv").decode("utf-8-sig")
    assert "Period: Mon 7 Dec 2026" in daily_csv
    assert "8:45 AM" in daily_csv
    assert "5:00 PM" in daily_csv
    assert "8.0" in daily_csv
    daily_xlsx = load_workbook(
        io.BytesIO(build_report_export(daily_report, "xlsx")), data_only=True
    )
    assert daily_xlsx["Report"]["A2"].value == "Period: Mon 7 Dec 2026"
    daily_pdf_text = "\n".join(
        page.extract_text() or ""
        for page in PdfReader(io.BytesIO(build_report_export(daily_report, "pdf"))).pages
    )
    assert "Mon 7 Dec 2026" in daily_pdf_text
    assert "8:45 AM" in daily_pdf_text
    assert "5:00 PM" in daily_pdf_text
    assert "8.0" in daily_pdf_text

    # Verify explicit 24h report formatting option
    daily_report_24 = {**daily_report, "time_format": "24h"}
    csv_24 = build_report_export(daily_report_24, "csv").decode("utf-8-sig")
    assert "Generated: 7 Dec 2026, 10:44 PKT" in csv_24
    assert "08:45" in csv_24
    assert "17:00" in csv_24
