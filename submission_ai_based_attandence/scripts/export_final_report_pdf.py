"""Convert docs/FINAL_REPORT.md into Programs/Presence_Final_Report.pdf using ReportLab."""

from __future__ import annotations

import re
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    LongTable,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    TableStyle,
)

ROOT = Path(__file__).resolve().parents[1]
SOURCE_MD = ROOT / "docs" / "FINAL_REPORT.md"
OUTPUT_PDF = ROOT / "Programs" / "Presence_Final_Report.pdf"


def _inline_markup(text: str) -> str:
    """Convert basic Markdown bold, italic, code, and links to ReportLab Paragraph XML."""
    raw = text.strip()
    parts: list[str] = []
    # Split out inline code first so regexes don't mangle backtick contents
    segments = re.split(r"(`[^`]+`)", raw)
    for seg in segments:
        if seg.startswith("`") and seg.endswith("`") and len(seg) >= 2:
            code_txt = escape(seg[1:-1])
            parts.append(f'<font name="Courier" size="8.5" color="#0F766E">{code_txt}</font>')
            continue
        escaped = escape(seg)
        escaped = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", escaped)
        escaped = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", escaped)
        escaped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", escaped)
        parts.append(escaped)
    return "".join(parts)


def _draw_chrome(canvas, doc) -> None:
    canvas.saveState()
    page_w, _ = A4
    canvas.setStrokeColor(colors.HexColor("#DCD9D0"))
    canvas.setLineWidth(0.5)
    canvas.line(16 * mm, 13 * mm, page_w - 16 * mm, 13 * mm)
    canvas.setFont("PresenceInter", 7.5)
    canvas.setFillColor(colors.HexColor("#616771"))
    canvas.drawString(16 * mm, 8.5 * mm, "Presence — Final Project Report | Confidential Handover Documentation")
    canvas.drawRightString(page_w - 16 * mm, 8.5 * mm, f"Page {doc.page}")
    canvas.restoreState()


