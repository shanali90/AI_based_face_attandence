"""Generate styled Presentation & Handover PDFs using ReportLab.

Builds:
1. Presence_Final_Report.pdf (root deliverable + copy in Programs/Presence_Final_Report.pdf)
2. 00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.pdf
"""

from __future__ import annotations

import re
import shutil
import textwrap
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    Image,
    LongTable,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/shanali90/AI_based_face_attandence"

SOURCE_FINAL_MD = ROOT / "docs" / "FINAL_REPORT.md"
ROOT_FINAL_PDF = ROOT / "Presence_Final_Report.pdf"
PROGRAMS_FINAL_PDF = ROOT / "Programs" / "Presence_Final_Report.pdf"

SOURCE_SUPERVISOR_MD = ROOT / "00_IMPORTANT_FOR_SUPERVISOR" / "MUST_READ_SUPERVISOR.md"
SUPERVISOR_PDF = ROOT / "00_IMPORTANT_FOR_SUPERVISOR" / "MUST_READ_SUPERVISOR.pdf"

TEAL = colors.HexColor("#0F766E")
TEAL_LIGHT = colors.HexColor("#E6F4F1")
TEAL_MINT = colors.HexColor("#CCFBF1")
SLATE = colors.HexColor("#111827")
INK = colors.HexColor("#1F2937")
MUTED = colors.HexColor("#5C646B")
STONE = colors.HexColor("#FAF8F4")
STONE_ALT = colors.HexColor("#F4F2EC")
BORDER = colors.HexColor("#DCD9D0")
AMBER_BG = colors.HexColor("#FFFBEB")
AMBER_ACCENT = colors.HexColor("#B45309")

_FONTS_REGISTERED = False


def _register_fonts() -> None:
    """Register self-hosted fonts plus bold/italic family fallbacks once per process."""
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return
    font_dir = ROOT / "app" / "static" / "fonts"
    pdfmetrics.registerFont(TTFont("PresenceFraunces", str(font_dir / "fraunces-latin.ttf")))
    pdfmetrics.registerFont(TTFont("PresenceInter", str(font_dir / "inter-latin.ttf")))
    pdfmetrics.registerFontFamily(
        "PresenceInter",
        normal="PresenceInter",
        bold="Helvetica-Bold",
        italic="Helvetica-Oblique",
        boldItalic="Helvetica-BoldOblique",
    )
    pdfmetrics.registerFontFamily(
        "PresenceFraunces",
        normal="PresenceFraunces",
        bold="PresenceFraunces",
        italic="PresenceFraunces",
        boldItalic="PresenceFraunces",
    )
    _FONTS_REGISTERED = True


def _inline_markup(text: str) -> str:
    """Convert Markdown bold, italic, code, line breaks, and links to ReportLab XML."""
    raw = text.strip()
    tokens: list[str] = []

    def _stash(xml_snippet: str) -> str:
        idx = len(tokens)
        tokens.append(xml_snippet)
        return f"\uE000TOK{idx}\uE001"

    def _stash_code(match: re.Match[str]) -> str:
        code_txt = escape(match.group(1))
        return _stash(f'<font name="Courier" color="#0F766E">{code_txt}</font>')

    def _stash_br(_match: re.Match[str]) -> str:
        return _stash("<br/>")

    def _stash_link(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2)
        rendered_label = _inline_markup_inner(label)
        if target.startswith(("http://", "https://")):
            return _stash(f'<a href="{escape(target)}" color="#0F766E"><u>{rendered_label}</u></a>')
        return _stash(f'<font color="#0F766E">{rendered_label}</font>')

    # Stash inline code and <br> tags before escaping so bold spans wrapping `code` parse cleanly.
    staged = re.sub(r"`([^`]+)`", _stash_code, raw)
    staged = re.sub(r"<br\s*/?>", _stash_br, staged, flags=re.IGNORECASE)
    staged = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _stash_link, staged)

    escaped = escape(staged)
    escaped = re.sub(r"\*\*\*(.+?)\*\*\*", r"<b><i>\1</i></b>", escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*]+?)\*(?!\*)", r"<i>\1</i>", escaped)
    for idx, snippet in enumerate(tokens):
        escaped = escaped.replace(f"\uE000TOK{idx}\uE001", snippet)
    return escaped


