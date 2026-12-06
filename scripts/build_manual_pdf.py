"""Build docs/manual_full.pdf from docs/manual_full.md.

Pure-Python build (reportlab) — no pandoc, no browser, no LaTeX. Works
on a fresh Windows checkout as long as ``arial.ttf`` and ``arialbd.ttf``
exist under ``C:\\Windows\\Fonts\\`` (they always do on Windows ≥ XP).

Why reportlab instead of the HTML-print pattern in
``build_product_pdf.py``? That script's output requires the operator
to open a browser and hit Ctrl+P — fine for one-off content, painful
when the manual is regenerated as the app evolves. This script produces
a deliverable file directly:

    python scripts/build_manual_pdf.py
    # -> docs/manual_full.pdf

Markdown coverage (the subset we actually use in manual_full.md):
  - # / ## / ### headings (levels 1-3)
  - paragraphs
  - bullet lists (``-`` or ``*``)
  - numbered lists (``1.`` etc)
  - tables (pipe-syntax with ``|---|---|`` separator row)
  - code blocks (``` fence)
  - inline ``code``, **bold**, *italic*
  - horizontal rules (``---``)
  - blank lines as paragraph breaks
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SRC = ROOT / "docs" / "manual_full.md"
DST = ROOT / "docs" / "manual_full.pdf"

# Windows-bundled fonts. Both exist on every Windows install since XP.
ARIAL = Path("C:/Windows/Fonts/arial.ttf")
ARIAL_BD = Path("C:/Windows/Fonts/arialbd.ttf")
ARIAL_IT = Path("C:/Windows/Fonts/ariali.ttf")
COURIER = Path("C:/Windows/Fonts/cour.ttf")


def _ensure_reportlab():
    try:
        import reportlab  # noqa: F401
    except ImportError:
        print("ERROR: reportlab not installed. Run: pip install reportlab")
        sys.exit(2)


def _register_fonts():
    """Register Cyrillic-capable fonts. Falls back to Helvetica (no
    Cyrillic) only if Arial isn't present — which on a real Windows
    box never happens."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    missing = [p for p in (ARIAL, ARIAL_BD) if not p.exists()]
    if missing:
        print(f"WARN: missing system fonts: {missing}")
        print("      output will use Helvetica (no Cyrillic support)")
        return False

    pdfmetrics.registerFont(TTFont("Body", str(ARIAL)))
    pdfmetrics.registerFont(TTFont("Body-Bold", str(ARIAL_BD)))
    if ARIAL_IT.exists():
        pdfmetrics.registerFont(TTFont("Body-Italic", str(ARIAL_IT)))
    if COURIER.exists():
        pdfmetrics.registerFont(TTFont("Mono", str(COURIER)))

    # Map italic+bold combos so reportlab's <b><i> rendering works.
    from reportlab.pdfbase.pdfmetrics import registerFontFamily
    registerFontFamily(
        "Body",
        normal="Body",
        bold="Body-Bold",
        italic="Body-Italic" if ARIAL_IT.exists() else "Body",
        boldItalic="Body-Bold",
    )
    return True


# ---------------------------------------------------------------------------
# Inline markdown -> reportlab miniHTML
# ---------------------------------------------------------------------------

def _escape_xml(text: str) -> str:
    """Escape XML special chars for reportlab Paragraph.

    Paragraph treats its input as a tiny XML/HTML, so unescaped ``&``,
    ``<`` and ``>`` will crash the build with mysterious ParseError
    messages. We escape BEFORE re-inserting our own tags.
    """
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline(text: str) -> str:
    """Apply inline markdown formatting + escape XML.

    Order matters: escape first, THEN insert reportlab's miniHTML tags,
    otherwise our own ``<font>`` etc. would get double-escaped.
    """
    text = _escape_xml(text)
    # Inline code → monospace, light background. Paragraph supports
    # <font face="..."> but not real CSS, so we just change the font.
    text = re.sub(
        r"`([^`]+)`",
        r'<font face="Mono" size="9" color="#444444">\1</font>',
        text,
    )
    # Bold
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    # Italic — single asterisk not part of a word boundary
    text = re.sub(r"(?<!\w)\*([^*\n]+)\*(?!\w)", r"<i>\1</i>", text)
    # Links — no clickable support without rl-platypus link flowables,
    # but at least render as underlined.
    text = re.sub(
        r"\[([^\]]+)\]\(([^)]+)\)",
        r'<u><font color="#0066cc">\1</font></u>',
        text,
    )
    return text


# ---------------------------------------------------------------------------
# Block parser: walks the markdown line by line and emits Platypus flowables.
# ---------------------------------------------------------------------------

