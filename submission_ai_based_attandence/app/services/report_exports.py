"""CSV, XLSX, and PDF serialization for sanitized attendance reports."""

from __future__ import annotations

import csv
import io
from datetime import date
from pathlib import Path
from typing import Any

from app.time_format import (
    format_generated_at,
    format_time,
    get_time_format,
    normalize_time_format,
)

EXPORT_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}

_STATUS_FILLS = {
    "present": "E3F3E9",
    "late": "FDF0DB",
    "absent": "FCE8E6",
    "holiday": "EFECE4",
    "off-day": "EFECE4",
    "off": "EFECE4",
}
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
_NUMERIC_COLUMNS = {
    "Present",
    "Late",
    "Absent",
    "Days present",
    "Days late",
    "Days absent",
    "Manual",
    "Manual entries",
    "Hours",
    "Worked hours",
    "Total worked hours",
    "Attendance %",
}
_TIME_COLUMNS = {
    "Check-in",
    "Check-out",
    "Average check-in",
    "Avg check-in",
}
_RIGHT_ALIGNED_COLUMNS = _NUMERIC_COLUMNS | _TIME_COLUMNS


def build_report_export(report: dict[str, Any], export_format: str) -> bytes:
    """Serialize a report to the requested format without exposing biometric data."""
    if export_format == "csv":
        return _build_csv(report)
    if export_format == "xlsx":
        return _build_xlsx(report)
    if export_format == "pdf":
        return _build_pdf(report)
    raise ValueError(f"Unsupported report format: {export_format}")


def _build_csv(report: dict[str, Any]) -> bytes:
    rows, headers = _tabular_rows(report, include_day_columns=True)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    title = "Daily Attendance Report" if report["type"] == "daily" else "Monthly Attendance Report"
    writer.writerow([title])
    writer.writerow([f"Period: {_period_label(report)}"])
    writer.writerow([_generated_at_label(report)])
    writer.writerow([])
    writer.writerow([_safe_cell(value) for value in headers])
    for row in rows:
        writer.writerow(
            [
                _safe_cell(_format_export_cell(header, value))
                for header, value in zip(headers, row, strict=True)
            ]
        )
    return output.getvalue().encode("utf-8-sig")