def _inline_markup_inner(text: str) -> str:
    """Format inline label text (bold/italic/plain) cleanly inside link labels."""
    stripped = re.sub(r"`([^`]+)`", r"\1", text.strip())
    escaped = escape(stripped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*]+?)\*(?!\*)", r"<i>\1</i>", escaped)
    return escaped


def _make_chrome(header_title: str, doc_kind: str):
    """Build page header and footer callback matching the Presence palette."""

    def _draw(canvas, doc) -> None:
        canvas.saveState()
        width, height = A4

        if doc.page > 1:
            canvas.setStrokeColor(TEAL)
            canvas.setLineWidth(1.2)
            canvas.line(15 * mm, height - 12 * mm, width - 15 * mm, height - 12 * mm)

            canvas.setFont("PresenceInter", 7.5)
            canvas.setFillColor(MUTED)
            canvas.drawString(15 * mm, height - 10 * mm, header_title)
            canvas.drawRightString(width - 15 * mm, height - 10 * mm, f"Localhost Delivery · {REPO_URL}")

        canvas.setStrokeColor(BORDER)
        canvas.setLineWidth(0.6)
        canvas.line(15 * mm, 13 * mm, width - 15 * mm, 13 * mm)

        canvas.setFont("PresenceInter", 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(15 * mm, 8.8 * mm, f"Presence AI Attendance — {doc_kind}")
        canvas.drawRightString(width - 15 * mm, 8.8 * mm, f"Page {doc.page}")
        canvas.restoreState()

    return _draw


def _build_styles() -> dict[str, ParagraphStyle]:
    """Return consistent typographic styles for headings, body, tables, code, and callouts."""
    base = getSampleStyleSheet()
    return {
        "h2": ParagraphStyle(
            "PresH2",
            parent=base["Heading2"],
            fontName="PresenceFraunces",
            fontSize=12.5,
            leading=16,
            textColor=TEAL,
            spaceBefore=12,
            spaceAfter=4,
        ),
        "h3": ParagraphStyle(
            "PresH3",
            parent=base["Heading3"],
            fontName="PresenceInter",
            fontSize=10,
            leading=13.5,
            textColor=SLATE,
            spaceBefore=7,
            spaceAfter=3,
        ),
        "body": ParagraphStyle(
            "PresBody",
            parent=base["Normal"],
            fontName="PresenceInter",
            fontSize=8.8,
            leading=12.8,
            textColor=INK,
            spaceAfter=4.5,
            alignment=TA_LEFT,
        ),
        "bullet": ParagraphStyle(
            "PresBullet",
            parent=base["Normal"],
            fontName="PresenceInter",
            fontSize=8.8,
            leading=12.6,
            textColor=INK,
            leftIndent=12,
            firstLineIndent=-8,
            spaceAfter=3,
        ),
        "code": ParagraphStyle(
            "PresCode",
            fontName="Courier",
            fontSize=7.2,
            leading=9.6,
            textColor=colors.HexColor("#1E293B"),
        ),
        "tbl_head": ParagraphStyle(
            "PresTblHead",
            fontName="PresenceInter",
            fontSize=7.5,
            leading=9.8,
            textColor=colors.white,
        ),
        "tbl_cell": ParagraphStyle(
            "PresTblCell",
            fontName="PresenceInter",
            fontSize=7.4,
            leading=10.0,
            textColor=INK,
        ),
        "callout_title": ParagraphStyle(
            "PresCalloutTitle",
            fontName="PresenceInter",
            fontSize=9,
            leading=12,
            textColor=SLATE,
            spaceAfter=2,
        ),
        "callout_body": ParagraphStyle(
            "PresCalloutBody",
            fontName="PresenceInter",
            fontSize=8.3,
            leading=11.8,
            textColor=INK,
        ),
        "caption": ParagraphStyle(
            "PresCaption",
            fontName="PresenceInter",
            fontSize=7.4,
            leading=10.0,
            textColor=INK,
            alignment=TA_LEFT,
        ),
    }


def _build_cover_banner(
    usable_w: float,
    title: str,
    subtitle: str,
    badge_right: str,
) -> Table:
    """Create a dark-slate & deep-teal editorial cover header banner."""
    pill_left = Paragraph(
        '<font name="Courier" size="7.5" color="#CCFBF1"><b>PRESENCE · LOCALHOST DELIVERY</b></font>',
        ParagraphStyle("CoverPillL", fontName="PresenceInter", fontSize=7.5, leading=10),
    )
    pill_right = Paragraph(
        f'<font name="Courier" size="7.5" color="#E5E7EB"><b>{escape(badge_right)}</b></font>',
        ParagraphStyle("CoverPillR", fontName="PresenceInter", fontSize=7.5, leading=10, alignment=2),
    )
    hero_title = Paragraph(
        escape(title),
        ParagraphStyle(
            "CoverHero",
            fontName="PresenceFraunces",
            fontSize=17.5,
            leading=22,
            textColor=colors.white,
            spaceAfter=4,
        ),
    )
    hero_sub = Paragraph(
        f'{_inline_markup(subtitle)}<br/>'
        f'<font name="Courier" size="7.8" color="#CCFBF1"><b>Repository:</b> '
        f'<a href="{REPO_URL}" color="#FFFFFF"><u>{REPO_URL}</u></a> (Private)</font>',
        ParagraphStyle(
            "CoverSub",
            fontName="PresenceInter",
            fontSize=8.6,
            leading=12.4,
            textColor=TEAL_MINT,
        ),
    )

    top_bar = Table([[pill_left, pill_right]], colWidths=[usable_w * 0.52, usable_w * 0.48])
    top_bar.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), SLATE),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ]
        )
    )
    hero_box = Table([[hero_title], [hero_sub]], colWidths=[usable_w])
    hero_box.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), TEAL),
                ("TOPPADDING", (0, 0), (-1, 0), 10),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
                ("TOPPADDING", (0, 1), (-1, 1), 0),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 10),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ]
        )
    )
    outer = Table([[top_bar], [hero_box]], colWidths=[usable_w])
    outer.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("BOX", (0, 0), (-1, -1), 0.7, SLATE),
            ]
        )
    )
    return outer


