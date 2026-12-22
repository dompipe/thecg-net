"""A small pure-Python PDF writer and the PSA/BGS submission worksheet.

No extra package is needed. The PDF is a prepared worksheet from thecg.net,
not an official PSA or BGS form. BGS accepts only its official form and PSA
card submissions are made online.
"""

from __future__ import annotations

from . import forms as grading_forms

PAGE_W = 612.0
PAGE_H = 792.0
MARGIN = 36.0
CONTENT_W = PAGE_W - 2 * MARGIN

INK = (0.09, 0.11, 0.16)
MUTED = (0.38, 0.42, 0.48)
LIGHT = (0.78, 0.81, 0.85)
RULE = (0.86, 0.88, 0.91)
AMBER = (0.96, 0.62, 0.04)
AMBER_BG = (1.0, 0.965, 0.89)
AMBER_LINE = (0.93, 0.78, 0.45)
HEAD_BG = (0.93, 0.945, 0.965)
GREEN = (0.05, 0.45, 0.28)
RED = (0.72, 0.12, 0.12)
WHITE = (1.0, 1.0, 1.0)

FONT_REG = "F1"
FONT_BOLD = "F2"
CHAR_FACTOR_REG = 0.55
CHAR_FACTOR_BOLD = 0.585

# Column widths on the card table (each set sums to CONTENT_W).
COLUMNS_PSA = (("#", 18), ("Year", 32), ("Set / brand", 140), ("Card #", 52),
               ("Player / character", 210), ("Qty", 24), ("Declared value", 64))
COLUMNS_BGS = (("#", 18), ("Year", 32), ("Set / brand", 134), ("Card #", 50),
               ("Player / character", 140), ("Qty", 24), ("Min grade", 78),
               ("Declared value", 64))

DISCLAIMER_LINE_1 = "Prepared worksheet from thecg.net ($2). This is not an official PSA or BGS form."
DISCLAIMER_LINE_2 = "BGS accepts only its official form. PSA card submissions are made online. Check the grader's current rules first."
SAMPLE_LINE_1 = "SAMPLE worksheet with example data. This is not an official PSA or BGS form."
FOOTER_NOTE = "Prepared by thecg.net - worksheet, not an official PSA or BGS form."
SAMPLE_FOOTER_NOTE = "SAMPLE - example data - prepared by thecg.net - not an official PSA or BGS form."


def _latin(text) -> str:
    value = str(text if text is not None else "")
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        value = value.encode("latin-1", "replace").decode("latin-1")
    return value


def _pdf_string(text) -> str:
    value = _latin(text).replace("\r", " ").replace("\n", " ")
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _text_width(text, size: float, bold: bool = False) -> float:
    return len(str(text or "")) * size * (CHAR_FACTOR_BOLD if bold else CHAR_FACTOR_REG)


def _clip(text, size: float, max_width: float, bold: bool = False) -> str:
    """Cut text with three dots when it is wider than the space."""
    value = str(text if text is not None else "")
    if max_width <= 0:
        return ""
    if _text_width(value, size, bold) <= max_width:
        return value
    dots = "..."
    room = max_width - _text_width(dots, size, bold)
    while value and _text_width(value, size, bold) > room:
        value = value[:-1]
    return value.rstrip() + dots


def _wrap(text, size: float, max_width: float, bold: bool = False) -> list[str]:
    words = str(text or "").split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = (current + " " + word).strip()
        if not current or _text_width(trial, size, bold) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