def _build_flowables(md: str, styles):
    from reportlab.platypus import (
        Paragraph, Spacer, PageBreak, Preformatted, Table, TableStyle, HRFlowable, Image
    )
    from reportlab.lib import colors
    from reportlab.lib.units import mm

    flow = []
    lines = md.split("\n")
    i = 0

    def add(elt):
        flow.append(elt)

    def heading(level: int, text: str):
        style = {1: styles["H1"], 2: styles["H2"], 3: styles["H3"]}.get(
            level, styles["H3"])
        add(Spacer(1, 6 if level == 3 else 10))
        add(Paragraph(_inline(text), style))
        add(Spacer(1, 4))

    def paragraph(text: str):
        if not text.strip():
            return
        add(Paragraph(_inline(text), styles["Body"]))
        add(Spacer(1, 4))

    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()

        # --- blank line: just advance
        if stripped == "":
            i += 1
            continue

        # --- horizontal rule
        if stripped in ("---", "***", "___"):
            add(Spacer(1, 4))
            add(HRFlowable(width="100%", thickness=0.5, color=colors.grey))
            add(Spacer(1, 4))
            i += 1
            continue

        # --- fenced code block
        if stripped.startswith("```"):
            i += 1
            buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            if i < len(lines):
                i += 1  # consume closing fence
            code = "\n".join(buf)
            add(Spacer(1, 4))
            add(Preformatted(code, styles["Code"]))
            add(Spacer(1, 4))
            continue

        # --- image block: ![Alt](path)
        m_img = re.match(r"^!\[(.*?)\]\((.*?)\)$", stripped)
        if m_img:
            alt_text = m_img.group(1)
            img_path_str = m_img.group(2)
            img_path = Path(img_path_str)
            if not img_path.is_absolute():
                img_path = (SRC.parent / img_path_str).resolve()
            if not img_path.exists():
                img_path = (ROOT / img_path_str).resolve()
            if img_path.exists():
                from PIL import Image as PILImage
                with PILImage.open(img_path) as pimg:
                    w, h = pimg.size
                max_w = 170 * mm
                if w > max_w:
                    h = h * (max_w / w)
                    w = max_w
                add(Spacer(1, 4))
                add(Image(str(img_path), width=w, height=h))
                if alt_text:
                    add(Spacer(1, 2))
                    add(Paragraph(f"<i>{_inline(alt_text)}</i>", styles["Bullet"]))
                add(Spacer(1, 4))
            else:
                print(f"WARN: image not found: {img_path_str}")
            i += 1
            continue

        # --- heading
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            heading(min(3, len(m.group(1))), m.group(2))
            i += 1
            continue

        # --- table (pipe-syntax with header separator on the NEXT line)
        if stripped.startswith("|") and i + 1 < len(lines) and re.match(
                r"^\|[\s:|-]+\|\s*$", lines[i + 1].strip()):
            header = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append(cells)
                i += 1
            # Build table data: header + rows. Wrap each cell in a
            # Paragraph so long content wraps inside cells.
            data = [
                [Paragraph(_inline(c), styles["TableHeader"]) for c in header]
            ]
            for r in rows:
                # Pad ragged rows so the table is rectangular.
                while len(r) < len(header):
                    r.append("")
                data.append([
                    Paragraph(_inline(c), styles["TableCell"])
                    for c in r[:len(header)]
                ])
            t = Table(
                data,
                colWidths=[(165 - 4 * (len(header) - 1)) / len(header) * mm
                           for _ in header],
                repeatRows=1,
            )
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f0f0")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.black),
                ("FONTNAME", (0, 0), (-1, 0), "Body-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d0d0d0")),
            ]))
            add(Spacer(1, 4))
            add(t)
            add(Spacer(1, 6))
            continue

        # --- list (bullet or numbered) — consume a contiguous run
        if re.match(r"^\s*[-*]\s+", raw) or re.match(r"^\s*\d+\.\s+", raw):
            items = []
            while i < len(lines) and (
                re.match(r"^\s*[-*]\s+", lines[i]) or
                re.match(r"^\s*\d+\.\s+", lines[i])
            ):
                items.append(re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", lines[i]))
                i += 1
            for txt in items:
                # Use a leading bullet glyph + indent; reportlab's
                # native ListFlowable is overkill here and harder to
                # style consistently with our table cells.
                add(Paragraph("•&nbsp;&nbsp;" + _inline(txt), styles["Bullet"]))
            add(Spacer(1, 4))
            continue

        # --- paragraph: collect lines until blank / special line
        para_lines = [raw]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if (not nxt or nxt.startswith(("#", ">", "-", "*", "|", "```", "!["))
                    or re.match(r"^\d+\.\s+", nxt)
                    or nxt in ("---", "***", "___")):
                break
            para_lines.append(lines[i])
            i += 1
        paragraph(" ".join(para_lines))

    return flow


# ---------------------------------------------------------------------------
# Styles + build
# ---------------------------------------------------------------------------

def _make_styles(has_cyrillic_font: bool):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.enums import TA_LEFT

    base = getSampleStyleSheet()
    body_font = "Body" if has_cyrillic_font else "Helvetica"
    bold_font = "Body-Bold" if has_cyrillic_font else "Helvetica-Bold"
    mono_font = "Mono" if has_cyrillic_font and COURIER.exists() else "Courier"

    s = {}
    s["Body"] = ParagraphStyle(
        "Body", parent=base["BodyText"],
        fontName=body_font, fontSize=10.5, leading=14, alignment=TA_LEFT,
        spaceAfter=0, textColor=colors.HexColor("#1a1a1a"),
    )
    s["Bullet"] = ParagraphStyle(
        "Bullet", parent=s["Body"],
        leftIndent=12, firstLineIndent=0,
    )
    s["H1"] = ParagraphStyle(
        "H1", parent=s["Body"],
        fontName=bold_font, fontSize=22, leading=26, spaceBefore=16,
        spaceAfter=4, textColor=colors.HexColor("#0f0f0f"),
    )
    s["H2"] = ParagraphStyle(
        "H2", parent=s["Body"],
        fontName=bold_font, fontSize=15, leading=19, spaceBefore=14,
        spaceAfter=4, textColor=colors.HexColor("#1a1a1a"),
        borderPadding=(0, 0, 4, 0),
    )
    s["H3"] = ParagraphStyle(
        "H3", parent=s["Body"],
        fontName=bold_font, fontSize=12, leading=15, spaceBefore=8,
        spaceAfter=2, textColor=colors.HexColor("#2a2a2a"),
    )
    s["Code"] = ParagraphStyle(
        "Code", parent=s["Body"],
        fontName=mono_font, fontSize=8.5, leading=11,
        leftIndent=8, rightIndent=8, spaceBefore=2, spaceAfter=2,
        backColor=colors.HexColor("#f4f4f4"),
        textColor=colors.HexColor("#222222"),
        borderPadding=(4, 6, 4, 6),
    )
    s["TableHeader"] = ParagraphStyle(
        "TableHeader", parent=s["Body"],
        fontName=bold_font, fontSize=9, leading=11,
        textColor=colors.HexColor("#000000"),
    )
    s["TableCell"] = ParagraphStyle(
        "TableCell", parent=s["Body"],
        fontName=body_font, fontSize=9, leading=11,
    )
    return s


def _on_page(canvas, doc):
    """Footer: page number + product name. Drawn on every page."""
    canvas.saveState()
    canvas.setFont("Body" if "Body" in canvas.getAvailableFonts() else
                   "Helvetica", 8)
    canvas.setFillColorRGB(0.4, 0.4, 0.4)
    canvas.drawString(20 * 2.83465, 12 * 2.83465,
                      "AI Shorts Factory — Полное руководство")
    canvas.drawRightString(190 * 2.83465, 12 * 2.83465,
                           f"стр. {doc.page}")
    canvas.restoreState()


def main() -> int:
    _ensure_reportlab()

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, PageBreak, Paragraph, Spacer

    if not SRC.exists():
        print(f"ERROR: {SRC} not found")
        return 2

    has_cyr = _register_fonts()
    styles = _make_styles(has_cyr)

    md = SRC.read_text(encoding="utf-8")
    DST.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(DST),
        pagesize=A4,
        leftMargin=20 * mm, rightMargin=20 * mm,
        topMargin=18 * mm, bottomMargin=20 * mm,
        title="AI Shorts Factory — Полное руководство",
        author="AI Shorts Factory",
    )

    # Cover page.
    cover = [
        Spacer(1, 60 * mm),
        Paragraph("AI Shorts Factory", styles["H1"]),
        Spacer(1, 6 * mm),
        Paragraph("Полное руководство", styles["H2"]),
        Spacer(1, 4 * mm),
        Paragraph("YouTube Shorts · Автоматический pipeline · "
                  "Самообучение · Контроль качества", styles["Body"]),
        Spacer(1, 8 * mm),
        Paragraph("Версия документа: 2026-05-23", styles["Body"]),
        PageBreak(),
    ]

    body = _build_flowables(md, styles)

    doc.build(cover + body, onFirstPage=_on_page, onLaterPages=_on_page)

    size_kb = DST.stat().st_size // 1024
    print(f"OK: wrote {DST} ({size_kb} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