def _build_kpi_row(usable_w: float) -> Table:
    """Create the 6-card executive verification KPI strip."""
    kpis = [
        ("137 / 137", "Pytest Passed"),
        ("26 / 26", "Playwright E2E"),
        ("19 / 19", "Security Checks"),
        ("0.2497", "Calibration Gap"),
        ("0", "Waitress 500s"),
        ("0", "Stored Raw Photos"),
    ]
    num_style = ParagraphStyle(
        "KpiNum",
        fontName="Courier",
        fontSize=11.5,
        leading=14,
        textColor=SLATE,
        alignment=TA_CENTER,
    )
    lbl_style = ParagraphStyle(
        "KpiLbl",
        fontName="PresenceInter",
        fontSize=7.0,
        leading=9.2,
        textColor=MUTED,
        alignment=TA_CENTER,
    )
    cells = [
        [[Paragraph(f"<b>{escape(val)}</b>", num_style)], [Paragraph(escape(lbl), lbl_style)]]
        for val, lbl in kpis
    ]
    row_cards = [
        Table(cell_rows, colWidths=[(usable_w / 6.0) - 3]) for cell_rows in cells
    ]
    for card in row_cards:
        card.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), STONE),
                    ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                    ("LINEABOVE", (0, 0), (-1, 0), 2.2, TEAL),
                    ("TOPPADDING", (0, 0), (-1, 0), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, 0), 1),
                    ("TOPPADDING", (0, 1), (-1, 1), 0),
                    ("BOTTOMPADDING", (0, 1), (-1, 1), 6),
                    ("LEFTPADDING", (0, 0), (-1, -1), 3),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
    outer = Table([row_cards], colWidths=[usable_w / 6.0] * 6)
    outer.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 1.5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 1.5),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return outer