def _build_xlsx(report: dict[str, Any]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Report"
    title = "Daily Attendance Report" if report["type"] == "daily" else "Monthly Attendance Report"
    period = _period_label(report)
    sheet.append([_safe_cell(title)])
    sheet.append([_safe_cell(f"Period: {period}")])
    sheet.append([_safe_cell(_generated_at_label(report))])
    sheet.append([])
    rows, headers = _tabular_rows(report, include_day_columns=True)
    sheet.append([_safe_cell(value) for value in headers])
    header_row = sheet.max_row
    for row in rows:
        sheet.append([_safe_cell(value) for value in row])

    header_fill = PatternFill("solid", fgColor="0F766E")
    for cell in sheet[header_row]:
        cell.fill = header_fill
        cell.font = Font(name="Inter", bold=True, color="FFFFFF")
        cell.alignment = Alignment(
            horizontal="right" if cell.value in _RIGHT_ALIGNED_COLUMNS else "left",
            vertical="center",
            wrap_text=True,
        )
    sheet.row_dimensions[header_row].height = 30
    sheet.freeze_panes = f"A{header_row + 1}"
    sheet.auto_filter.ref = f"A{header_row}:{get_column_letter(sheet.max_column)}{sheet.max_row}"

    for column in range(1, sheet.max_column + 1):
        values = [str(sheet.cell(row, column).value or "") for row in range(1, sheet.max_row + 1)]
        width = min(max(max((len(value) for value in values), default=10) + 2, 12), 28)
        sheet.column_dimensions[get_column_letter(column)].width = width

    status_column = headers.index("Status") + 1 if "Status" in headers else None
    day_start = headers.index("Day 01") + 1 if "Day 01" in headers else None
    for row_num in range(header_row + 1, sheet.max_row + 1):
        for column in range(1, sheet.max_column + 1):
            cell = sheet.cell(row_num, column)
            header = headers[column - 1]
            cell.font = Font(
                name="JetBrains Mono" if header in _TIME_COLUMNS else "Inter",
                color="15181B",
            )
            cell.alignment = Alignment(
                horizontal="right" if header in _RIGHT_ALIGNED_COLUMNS else "left",
                vertical="top",
                wrap_text=True,
            )
            if header in {"Worked hours", "Total worked hours"} and isinstance(
                cell.value, (int, float)
            ):
                cell.number_format = "0.0"
            if column == status_column or (day_start is not None and column >= day_start):
                fill = _STATUS_FILLS.get(str(cell.value).lower())
                if fill:
                    cell.fill = PatternFill("solid", fgColor=fill)

    if report["type"] == "monthly":
        summary_sheet = workbook.create_sheet("Summary")
        summary_sheet.append(["Monthly Attendance Summary"])
        summary_sheet.append([f"Period: {period}"])
        summary_sheet.append([_safe_cell(_generated_at_label(report))])
        summary_sheet.append([])
        summary_sheet.append(["Metric", "Value"])
        for cell in summary_sheet[5]:
            cell.fill = header_fill
            cell.font = Font(name="Inter", bold=True, color="FFFFFF")
        summary_labels = (
            ("Days present", "days_present"),
            ("Days late", "days_late"),
            ("Days absent", "days_absent"),
            ("Manual entries", "manual_entries"),
            ("Total worked hours", "total_worked_hours"),
            ("Expected working days", "expected_working_days"),
            ("Attendance percent", "attendance_percent"),
        )
        for label, key in summary_labels:
            summary_sheet.append([_safe_cell(label), _safe_cell(report["summary"][key])])
        summary_sheet.column_dimensions["A"].width = 28
        summary_sheet.column_dimensions["B"].width = 22
        summary_sheet.freeze_panes = "A6"
        for row in summary_sheet.iter_rows(min_row=1):
            for cell in row:
                cell.font = Font(name="Inter", bold=cell.row in (1, 5), color="15181B")
                if cell.column == 2 and cell.row >= 6:
                    cell.alignment = Alignment(horizontal="right")
                if (
                    cell.column == 2
                    and cell.row >= 6
                    and summary_sheet.cell(cell.row, 1).value == "Total worked hours"
                    and isinstance(cell.value, (int, float))
                ):
                    cell.number_format = "0.0"

    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _build_pdf(report: dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from reportlab.platypus import (
        LongTable,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    font_dir = Path(__file__).parents[1] / "static" / "fonts"
    pdfmetrics.registerFont(TTFont("PresenceFraunces", str(font_dir / "fraunces-latin.ttf")))
    pdfmetrics.registerFont(TTFont("PresenceInter", str(font_dir / "inter-latin.ttf")))

    is_monthly = report["type"] == "monthly"
    page_size = landscape(A4) if is_monthly else A4
    output = io.BytesIO()
    title = "Monthly Attendance Report" if is_monthly else "Daily Attendance Report"
    period = _period_label(report)
    doc = SimpleDocTemplate(
        output,
        pagesize=page_size,
        rightMargin=14 * mm,
        leftMargin=14 * mm,
        topMargin=17 * mm,
        bottomMargin=18 * mm,
        title=title,
        author="Presence",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PresenceTitle",
        parent=styles["Title"],
        fontName="PresenceFraunces",
        fontSize=20,
        leading=24,
        alignment=TA_LEFT,
        textColor=colors.HexColor("#15181B"),
        spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "PresenceMeta",
        parent=styles["Normal"],
        fontName="PresenceInter",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#4A5057"),
    )
    cell_style = ParagraphStyle(
        "PresenceCell",
        parent=styles["Normal"],
        fontName="PresenceInter",
        fontSize=7,
        leading=9,
        textColor=colors.HexColor("#15181B"),
        splitLongWords=True,
    )
    right_cell_style = ParagraphStyle(
        "PresenceCellRight",
        parent=cell_style,
        alignment=TA_RIGHT,
    )
    header_style = ParagraphStyle(
        "PresenceHeader",
        parent=cell_style,
        fontName="PresenceInter",
        fontSize=7,
        leading=8,
        textColor=colors.white,
    )
    right_header_style = ParagraphStyle(
        "PresenceHeaderRight",
        parent=header_style,
        alignment=TA_RIGHT,
    )

    story = [
        Paragraph(title, title_style),
        Paragraph(f"Period: {_escape_pdf(period)}", meta_style),
        Paragraph(_escape_pdf(_generated_at_label(report)), meta_style),
        Spacer(1, 5 * mm),
    ]

    pdf_rows, headers = _pdf_table_rows(report)
    table_data = [
        [
            Paragraph(
                _escape_pdf(header),
                right_header_style if header in _RIGHT_ALIGNED_COLUMNS else header_style,
            )
            for header in headers
        ],
        *[
            [
                Paragraph(
                    _escape_pdf(value),
                    right_cell_style if header in _RIGHT_ALIGNED_COLUMNS else cell_style,
                )
                for header, value in zip(headers, row, strict=True)
            ]
            for row in pdf_rows
        ],
    ]
    available_width = page_size[0] - 28 * mm
    summary_rows = _pdf_summary_rows(report)
    summary_style = ParagraphStyle(
        "PresenceSummaryCell",
        parent=meta_style,
        alignment=TA_LEFT,
        leading=12,
    )
    summary_data = [
        [
            Paragraph(
                f"{_escape_pdf(label)}<br/><b>{_escape_pdf(value)}</b>",
                summary_style,
            )
            for label, value in row
        ]
        for row in summary_rows
    ]
    summary_table = Table(
        summary_data,
        colWidths=[available_width / len(summary_rows[0])] * len(summary_rows[0]),
    )
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F6F4EF")),
                ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#DDD8CC")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.extend([summary_table, Spacer(1, 5 * mm)])

    weights = _pdf_column_weights(report["type"])
    col_widths = [available_width * weight / sum(weights) for weight in weights]
    table = LongTable(
        table_data,
        colWidths=col_widths,
        repeatRows=1,
        hAlign="LEFT",
        splitByRow=1,
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F766E")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#DDD8CC")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F6F4EF")]),
            ]
        )
    )
    for column, header in enumerate(headers):
        if header in _RIGHT_ALIGNED_COLUMNS:
            table.setStyle(
                TableStyle([("ALIGN", (column, 0), (column, -1), "RIGHT")])
            )
    status_col = headers.index("Status") if "Status" in headers else None
    if status_col is not None:
        for row_num, row in enumerate(pdf_rows, start=1):
            fill = _STATUS_FILLS.get(str(row[status_col]).lower())
            if fill:
                table.setStyle(
                    TableStyle(
                        [("BACKGROUND", (status_col, row_num), (status_col, row_num), colors.HexColor(f"#{fill}"))]
                    )
                )
    story.append(table)

    class PageNumberCanvas(canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            page_count = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self.setFont("PresenceInter", 7)
                self.setFillColor(colors.HexColor("#5A6068"))
                self.drawRightString(
                    page_size[0] - 14 * mm,
                    9 * mm,
                    f"Page {self._pageNumber} of {page_count}",
                )
                super().showPage()
            super().save()

    doc.build(story, canvasmaker=PageNumberCanvas)
    return output.getvalue()


def _report_time_format(report: dict[str, Any]) -> str:
    raw = report.get("time_format")
    if raw:
        return normalize_time_format(raw)
    return get_time_format()


def _tabular_rows(report: dict[str, Any], *, include_day_columns: bool) -> tuple[list[list[Any]], list[str]]:
    fmt = _report_time_format(report)
    if report["type"] == "daily":
        headers = [
            "Name",
            "Employee ID",
            "Status",
            "Check-in",
            "Check-out",
            "Worked hours",
            "Source",
            "Flagged",
        ]
        rows = [
            [
                row["name"],
                row["employee_id"] or "",
                row["status"],
                format_time(row["check_in"], time_format=fmt, empty=""),
                format_time(row["check_out"], time_format=fmt, empty=""),
                row["worked_hours"] if row["worked_hours"] is not None else "",
                row["source"] or "",
                "Yes" if row["flagged"] else "No",
            ]
            for row in report["rows"]
        ]
        return rows, headers

    headers = [
        "Name",
        "Employee ID",
        "Days present",
        "Days late",
        "Days absent",
        "Manual entries",
        "Total worked hours",
        "Average check-in",
        "Attendance %",
    ]
    if include_day_columns and report["rows"]:
        headers.extend(
            f"Day {day:02d}"
            for day in range(1, len(report["rows"][0]["days"]) + 1)
        )
    rows = []
    for row in report["rows"]:
        values = [
            row["name"],
            row["employee_id"] or "",
            row["days_present"],
            row["days_late"],
            row["days_absent"],
            row["manual_entries"],
            row["total_worked_hours"],
            format_time(row["average_check_in_time"], time_format=fmt, empty=""),
            row["attendance_percent"],
        ]
        if include_day_columns:
            values.extend(day["status"] for day in row["days"])
        rows.append(values)
    return rows, headers


def _pdf_table_rows(report: dict[str, Any]) -> tuple[list[list[str]], list[str]]:
    fmt = _report_time_format(report)
    if report["type"] == "daily":
        headers = [
            "Name",
            "Employee ID",
            "Status",
            "Check-in",
            "Check-out",
            "Hours",
            "Source",
            "Flagged",
        ]
        rows = [
            [
                row["name"],
                row["employee_id"] or "—",
                row["status"],
                format_time(row["check_in"], time_format=fmt, empty="—"),
                format_time(row["check_out"], time_format=fmt, empty="—"),
                _format_hours(row["worked_hours"]),
                row["source"] or "—",
                "Yes" if row["flagged"] else "No",
            ]
            for row in report["rows"]
        ]
        return rows, headers
    headers = [
        "Name",
        "Employee ID",
        "Present",
        "Late",
        "Absent",
        "Manual",
        "Hours",
        "Avg check-in",
        "Attendance %",
    ]
    rows = [
        [
            row["name"],
            row["employee_id"] or "—",
            str(row["days_present"]),
            str(row["days_late"]),
            str(row["days_absent"]),
            str(row["manual_entries"]),
            _format_hours(row["total_worked_hours"]),
            format_time(row["average_check_in_time"], time_format=fmt, empty="—"),
            (
                f"{row['attendance_percent']}%"
                if isinstance(row["attendance_percent"], (int, float))
                else "N/A"
            ),
        ]
        for row in report["rows"]
    ]
    return rows, headers


def _pdf_column_weights(report_type: str) -> list[float]:
    if report_type == "daily":
        return [1.35, 1.05, 0.8, 0.75, 0.75, 0.8, 0.7, 0.55]
    return [1.5, 1.0, 0.55, 0.45, 0.55, 0.55, 0.65, 0.8, 0.8]


def _pdf_summary_rows(report: dict[str, Any]) -> list[list[tuple[str, str]]]:
    if report["type"] == "daily":
        summary = report["summary"]
        attendance = summary["attendance_percent"]
        attendance_text = f"{attendance}%" if isinstance(attendance, (int, float)) else attendance
        return [
            [("Present", str(summary["present"])), ("Late", str(summary["late"]))],
            [("Absent", str(summary["absent"])), ("Attendance", str(attendance_text))],
        ]
    summary = report["summary"]
    attendance = summary["attendance_percent"]
    attendance_text = f"{attendance}%" if isinstance(attendance, (int, float)) else attendance
    return [
        [
            ("Present", str(summary["days_present"])),
            ("Late", str(summary["days_late"])),
            ("Absent", str(summary["days_absent"])),
        ],
        [
            ("Manual", str(summary["manual_entries"])),
            ("Worked hours", _format_hours(summary["total_worked_hours"])),
            ("Attendance", str(attendance_text)),
        ],
    ]


def _period_label(report: dict[str, Any]) -> str:
    if report["type"] == "monthly":
        year, month = (int(value) for value in report["month"].split("-", 1))
        return f"{_MONTHS[month - 1]} {year}"
    report_date = date.fromisoformat(report["date"])
    return (
        f"{_WEEKDAYS[report_date.weekday()]} {report_date.day} "
        f"{_MONTHS[report_date.month - 1][:3]} {report_date.year}"
    )


def _generated_at_label(report: dict[str, Any]) -> str:
    return format_generated_at(
        report.get("generated_at"),
        time_format=_report_time_format(report),
    )


def _format_export_cell(header: str, value: Any) -> Any:
    if header in {"Worked hours", "Total worked hours"}:
        return _format_hours(value)
    return value


def _format_hours(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:.1f}"
    return str(value)


def _safe_cell(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def _escape_pdf(value: Any) -> str:
    text = str(value)
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
