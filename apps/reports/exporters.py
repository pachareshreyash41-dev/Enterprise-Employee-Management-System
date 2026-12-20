"""
Turns a ReportTable into a CSV, Excel or PDF download.
This module knows nothing about employees or payroll, only rows and columns.

The PDF uses the built-in fonts, so keep tables to about 12 columns.
"""
import csv
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.employees.services import _csv_safe

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PAGE_SIZE = landscape(A4)
MARGIN = 10 * mm


@dataclass
class ReportTable:
    title: str
    columns: list
    rows: list
    subtitle: str = ""
    totals: list | None = None   # same length as columns; "" where nothing is summed
    filename: str = "report"        # no extension and no date, both are added


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _is_number(value):
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _text(value):
    """How a value reads in the PDF and in column-width estimates."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (Decimal, float)):
        return f"{value:,.2f}"
    if isinstance(value, date):
        return f"{value:%d %b %Y}"
    return str(value)


def _response(content, content_type, table, extension):
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = (
        f'attachment; filename="{table.filename}_{timezone.localdate():%Y%m%d}.{extension}"'
    )
    return response


# ---------------------------------------------------------------------------
# CSV (header, rows and totals only, so it opens cleanly in any tool)
# ---------------------------------------------------------------------------
def export_csv(table):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="{table.filename}_{timezone.localdate():%Y%m%d}.csv"'
    )
    response.write("\ufeff")  # BOM so Excel opens it as UTF-8

    writer = csv.writer(response)
    writer.writerow([_csv_safe(name) for name in table.columns])
    for row in table.rows:
        writer.writerow([_csv_safe(value) for value in row])
    if table.totals:
        writer.writerow([_csv_safe(value) for value in table.totals])
    return response


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------
def _sheet_title(title):
    return re.sub(r"[\[\]:*?/\\]", "", title)[:31] or "Report"


def _put(sheet, row, column, value, bold=False):
    """Write one cell. Text that starts with '=' stays text and never becomes a formula."""
    if value is not None and not isinstance(value, (bool, int, float, Decimal, date)):
        value = str(value)
    cell = sheet.cell(row=row, column=column, value=value)
    if isinstance(value, str) and value.startswith("="):
        cell.data_type = "s"
    if isinstance(value, (Decimal, float)):
        cell.number_format = "#,##0.00"
    elif isinstance(value, date):
        cell.number_format = "DD-MMM-YYYY"
    if bold:
        cell.font = Font(bold=True)
    return cell


def export_xlsx(table):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = _sheet_title(table.title)

    _put(sheet, 1, 1, table.title).font = Font(bold=True, size=14)
    if table.subtitle:
        _put(sheet, 2, 1, table.subtitle).font = Font(italic=True, color="555555")

    header_row = 4
    fill = PatternFill("solid", fgColor="E9ECEF")
    for column, name in enumerate(table.columns, start=1):
        cell = _put(sheet, header_row, column, name, bold=True)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    row_number = header_row
    for row in table.rows:
        row_number += 1
        for column, value in enumerate(row, start=1):
            _put(sheet, row_number, column, value)
    if table.totals:
        row_number += 1
        for column, value in enumerate(table.totals, start=1):
            cell = _put(sheet, row_number, column, value, bold=True)
            cell.fill = fill

    for index, name in enumerate(table.columns):
        cells = [name] + [row[index] for row in table.rows]
        if table.totals:
            cells.append(table.totals[index])
        longest = max(len(_text(value)) for value in cells)
        sheet.column_dimensions[get_column_letter(index + 1)].width = min(max(longest + 2, 10), 45)

    sheet.freeze_panes = f"A{header_row + 1}"

    buffer = BytesIO()
    workbook.save(buffer)
    return _response(buffer.getvalue(), XLSX_TYPE, table, "xlsx")


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
GREY = colors.HexColor("#e9ecef")
LIGHT = colors.HexColor("#f8f9fa")
BORDER = colors.HexColor("#adb5bd")

_CELL = ParagraphStyle("cell", fontName="Helvetica", fontSize=7.5, leading=9.5)
_CELL_BOLD = ParagraphStyle("cell_bold", parent=_CELL, fontName="Helvetica-Bold")
_CELL_NUM = ParagraphStyle("cell_num", parent=_CELL, alignment=TA_RIGHT)
_CELL_NUM_BOLD = ParagraphStyle("cell_num_bold", parent=_CELL_BOLD, alignment=TA_RIGHT)
_HEAD = ParagraphStyle("head", parent=_CELL_BOLD, alignment=TA_CENTER)
_TITLE = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=14, leading=18)
_SUBTITLE = ParagraphStyle(
    "subtitle", fontName="Helvetica", fontSize=9, leading=12, textColor=colors.HexColor("#555555")
)


def _pdf_cell(value, bold=False):
    if _is_number(value):
        style = _CELL_NUM_BOLD if bold else _CELL_NUM
    else:
        style = _CELL_BOLD if bold else _CELL
    return Paragraph(escape(_text(value)), style)  # escape: Paragraph parses markup


def _column_widths(table, available):
    lengths = []
    for index, name in enumerate(table.columns):
        cells = [name] + [row[index] for row in table.rows]
        if table.totals:
            cells.append(table.totals[index])
        longest = max(len(_text(value)) for value in cells)
        lengths.append(min(max(longest, 5), 28))
    total = sum(lengths)
    return [available * length / total for length in lengths]


def _pdf_footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.HexColor("#666666"))
    canvas.drawString(MARGIN, 6 * mm, f"Generated {timezone.localtime():%d %b %Y %H:%M}")
    canvas.drawRightString(PAGE_SIZE[0] - MARGIN, 6 * mm, f"Page {canvas.getPageNumber()}")
    canvas.restoreState()


def export_pdf(table):
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=PAGE_SIZE,
        leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=14 * mm,
        title=table.title,
    )

    story = [Paragraph(escape(table.title), _TITLE)]
    if table.subtitle:
        story.append(Paragraph(escape(table.subtitle), _SUBTITLE))
    story.append(Spacer(1, 4 * mm))

    if table.rows:
        data = [[Paragraph(escape(str(name)), _HEAD) for name in table.columns]]
        data += [[_pdf_cell(value) for value in row] for row in table.rows]
        if table.totals:
            data.append([_pdf_cell(value, bold=True) for value in table.totals])

        style = [
            ("BACKGROUND", (0, 0), (-1, 0), GREY),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
            ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        if table.totals:
            style.append(("BACKGROUND", (0, -1), (-1, -1), GREY))

        pdf_table = Table(
            data, colWidths=_column_widths(table, PAGE_SIZE[0] - 2 * MARGIN), repeatRows=1
        )
        pdf_table.setStyle(TableStyle(style))
        story.append(pdf_table)
    else:
        story.append(Paragraph("No data for this selection.", _CELL))

    doc.build(story, onFirstPage=_pdf_footer, onLaterPages=_pdf_footer)
    return _response(buffer.getvalue(), "application/pdf", table, "pdf")


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
EXPORT_FORMATS = {
    "csv": ("CSV", export_csv),
    "xlsx": ("Excel", export_xlsx),
    "pdf": ("PDF", export_pdf),
}
FORMAT_CHOICES = [(key, label) for key, (label, _) in EXPORT_FORMATS.items()]


def export_response(table, fmt):
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"Unknown export format: {fmt}")
    return EXPORT_FORMATS[fmt][1](table)