def _build_callout(usable_w: float, title: str, body_md: str, styles: dict[str, ParagraphStyle], *, warn: bool = False) -> Table:
    """Render a left-accented shaded callout card."""
    bg = AMBER_BG if warn else TEAL_LIGHT
    accent = AMBER_ACCENT if warn else TEAL
    content = [
        [Paragraph(f"<b>{escape(title)}</b>", styles["callout_title"])],
        [Paragraph(_inline_markup(body_md), styles["callout_body"])],
    ]
    card = Table(content, colWidths=[usable_w])
    card.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), bg),
                ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                ("LINEBEFORE", (0, 0), (0, -1), 3.2, accent),
                ("TOPPADDING", (0, 0), (-1, 0), 6),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
                ("TOPPADDING", (0, 1), (-1, 1), 0),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 7),
                ("LEFTPADDING", (0, 0), (-1, -1), 9),
                ("RIGHTPADDING", (0, 0), (-1, -1), 9),
            ]
        )
    )
    return card


def _build_code_card(usable_w: float, block_lines: list[str], styles: dict[str, ParagraphStyle]) -> Table:
    """Wrap oversized lines and render fenced code inside a subtle shaded panel."""
    wrapped: list[str] = []
    for raw_line in block_lines:
        expanded = raw_line.expandtabs(4)
        if len(expanded) <= 95:
            wrapped.append(expanded)
            continue
        chunks = textwrap.wrap(
            expanded,
            width=95,
            break_long_words=True,
            break_on_hyphens=False,
            subsequent_indent="    ",
        )
        wrapped.extend(chunks or [expanded])

    pre = Preformatted("\n".join(wrapped), styles["code"])
    tbl = Table([[pre]], colWidths=[usable_w])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), STONE),
                ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                ("LINEBEFORE", (0, 0), (0, -1), 2.4, TEAL),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    return tbl