def build_final_report_pdf(source_md: Path = SOURCE_MD, output_pdf: Path = OUTPUT_PDF) -> Path:
    """Parse docs/FINAL_REPORT.md and write a formatted PDF via ReportLab."""
    font_dir = ROOT / "app" / "static" / "fonts"
    pdfmetrics.registerFont(TTFont("PresenceFraunces", str(font_dir / "fraunces-latin.ttf")))
    pdfmetrics.registerFont(TTFont("PresenceInter", str(font_dir / "inter-latin.ttf")))

    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(output_pdf),
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title="Presence — AI-Powered Face-Recognition Attendance System Final Report",
        author="Presence Project Team",
    )

    styles = getSampleStyleSheet()
    h1_style = ParagraphStyle(
        "ReportH1",
        parent=styles["Heading1"],
        fontName="PresenceFraunces",
        fontSize=19,
        leading=24,
        textColor=colors.HexColor("#15181B"),
        spaceAfter=6,
    )
    h2_style = ParagraphStyle(
        "ReportH2",
        parent=styles["Heading2"],
        fontName="PresenceFraunces",
        fontSize=13,
        leading=17,
        textColor=colors.HexColor("#0F766E"),
        spaceBefore=10,
        spaceAfter=4,
    )
    h3_style = ParagraphStyle(
        "ReportH3",
        parent=styles["Heading3"],
        fontName="PresenceInter",
        fontSize=10.5,
        leading=14,
        textColor=colors.HexColor("#15181B"),
        spaceBefore=7,
        spaceAfter=3,
    )
    body_style = ParagraphStyle(
        "ReportBody",
        parent=styles["Normal"],
        fontName="PresenceInter",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#22262A"),
        spaceAfter=5,
        alignment=TA_LEFT,
    )
    bullet_style = ParagraphStyle(
        "ReportBullet",
        parent=body_style,
        leftIndent=12,
        firstLineIndent=-8,
        spaceAfter=3,
    )
    code_style = ParagraphStyle(
        "ReportCode",
        fontName="Courier",
        fontSize=7.5,
        leading=10,
        textColor=colors.HexColor("#1E293B"),
        backColor=colors.HexColor("#F5F4EF"),
        borderColor=colors.HexColor("#DCD9D0"),
        borderWidth=0.5,
        borderPadding=6,
    )
    tbl_head = ParagraphStyle(
        "ReportTblHead",
        fontName="PresenceInter",
        fontSize=7.5,
        leading=10,
        textColor=colors.white,
    )
    tbl_cell = ParagraphStyle(
        "ReportTblCell",
        fontName="PresenceInter",
        fontSize=7.5,
        leading=10,
        textColor=colors.HexColor("#15181B"),
    )

    lines = source_md.read_text(encoding="utf-8").splitlines()
    story = []
    i = 0
    page_usable_w = A4[0] - 32 * mm

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        if stripped == "---":
            story.append(Spacer(1, 4))
            story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#DCD9D0")))
            story.append(Spacer(1, 5))
            i += 1
            continue

        # Code block / Mermaid block
        if stripped.startswith("```"):
            lang = stripped[3:].strip().lower()
            block_lines: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block_lines.append(lines[i])
                i += 1
            i += 1
            if lang == "mermaid":
                story.append(
                    Paragraph(
                        "<b>System Flow Summary:</b> Kiosk Browser (getUserMedia, adaptive ~2-5 fps JPEG) "
                        "-&gt; Flask API &amp; Recognition Pipeline (SCRFD + ArcFace + Margin + 3-Frame Streak + "
                        "Timed Liveness) &lt;-&gt; Cached Encrypted Embedding Matrix &amp; SQLite (WAL) Database; "
                        "Admin Browser &amp; Cron Jobs access Auth/Admin/API Blueprints over CSRF-protected sessions.",
                        body_style,
                    )
                )
            else:
                story.append(Preformatted("\n".join(block_lines), code_style))
                story.append(Spacer(1, 4))
            continue

        # Headings
        if stripped.startswith("# "):
            story.append(Paragraph(_inline_markup(stripped[2:]), h1_style))
            i += 1
            continue
        if stripped.startswith("## "):
            story.append(Paragraph(_inline_markup(stripped[3:]), h2_style))
            i += 1
            continue
        if stripped.startswith("### ") or stripped.startswith("#### "):
            heading_txt = stripped.lstrip("#").strip()
            story.append(Paragraph(_inline_markup(heading_txt), h3_style))
            i += 1
            continue

        # Markdown table
        if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\|\s*:?-{2,}", lines[i + 1].strip()):
            table_lines = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            headers = [c.strip() for c in table_lines[0].strip("|").split("|")]
            data_rows = [
                [c.strip() for c in row.strip("|").split("|")]
                for row in table_lines[2:]
            ]
            col_count = max(1, len(headers))
            if col_count == 5:
                col_widths = [page_usable_w * w for w in (0.06, 0.17, 0.30, 0.23, 0.24)]
            elif col_count == 4:
                col_widths = [page_usable_w * w for w in (0.28, 0.24, 0.24, 0.24)]
            else:
                col_widths = [page_usable_w / col_count] * col_count
            rendered = [[Paragraph(f"<b>{_inline_markup(h)}</b>", tbl_head) for h in headers]]
            for row in data_rows:
                padded = (row + [""] * col_count)[:col_count]
                rendered.append([Paragraph(_inline_markup(cell), tbl_cell) for cell in padded])
            tbl = LongTable(rendered, colWidths=col_widths, repeatRows=1)
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F766E")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAF8F4")]),
                        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#DCD9D0")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                        ("LEFTPADDING", (0, 0), (-1, -1), 5),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ]
                )
            )
            story.append(tbl)
            story.append(Spacer(1, 6))
            continue

        # Blockquote / notice
        if stripped.startswith("> "):
            story.append(Paragraph(f"<i>{_inline_markup(stripped[2:])}</i>", body_style))
            i += 1
            continue

        # Bullet / numbered list item
        m_num = re.match(r"^(\d+\.)\s+(.*)$", stripped)
        if stripped.startswith("- ") or m_num:
            prefix = f"<b>{escape(m_num.group(1))}</b> " if m_num else "• "
            text_body = m_num.group(2) if m_num else stripped[2:]
            story.append(Paragraph(prefix + _inline_markup(text_body), bullet_style))
            i += 1
            continue

        # Regular paragraph (merge consecutive non-empty prose lines)
        para_lines = [stripped]
        i += 1
        while (
            i < len(lines)
            and lines[i].strip()
            and not lines[i].strip().startswith(("#", "- ", "|", "```", "> ", "---"))
            and not re.match(r"^\d+\.\s+", lines[i].strip())
        ):
            para_lines.append(lines[i].strip())
            i += 1
        story.append(Paragraph(_inline_markup(" ".join(para_lines)), body_style))

    doc.build(story, onFirstPage=_draw_chrome, onLaterPages=_draw_chrome)
    return output_pdf


if __name__ == "__main__":
    result = build_final_report_pdf()
    print(f"Generated PDF: {result} ({result.stat().st_size} bytes)")