class PdfBuilder:
    """Tiny PDF canvas with top-left coordinates (points)."""

    def __init__(self):
        self.pages: list[list[str]] = []
        self.current: list[str] = []

    def new_page(self):
        self.current = []
        self.pages.append(self.current)
        return self

    def text(self, x, top, value, size=9.0, bold=False, color=INK,
             align="left", max_width=None):
        text = str(value if value is not None else "")
        if max_width is not None:
            text = _clip(text, size, max_width, bold)
        font = FONT_BOLD if bold else FONT_REG
        width = _text_width(text, size, bold)
        if align == "right":
            x = x - width
        elif align == "center":
            x = x - width / 2.0
        y = PAGE_H - float(top)
        rgb = "%.3f %.3f %.3f" % tuple(color)
        self.current.append(
            "%s rg BT /%s %.1f Tf 1 0 0 1 %.2f %.2f Tm (%s) Tj ET"
            % (rgb, font, size, x, y, _pdf_string(text))
        )
        return self

    def rect(self, x, top, width, height, fill=None, stroke=None, line_width=0.6):
        y = PAGE_H - float(top) - float(height)
        ops = []
        if fill is not None:
            ops.append("%.3f %.3f %.3f rg" % tuple(fill))
        if stroke is not None:
            ops.append("%.3f %.3f %.3f RG %.2f w" % (stroke[0], stroke[1], stroke[2], line_width))
        if fill is not None and stroke is not None:
            paint = "B"
        elif fill is not None:
            paint = "f"
        else:
            paint = "S"
        self.current.append("%s %.2f %.2f %.2f %.2f re %s"
                            % (" ".join(ops), x, y, width, height, paint))
        return self

    def line(self, x1, top1, x2, top2, width=0.6, color=RULE):
        y1 = PAGE_H - float(top1)
        y2 = PAGE_H - float(top2)
        self.current.append(
            "%.3f %.3f %.3f RG %.2f w %.2f %.2f m %.2f %.2f l S"
            % (color[0], color[1], color[2], width, x1, y1, x2, y2)
        )
        return self

    def output(self) -> bytes:
        page_count = len(self.pages)
        contents = ["\n".join(page).encode("latin-1", "replace") for page in self.pages]
        objects: list[bytes] = []
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join("%d 0 R" % (5 + 2 * i) for i in range(page_count))
        objects.append(("<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, page_count)).encode("ascii"))
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        for index, data in enumerate(contents):
            page_id = 5 + 2 * index
            content_id = page_id + 1
            page_obj = (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.0f %.0f] "
                "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents %d 0 R >>"
                % (PAGE_W, PAGE_H, content_id)
            ).encode("ascii")
            stream = (b"<< /Length %d >>\nstream\n" % len(data)) + data + b"\nendstream"
            objects.append(page_obj)
            objects.append(stream)
        parts = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
        offsets = [0] * (len(objects) + 1)
        for number, body in enumerate(objects, start=1):
            offsets[number] = sum(len(part) for part in parts)
            parts.append(("%d 0 obj\n" % number).encode("ascii"))
            parts.append(body)
            parts.append(b"\nendobj\n")
        xref_offset = sum(len(part) for part in parts)
        parts.append(("xref\n0 %d\n" % (len(objects) + 1)).encode("ascii"))
        parts.append(b"0000000000 65535 f \n")
        for number in range(1, len(objects) + 1):
            parts.append(("%010d 00000 n \n" % offsets[number]).encode("ascii"))
        parts.append(("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                      % (len(objects) + 1, xref_offset)).encode("ascii"))
        return b"".join(parts)


def _field(pdf: PdfBuilder, x: float, top: float, width: float, label: str,
           value: str, limit: int = 60):
    pdf.text(x, top + 7.0, label.upper(), size=6.6, bold=True, color=MUTED, max_width=width)
    pdf.text(x, top + 21.0, value or "-", size=9.5, color=INK, max_width=width)
    pdf.line(x, top + 26.0, x + width, top + 26.0, width=0.55, color=LIGHT)


def _section(pdf: PdfBuilder, top: float, title: str):
    pdf.text(MARGIN, top, title, size=8.6, bold=True, color=INK)
    pdf.line(MARGIN, top + 5.0, PAGE_W - MARGIN, top + 5.0, width=0.7, color=LIGHT)


def _columns(grader: str) -> tuple:
    return COLUMNS_BGS if grader == "BGS" else COLUMNS_PSA


def _table_header(pdf: PdfBuilder, top: float, columns: tuple):
    pdf.rect(MARGIN, top, CONTENT_W, 20.0, fill=HEAD_BG, stroke=LIGHT, line_width=0.6)
    x = MARGIN
    for title, width in columns:
        if title in ("Qty", "Min grade", "#"):
            pdf.text(x + width / 2.0, top + 13.4, title, size=7.2, bold=True,
                     color=INK, align="center", max_width=width - 4)
        elif title == "Declared value":
            pdf.text(x + width - 3.0, top + 13.4, title, size=7.2, bold=True,
                     color=INK, align="right", max_width=width - 3)
        else:
            pdf.text(x + 4.0, top + 13.4, title, size=7.2, bold=True,
                     color=INK, max_width=width - 7)
        x += width


def _table_row(pdf: PdfBuilder, top: float, columns: tuple, number: int, card: dict):
    height = 19.0
    pdf.line(MARGIN, top + height, PAGE_W - MARGIN, top + height, width=0.5, color=RULE)
    cells = ["%d" % number, card.get("year", ""), card.get("set", ""), card.get("number", ""),
             card.get("player", ""), "%d" % int(card.get("qty") or 1)]
    if len(columns) == 8:
        cells.append(card.get("min_grade", "") or "-")
    cells.append(card.get("value_text", ""))
    x = MARGIN
    for (title, width), value in zip(columns, cells):
        baseline = top + 13.0
        if title in ("Qty", "Min grade", "#"):
            pdf.text(x + width / 2.0, baseline, value, size=8.3, color=INK,
                     align="center", max_width=width - 4)
        elif title == "Declared value":
            pdf.text(x + width - 4.0, baseline, value, size=8.3, color=INK,
                     align="right", max_width=width - 6)
        else:
            pdf.text(x + 4.0, baseline, value, size=8.3, color=INK, max_width=width - 7)
        x += width


def _table_outline(pdf: PdfBuilder, top: float, bottom: float):
    pdf.rect(MARGIN, top, CONTENT_W, max(0.0, bottom - top), fill=None,
             stroke=LIGHT, line_width=0.7)


def build(record: dict, sample: bool = False) -> bytes:
    """Bytes of the filled PSA or BGS submission worksheet PDF."""
    data = grading_forms.view(record)
    grader = data["grader"]
    contact = data["contact"]
    cards = data["cards"]
    columns = _columns(grader)
    pdf = PdfBuilder()
    pdf.new_page()

    # ---- header ----
    eyebrow = ("SAMPLE - EXAMPLE DATA ONLY" if sample else
               "TCG CARD GRADER  /  SUBMISSION WORKSHEET")
    pdf.text(MARGIN, 36.0, eyebrow, size=7.4, bold=True,
             color=RED if sample else MUTED)
    title = "%s SUBMISSION WORKSHEET" % grader
    pdf.text(MARGIN, 58.0, title, size=18.0, bold=True, color=INK)
    pdf.text(MARGIN, 72.0, "Prepared for %s on %s" % (contact.get("name") or "-", data["created_text"]),
             size=8.2, color=MUTED, max_width=300)
    right_text = "Not for submission" if sample else ("Paid $2.00  |  Ref %s" % data["reference"])
    pdf.text(PAGE_W - MARGIN, 72.0, right_text, size=8.2, bold=True,
             color=RED if sample else GREEN, align="right")
    pdf.line(MARGIN, 80.0, PAGE_W - MARGIN, 80.0, width=1.4, color=AMBER)

    # ---- disclaimer box ----
    first_line = SAMPLE_LINE_1 if sample else DISCLAIMER_LINE_1
    pdf.rect(MARGIN, 88.0, CONTENT_W, 36.0, fill=AMBER_BG, stroke=AMBER_LINE, line_width=0.7)
    pdf.text(MARGIN + 8.0, 102.0, first_line, size=7.8, bold=True, color=INK, max_width=CONTENT_W - 16.0)
    pdf.text(MARGIN + 8.0, 114.5, DISCLAIMER_LINE_2, size=7.6, color=MUTED, max_width=CONTENT_W - 16.0)

    # ---- submitter ----
    _section(pdf, 146.0, "SUBMITTER")
    left_x, left_w = MARGIN, 262.0
    right_x, right_w = MARGIN + 278.0, CONTENT_W - 278.0
    top = 158.0
    _field(pdf, left_x, top, left_w, "Your name", contact.get("name", ""))
    _field(pdf, right_x, top, right_w, "Email", contact.get("email", ""))
    top += 31.0
    _field(pdf, left_x, top, left_w, "Phone", contact.get("phone", ""))
    _field(pdf, right_x, top, right_w, "Account #", contact.get("account", "") or "New account")
    top += 31.0
    _field(pdf, MARGIN, top, CONTENT_W, "Street address", contact.get("address", ""))
    top += 31.0
    _field(pdf, left_x, top, left_w, "City", contact.get("city", ""))
    _field(pdf, right_x, top, right_w, "State / province", contact.get("state", ""))
    top += 31.0
    _field(pdf, left_x, top, left_w, "ZIP / postal code", contact.get("zip", ""))
    _field(pdf, right_x, top, right_w, "Country", contact.get("country", ""))

    # ---- submission details ----
    _section(pdf, 330.0, "SUBMISSION DETAILS")
    top = 342.0
    _field(pdf, left_x, top, left_w, "Grader", data["grader_label"])
    _field(pdf, right_x, top, right_w, "Service level", data["service"])
    top += 31.0
    _field(pdf, left_x, top, left_w, "Submission type", data["grading_type"])
    _field(pdf, right_x, top, right_w, "Return shipping", data["return_shipping"] or "-")

    # ---- cards table ----
    _section(pdf, 422.0, "CARDS TO GRADE")
    table_top = 432.0
    header_top = table_top
    _table_header(pdf, header_top, columns)
    rows_top = header_top + 20.0
    bottom_limit = 675.0
    row_height = 19.0
    capacity = int((bottom_limit - rows_top) // row_height)
    rows_end = rows_top
    placed = 0
    total_cards = len(cards)
    while placed < total_cards:
        page_cards = cards[placed:placed + capacity]
        start_top = rows_top
        for offset, card in enumerate(page_cards):
            _table_row(pdf, start_top + offset * row_height, columns, placed + offset + 1, card)
        end_top = start_top + len(page_cards) * row_height
        rows_end = end_top
        _table_outline(pdf, header_top, end_top)
        placed += len(page_cards)
        if placed < total_cards:
            # Next page: short header, table headings again.
            pdf.new_page()
            pdf.text(MARGIN, 34.0, "%s (continued)" % title, size=10.0, bold=True, color=INK)
            pdf.text(PAGE_W - MARGIN, 34.0, "%s  |  Ref %s" % (contact.get("name") or "-", data["reference"]),
                     size=8.0, color=MUTED, align="right", max_width=300)
            pdf.line(MARGIN, 42.0, PAGE_W - MARGIN, 42.0, width=1.0, color=AMBER)
            header_top = 50.0
            _table_header(pdf, header_top, columns)
            rows_top = header_top + 20.0
            capacity = int((bottom_limit - rows_top) // row_height)

    # ---- totals and signature ----
    total_top = rows_end + 17.0
    totals = data["totals"]
    pdf.text(MARGIN, total_top, "Declared values are the submitter's estimate.", size=7.2, color=MUTED)
    pdf.text(PAGE_W - MARGIN, total_top,
             "Cards: %d   |   Total declared value: %s" % (totals["quantity"], totals["declared_text"]),
             size=9.4, bold=True, color=INK, align="right")
    pdf.line(MARGIN, total_top + 6.0, PAGE_W - MARGIN, total_top + 6.0, width=0.6, color=LIGHT)

    sig_top = total_top + 30.0
    pdf.text(MARGIN, sig_top, "Signature:", size=7.6, bold=True, color=INK)
    pdf.line(MARGIN + 56.0, sig_top + 2.0, MARGIN + 250.0, sig_top + 2.0, width=0.7, color=INK)
    pdf.text(MARGIN + 278.0, sig_top, "Date:", size=7.6, bold=True, color=INK)
    pdf.line(MARGIN + 314.0, sig_top + 2.0, PAGE_W - MARGIN, sig_top + 2.0, width=0.7, color=INK)
    pdf.text(MARGIN, sig_top + 14.0,
             "Keep a copy for your records. Do not mail this worksheet in place of the official form.",
             size=7.2, color=MUTED)

    # ---- page footers ----
    total_pages = len(pdf.pages)
    footer_note = SAMPLE_FOOTER_NOTE if sample else FOOTER_NOTE
    for number, page in enumerate(pdf.pages, start=1):
        page.append("%.3f %.3f %.3f rg BT /F1 7.0 Tf 1 0 0 1 %.2f %.2f Tm (%s) Tj ET"
                    % (MUTED[0], MUTED[1], MUTED[2], MARGIN, PAGE_H - 768.0, _pdf_string(footer_note)))
        right = "Page %d of %d" % (number, total_pages)
        right_x = PAGE_W - MARGIN - _text_width(right, 7.0)
        page.append("%.3f %.3f %.3f rg BT /F1 7.0 Tf 1 0 0 1 %.2f %.2f Tm (%s) Tj ET"
                    % (MUTED[0], MUTED[1], MUTED[2], right_x, PAGE_H - 768.0, _pdf_string(right)))
    return pdf.output()