def _build_architecture_diagram(usable_w: float) -> Drawing:
    """Draw a vector 4-stage pipeline flow diagram with ReportLab shapes."""
    height = 114
    d = Drawing(usable_w, height)
    d.add(Rect(0, 0, usable_w, height, fillColor=STONE, strokeColor=BORDER, strokeWidth=0.6, rx=4, ry=4))

    box_w = 111
    gap = (usable_w - 16 - 4 * box_w) / 3.0
    box_h = 66
    y_box = 36

    stages = [
        ("1. Kiosk Browser", TEAL, TEAL_LIGHT, ["getUserMedia (<640px)", "Adaptive ~2-5 fps JPEG", "Live Bounding Box HUD"]),
        ("2. Recognize & Liveness", SLATE, colors.white, ["SCRFD + ArcFace 512-d", "Margin + 3-Frame Streak", "Turn/Blink + Replay MAD"]),
        ("3. Encrypted SQLite", TEAL, TEAL_LIGHT, ["12 Normalized Tables", "Fernet AES Embeddings", "DB State + Audit Log"]),
        ("4. Admin & Reports", SLATE, colors.white, ["Today + 5-Pose Register", "CSV / XLSX / PDF Export", "Settings + CLI Audits"]),
    ]
    arrow_labels = ["/api/recognize", "cosine >= 0.45", "Session / RBAC"]

    for idx, (heading, hdr_fill, body_fill, lines_txt) in enumerate(stages):
        x0 = 8 + idx * (box_w + gap)
        d.add(Rect(x0, y_box, box_w, box_h, fillColor=body_fill, strokeColor=BORDER, strokeWidth=0.7, rx=3, ry=3))
        d.add(Rect(x0, y_box + box_h - 17, box_w, 17, fillColor=hdr_fill, strokeColor=hdr_fill, strokeWidth=0))
        d.add(String(x0 + 5, y_box + box_h - 11.5, heading, fontName="Helvetica-Bold", fontSize=7.2, fillColor=colors.white))

        for line_i, line_str in enumerate(lines_txt):
            d.add(String(x0 + 5, y_box + box_h - 30 - line_i * 12, line_str, fontName="PresenceInter", fontSize=6.6, fillColor=INK))

        if idx < 3:
            ax_start = x0 + box_w + 2
            ax_end = x0 + box_w + gap - 2
            ay = y_box + box_h / 2.0
            d.add(Line(ax_start, ay, ax_end - 4, ay, strokeColor=TEAL, strokeWidth=1.4))
            d.add(
                Polygon(
                    [ax_end - 5, ay + 3.2, ax_end, ay, ax_end - 5, ay - 3.2],
                    fillColor=TEAL,
                    strokeColor=TEAL,
                )
            )
            d.add(
                String(
                    (ax_start + ax_end) / 2.0,
                    ay + 6.5,
                    arrow_labels[idx],
                    fontName="Courier",
                    fontSize=5.8,
                    fillColor=TEAL,
                    textAnchor="middle",
                )
            )

    # Bottom operational band linking CLI / Cron / Model Loader
    d.add(Rect(8, 8, usable_w - 16, 18, fillColor=TEAL_LIGHT, strokeColor=TEAL, strokeWidth=0.5, rx=3, ry=3))
    d.add(
        String(
            usable_w / 2.0,
            14.2,
            "Startup Warm-up: InsightFace buffalo_l cached in RAM (~514-724 MB RSS)  |  Cron & CLI: mark-absent, daily-summary, security-check, calibration-report",
            fontName="PresenceInter",
            fontSize=6.6,
            fillColor=SLATE,
            textAnchor="middle",
        )
    )
    return d


