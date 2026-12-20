"""
Payslip PDF built with ReportLab.

The standard PDF fonts have no rupee sign, so amounts print as "Rs. 12,34,567.00".
(To print the real symbol, register a TTF font such as DejaVu Sans with ReportLab.)
"""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.core.utils import format_inr

from .services import get_company_info, masked_bank_account

GREY = colors.HexColor("#e9ecef")
LIGHT_GREY = colors.HexColor("#f1f3f5")
BORDER = colors.HexColor("#adb5bd")

BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=9, leading=12)
LABEL = ParagraphStyle("label", parent=BODY, textColor=colors.HexColor("#555555"))
VALUE = ParagraphStyle("value", parent=BODY, fontName="Helvetica-Bold")
TITLE = ParagraphStyle("title", parent=BODY, fontName="Helvetica-Bold", fontSize=16,
                       leading=20, alignment=TA_CENTER)
SUBTITLE = ParagraphStyle("subtitle", parent=BODY, fontSize=10, leading=14, alignment=TA_CENTER)
NOTICE = ParagraphStyle("notice", parent=BODY, fontName="Helvetica-Bold", alignment=TA_CENTER,
                        textColor=colors.HexColor("#b02a37"))
FOOTER = ParagraphStyle("footer", parent=BODY, fontSize=8, alignment=TA_CENTER,
                        textColor=colors.HexColor("#666666"))


def _text(value, style):
    """Paragraph parses markup, so user-supplied text must be escaped."""
    return Paragraph(escape(str(value)), style)


def _inr(amount):
    return format_inr(amount).replace("₹", "Rs. ")


def _info_table(payroll):
    employee = payroll.employee
    pairs = [
        ("Employee name", employee.full_name, "Employee ID", employee.employee_id),
        ("Department", employee.department.name, "Designation", employee.designation),
        ("Date of joining", f"{employee.date_of_joining:%d %b %Y}", "PAN", employee.pan_number or "-"),
        ("Bank", employee.bank_name or "-", "Account no.", masked_bank_account(employee) or "-"),
        ("Payslip no.", payroll.payslip_number, "Pay period", payroll.period_label),
        ("Working days", payroll.working_days, "Paid days / LOP days",
         f"{payroll.paid_days:g} / {payroll.lop_days:g}"),
    ]
    rows = [
        [_text(a, LABEL), _text(b, VALUE), _text(c, LABEL), _text(d, VALUE)]
        for a, b, c, d in pairs
    ]
    table = Table(rows, colWidths=[35 * mm, 55 * mm, 35 * mm, 55 * mm])
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
        ("BACKGROUND", (0, 0), (-1, -1), LIGHT_GREY),
    ]))
    return table


def _pay_table(payroll):
    earnings = [(label, _inr(amount)) for label, amount in payroll.earning_lines]
    deductions = [(label, _inr(amount)) for label, amount in payroll.deduction_lines]

    rows = [["Earnings", "Amount", "Deductions", "Amount"]]
    for i in range(max(len(earnings), len(deductions))):
        left = earnings[i] if i < len(earnings) else ("", "")
        right = deductions[i] if i < len(deductions) else ("", "")
        rows.append([left[0], left[1], right[0], right[1]])
    rows.append([
        "Gross earnings", _inr(payroll.gross_earnings),
        "Total deductions", _inr(payroll.total_deductions),
    ])

    table = Table(rows, colWidths=[55 * mm, 35 * mm, 55 * mm, 35 * mm])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("BACKGROUND", (0, 0), (-1, 0), GREY),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, -1), (-1, -1), LIGHT_GREY),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return table


def _net_table(payroll):
    table = Table(
        [["Net pay", _inr(payroll.net_salary)]],
        colWidths=[90 * mm, 90 * mm],
    )
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 12),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("BACKGROUND", (0, 0), (-1, -1), GREY),
        ("BOX", (0, 0), (-1, -1), 0.8, BORDER),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return table


def build_payslip_pdf(payroll):
    """Return the payslip as PDF bytes. `payroll` needs employee and department loaded."""
    company = get_company_info()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
        title=f"Payslip {payroll.payslip_number}",
        author=company["name"],
    )

    story = [_text(company["name"], TITLE)]
    if company["address"]:
        story.append(_text(company["address"], SUBTITLE))
    story.append(Spacer(1, 3 * mm))
    story.append(_text(f"Payslip for {payroll.period_label}", SUBTITLE))
    if payroll.is_draft:
        story += [Spacer(1, 2 * mm), _text("DRAFT - not final, do not issue to the employee", NOTICE)]

    story += [Spacer(1, 5 * mm), _info_table(payroll)]
    story += [Spacer(1, 5 * mm), _pay_table(payroll)]
    story += [Spacer(1, 3 * mm), _net_table(payroll)]

    if payroll.is_paid:
        status = f"Paid on {payroll.paid_on:%d %b %Y}"
        if payroll.payment_reference:
            status += f" (ref: {payroll.payment_reference})"
    else:
        status = "Payment pending"
    story += [Spacer(1, 4 * mm), _text(status, BODY)]
    if payroll.notes:
        story += [Spacer(1, 1 * mm), _text(f"Note: {payroll.notes}", BODY)]

    story += [
        Spacer(1, 10 * mm),
        _text("This is a computer-generated payslip and does not need a signature.", FOOTER),
    ]

    doc.build(story)
    return buffer.getvalue()