def _build_visual_walkthrough(usable_w: float, styles: dict[str, ParagraphStyle]) -> list:
    """Embed curated Kiosk camera and Admin UI screenshots in bordered 2-up cards."""
    cards_spec = [
        (
            ROOT / "Programs" / "kiosk-camera-challenge.png",
            "<b>1. Live Camera Kiosk — Liveness Challenge:</b> Real-time face bounding box and randomized turn-left prompt with countdown timer.",
        ),
        (
            ROOT / "Programs" / "kiosk-camera-verified.png",
            "<b>2. Live Camera Kiosk — Verified Check-In:</b> Emerald confirmation card updating live daily metrics; zero camera frames saved.",
        ),
        (
            ROOT / "Programs" / "registration-step-3-1440x900.png",
            "<b>3. 5-Pose Guided Enrollment Wizard:</b> Interactive front/left/right/up/down pose capture with server-side same-person checks.",
        ),
        (
            ROOT / "Programs" / "today-1440x900.png",
            "<b>4. Admin Today Overview:</b> Present, Late, Absent, Not-yet-in metrics, arrival timeline, and anomaly attention feed.",
        ),
        (
            ROOT / "Programs" / "presence-monthly-1440x900.png",
            "<b>5. Monthly Attendance Reports &amp; Exports:</b> Daily attendance sparklines with formula-safe CSV, XLSX, and PDF exports.",
        ),
        (
            ROOT / "Programs" / "kiosks-1440x900.png",
            "<b>6. Kiosk Provisioning &amp; Tokens:</b> Hashed kiosk terminal provisioning, Online/Offline heartbeats, and instant revocation.",
        ),
    ]

    available = [(path, caption) for path, caption in cards_spec if path.exists()]
    if not available:
        return []

    flow: list = [
        Paragraph("Visual Walkthrough: Live Camera Kiosk & Admin Interface", styles["h2"]),
        Paragraph(
            _inline_markup(
                "Representative **mock-stream camera terminal** and **admin interface captures** "
                "demonstrating liveness verification, 5-pose enrollment guidance, live attendance monitoring, "
                "and exports. No real user face photos or `.env` secrets are captured."
            ),
            styles["body"],
        ),
        Spacer(1, 3),
    ]

    col_w = usable_w / 2.0
    img_w = col_w - 10
    pair_rows: list[Table] = []

    for idx in range(0, len(available), 2):
        row_cards = []
        for offset in (0, 1):
            if idx + offset >= len(available):
                row_cards.append(Spacer(1, 1))
                continue
            img_path, caption = available[idx + offset]
            reader = ImageReader(str(img_path))
            px_w, px_h = reader.getSize()
            img_h = img_w * (px_h / float(px_w))
            img_flow = Image(str(img_path), width=img_w, height=img_h)
            card = Table(
                [[img_flow], [Paragraph(caption, styles["caption"])]],
                colWidths=[col_w - 4],
            )
            card.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.white),
                        ("BACKGROUND", (0, 1), (-1, 1), STONE),
                        ("BOX", (0, 0), (-1, -1), 0.6, BORDER),
                        ("LINEBELOW", (0, 0), (-1, 0), 0.4, BORDER),
                        ("TOPPADDING", (0, 0), (-1, 0), 3),
                        ("BOTTOMPADDING", (0, 0), (-1, 0), 3),
                        ("LEFTPADDING", (0, 0), (-1, 0), 3),
                        ("RIGHTPADDING", (0, 0), (-1, 0), 3),
                        ("TOPPADDING", (0, 1), (-1, 1), 4),
                        ("BOTTOMPADDING", (0, 1), (-1, 1), 5),
                        ("LEFTPADDING", (0, 1), (-1, 1), 5),
                        ("RIGHTPADDING", (0, 1), (-1, 1), 5),
                    ]
                )
            )
            row_cards.append(card)

        pair_tbl = Table([row_cards], colWidths=[col_w, col_w])
        pair_tbl.setStyle(
            TableStyle(
                [
                    ("LEFTPADDING", (0, 0), (-1, -1), 2),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                    ("TOPPADDING", (0, 0), (-1, -1), 2),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        pair_rows.append(pair_tbl)

    flow.extend(pair_rows)
    flow.append(Spacer(1, 4))
    return flow


def _table_col_widths(col_count: int, usable_w: float) -> list[float]:
    """Choose readable proportional column widths for 2..5 column tables."""
    if col_count == 5:
        ratios = (0.06, 0.17, 0.30, 0.23, 0.24)
    elif col_count == 4:
        ratios = (0.28, 0.24, 0.24, 0.24)
    elif col_count == 3:
        ratios = (0.26, 0.27, 0.47)
    elif col_count == 2:
        ratios = (0.34, 0.66)
    else:
        ratios = tuple([1.0 / col_count] * col_count)
    return [usable_w * r for r in ratios]


def _render_markdown_pdf(
    source_md: Path,
    output_pdf: Path,
    *,
    cover_title: str,
    cover_subtitle: str,
    badge_right: str,
    header_title: str,
    doc_kind: str,
    is_final_report: bool = False,
) -> Path:
    """Parse Markdown cleanly and generate an editorial styled ReportLab PDF."""
    _register_fonts()
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(output_pdf),
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=17 * mm,
        bottomMargin=16 * mm,
        title=cover_title,
        author="Presence Engineering Team",
    )
    usable_w = A4[0] - 30 * mm
    styles = _build_styles()
    lines = source_md.read_text(encoding="utf-8").splitlines()

    story: list = [
        _build_cover_banner(usable_w, cover_title, cover_subtitle, badge_right),
        Spacer(1, 7),
    ]

    if is_final_report:
        story.append(_build_kpi_row(usable_w))
        story.append(Spacer(1, 7))
        story.append(
            _build_callout(
                usable_w,
                "Privacy-First Design & Localhost Delivery Note",
                "Presence stores **zero raw camera images**—only Fernet-encrypted 512-d ArcFace embeddings and audit events. "
                "Evaluators run locally (`python run.py` or `waitress-serve`) because `buffalo_l` uses **513–724 MB RSS** "
                "(above 512 MB free cloud tiers), free tiers reset ephemeral SQLite storage, and `localhost` natively permits browser webcams.",
                styles,
            )
        )
        story.append(Spacer(1, 6))

    skipped_top_h1 = False
    walkthrough_inserted = False
    i = 0

    while i < len(lines):
        stripped = lines[i].strip()

        if not stripped:
            i += 1
            continue

        # Skip redundant single top-level H1 (already shown in the Cover Banner)
        if stripped.startswith("# ") and not skipped_top_h1:
            skipped_top_h1 = True
            i += 1
            continue

        if stripped == "---":
            story.append(Spacer(1, 3))
            story.append(HRFlowable(width="100%", thickness=0.55, color=BORDER))
            story.append(Spacer(1, 4))
            i += 1
            continue

        # Code block or Mermaid diagram
        if stripped.startswith("```"):
            lang = stripped[3:].strip().lower()
            block_lines: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block_lines.append(lines[i])
                i += 1
            i += 1
            if lang == "mermaid":
                story.append(_build_architecture_diagram(usable_w))
                story.append(Spacer(1, 6))
                if is_final_report and not walkthrough_inserted:
                    story.extend(_build_visual_walkthrough(usable_w, styles))
                    walkthrough_inserted = True
            else:
                story.append(_build_code_card(usable_w, block_lines, styles))
                story.append(Spacer(1, 5))
            continue

        # Section headings
        if stripped.startswith("# "):
            story.append(Paragraph(_inline_markup(stripped[2:]), styles["h2"]))
            i += 1
            continue
        if stripped.startswith("## "):
            heading_raw = stripped[3:].strip()
            story.append(Paragraph(_inline_markup(heading_raw), styles["h2"]))
            i += 1
            if is_final_report and heading_raw.startswith("14. Deployment"):
                story.append(
                    _build_callout(
                        usable_w,
                        "Why Localhost Mode Instead of Free-Tier Cloud Hosting",
                        "Measured Waitress RSS with loaded `buffalo_l` is **513–724 MB** (above **512 MB** free cloud tiers). "
                        "Free plans wipe ephemeral SQLite disks and sleep after ~15 minutes, forcing cold reloads. "
                        "Run locally via `python run.py` or `waitress-serve` on Windows, or deploy remotely only on a paid **>= 2 GB RAM HTTPS host** with persistent disk.",
                        styles,
                        warn=True,
                    )
                )
                story.append(Spacer(1, 5))
            continue
        if stripped.startswith("### ") or stripped.startswith("#### "):
            heading_txt = stripped.lstrip("#").strip()
            story.append(Paragraph(_inline_markup(heading_txt), styles["h3"]))
            i += 1
            continue

        # Markdown table
        if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\|\s*:?-{2,}", lines[i + 1].strip()):
            table_lines = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            headers = [c.strip() for c in table_lines[0].strip("|").split("|")]
            data_rows = [[c.strip() for c in row.strip("|").split("|")] for row in table_lines[2:]]
            col_count = max(1, len(headers))
            col_widths = _table_col_widths(col_count, usable_w)
            rendered = [[Paragraph(f"<b>{_inline_markup(h)}</b>", styles["tbl_head"]) for h in headers]]
            for row in data_rows:
                padded = (row + [""] * col_count)[:col_count]
                rendered.append([Paragraph(_inline_markup(cell), styles["tbl_cell"]) for cell in padded])
            tbl = LongTable(rendered, colWidths=col_widths, repeatRows=1)
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), TEAL),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, STONE]),
                        ("GRID", (0, 0), (-1, -1), 0.35, BORDER),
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

        # Blockquote rendered as a clean shaded callout
        if stripped.startswith("> "):
            quote_lines = [stripped[2:]]
            i += 1
            while i < len(lines) and lines[i].strip().startswith("> "):
                quote_lines.append(lines[i].strip()[2:])
                i += 1
            story.append(
                _build_callout(
                    usable_w,
                    "Important Note",
                    " ".join(quote_lines),
                    styles,
                )
            )
            story.append(Spacer(1, 4))
            continue

        # Bulleted or numbered list item
        m_num = re.match(r"^(\d+\.)\s+(.*)$", stripped)
        if stripped.startswith("- ") or m_num:
            prefix = f"<b>{escape(m_num.group(1))}</b> " if m_num else "• "
            text_body = m_num.group(2) if m_num else stripped[2:]
            story.append(Paragraph(prefix + _inline_markup(text_body), styles["bullet"]))
            i += 1
            continue

        # Regular paragraph (merge consecutive prose lines)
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
        story.append(Paragraph(_inline_markup(" ".join(para_lines)), styles["body"]))

    if is_final_report and not walkthrough_inserted:
        story.extend(_build_visual_walkthrough(usable_w, styles))

    chrome = _make_chrome(header_title, doc_kind)
    doc.build(story, onFirstPage=chrome, onLaterPages=chrome)
    return output_pdf


def build_final_report_pdf(
    source_md: Path = SOURCE_FINAL_MD,
    output_pdf: Path = ROOT_FINAL_PDF,
    mirror_pdf: Path | None = PROGRAMS_FINAL_PDF,
) -> Path:
    """Build Presence_Final_Report.pdf (and mirror into Programs/Presence_Final_Report.pdf)."""
    built = _render_markdown_pdf(
        source_md,
        output_pdf,
        cover_title="Presence — AI Face-Recognition Attendance System",
        cover_subtitle="Final Engineering Report, Benchmarks, Calibration, Visual Walkthrough & Security Handover",
        badge_right="FINAL REPORT v1.0",
        header_title="Presence Final Technical Report",
        doc_kind="Final Project Report",
        is_final_report=True,
    )
    if mirror_pdf is not None and mirror_pdf.resolve() != built.resolve():
        mirror_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(built, mirror_pdf)
    return built


def build_supervisor_pdf(
    source_md: Path = SOURCE_SUPERVISOR_MD,
    output_pdf: Path = SUPERVISOR_PDF,
) -> Path:
    """Build 00_IMPORTANT_FOR_SUPERVISOR/MUST_READ_SUPERVISOR.pdf."""
    return _render_markdown_pdf(
        source_md,
        output_pdf,
        cover_title="MUST READ — Supervisor Quick-Start & Setup Guide",
        cover_subtitle="Localhost Evaluation Guide, Fresh Windows Setup, Verification Checklist & Troubleshooting",
        badge_right="START HERE FIRST",
        header_title="Supervisor Setup & Verification Guide",
        doc_kind="Supervisor Quick-Start",
        is_final_report=False,
    )


if __name__ == "__main__":
    final_path = build_final_report_pdf()
    sup_path = build_supervisor_pdf()
    print(f"Generated Final Report: {final_path} ({final_path.stat().st_size} bytes)")
    print(f"Mirrored Final Report: {PROGRAMS_FINAL_PDF} ({PROGRAMS_FINAL_PDF.stat().st_size} bytes)")
    print(f"Generated Supervisor PDF: {sup_path} ({sup_path.stat().st_size} bytes)")
