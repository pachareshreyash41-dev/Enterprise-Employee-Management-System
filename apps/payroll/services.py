import csv
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.accounts.permissions import can_manage_payroll
from apps.attendance.models import Attendance
from apps.core.utils import count_working_days, get_month_range
from apps.employees import services as employee_services
from apps.employees.models import Employee
from apps.employees.services import _csv_safe
from apps.leaves.models import LeaveRequest

from .models import Payroll

Status = Payroll.Status

# ---------------------------------------------------------------------------
# Salary rules. Change them here (adjust to your company and state).
# ---------------------------------------------------------------------------
HRA_PERCENT = Decimal("40")           # HRA as % of basic
PF_PERCENT = Decimal("12")            # employee provident fund, % of basic
PF_WAGE_CEILING = Decimal("15000")    # PF is calculated on at most this much basic per month
PT_THRESHOLD = Decimal("10000")       # professional tax applies above this monthly pay
PT_AMOUNT = Decimal("200")            # flat monthly professional tax
HALF_DAY = Decimal("0.5")

# Fields HR may change on a draft payroll
ADJUSTABLE_FIELDS = (
    "other_allowances", "bonus", "tds", "other_deductions", "count_unmarked_as_absent",
)


class PayrollError(Exception):
    """An action was refused. The message is safe to show the user."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def money(value):
    return Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def previous_month(today=None):
    """(year, month) of the month before the current one."""
    today = today or timezone.localdate()
    last_of_previous = today.replace(day=1) - timedelta(days=1)
    return last_of_previous.year, last_of_previous.month


def period_has_ended(year, month):
    return get_month_range(year, month)[1] < timezone.localdate()


def _validate_period(year, month):
    if not 1 <= month <= 12:
        raise PayrollError("Month must be between 1 and 12.")
    if not period_has_ended(year, month):
        raise PayrollError(
            "Payroll can only be generated for a month that has already ended, "
            "so that every day's attendance is final."
        )


def masked_bank_account(employee):
    number = employee.bank_account_number or ""
    if not number:
        return ""
    return "X" * max(len(number) - 4, 0) + number[-4:]


def get_company_info():
    """Shown on payslips. Optionally set COMPANY_NAME / COMPANY_ADDRESS in settings."""
    return {
        "name": getattr(settings, "COMPANY_NAME", "Enterprise Employee Management System"),
        "address": getattr(settings, "COMPANY_ADDRESS", ""),
    }


def _days(start, end):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


# ---------------------------------------------------------------------------
# Who can see what
#   Admin / HR -> every payroll (drafts too)
#   Everyone else -> only their own, and only once it is Paid
# ---------------------------------------------------------------------------
def payrolls_visible_to(user):
    queryset = Payroll.objects.select_related("employee__department")
    if not getattr(user, "is_authenticated", False):
        return queryset.none()
    if can_manage_payroll(user):
        return queryset

    me = employee_services.get_employee_for_user(user)
    if me is None:
        return queryset.none()
    return queryset.filter(employee=me, status=Status.PAID)


def filter_payrolls(queryset, q="", month=None, department=None, status=""):
    for term in (q or "").split():
        queryset = queryset.filter(
            Q(employee__employee_id__icontains=term)
            | Q(employee__first_name__icontains=term)
            | Q(employee__last_name__icontains=term)
        )
    if month:
        queryset = queryset.filter(year=month.year, month=month.month)
    if department:
        queryset = queryset.filter(employee__department=department)
    if status:
        queryset = queryset.filter(status=status)
    return queryset


# ---------------------------------------------------------------------------
# The calculation (pure: reads attendance and leave, writes nothing)
# ---------------------------------------------------------------------------
def payable_employees(year, month, department=None):
    """Employees employed at any point in the month."""
    first, last = get_month_range(year, month)
    queryset = Employee.objects.filter(date_of_joining__lte=last).filter(
        Q(date_of_exit__gte=first)
        | Q(date_of_exit__isnull=True, status__in=Employee.ACTIVE_STATUSES)
    )
    if department:
        queryset = queryset.filter(department=department)
    return queryset.order_by("employee_id")


def _attendance_breakdown(employee, start, end):
    """
    Classify every weekday from start to end exactly once, so a day can never
    be deducted twice (for example an absent day inside approved unpaid leave).
    Paid: present, late, and days on paid leave.
    """
    attendance = Attendance.Status
    records = dict(
        Attendance.objects.filter(employee=employee, date__range=(start, end))
        .values_list("date", "status")
    )

    unpaid_leave_dates = set()
    leave_ranges = LeaveRequest.objects.filter(
        employee=employee,
        status=LeaveRequest.Status.APPROVED,
        leave_type__is_paid=False,
        start_date__lte=end,
        end_date__gte=start,
    ).values_list("start_date", "end_date")
    for leave_start, leave_end in leave_ranges:
        unpaid_leave_dates.update(_days(max(leave_start, start), min(leave_end, end)))

    counts = {"absent": 0, "half_day": 0, "unpaid_leave": 0, "unmarked": 0}
    for day in _days(start, end):
        if day.weekday() >= 5:
            continue
        recorded = records.get(day)
        if recorded in (attendance.PRESENT, attendance.LATE):
            continue
        if recorded == attendance.HALF_DAY:
            counts["half_day"] += 1
        elif day in unpaid_leave_dates:
            counts["unpaid_leave"] += 1
        elif recorded == attendance.ABSENT:
            counts["absent"] += 1
        elif recorded is None:
            counts["unmarked"] += 1
        # anything else is an On-leave day on a paid leave type: paid
    return counts


def calculate_payroll(employee, year, month, *, other_allowances=0, bonus=0, tds=0,
                      other_deductions=0, count_unmarked_as_absent=False):
    """Return every payroll figure as a dict whose keys are Payroll field names."""
    first, last = get_month_range(year, month)
    start = max(first, employee.date_of_joining)
    end = min(last, employee.date_of_exit) if employee.date_of_exit else last
    if start > end:
        raise PayrollError(f"{employee.full_name} was not employed during {first:%B %Y}.")

    working_days = count_working_days(first, last)
    employed_days = count_working_days(start, end)
    if not employed_days:
        raise PayrollError(f"{employee.full_name} has no working days in {first:%B %Y}.")

    basic = money(employee.basic_salary)
    if basic <= 0:
        raise PayrollError(f"{employee.full_name} has no basic salary set.")

    other_allowances, bonus, tds, other_deductions = (
        money(other_allowances), money(bonus), money(tds), money(other_deductions)
    )
    if min(other_allowances, bonus, tds, other_deductions) < 0:
        raise PayrollError("Allowances, bonus and deductions cannot be negative.")

    # --- Days -----------------------------------------------------------------
    counts = _attendance_breakdown(employee, start, end)
    unpaid_days = (
        Decimal(counts["absent"])
        + Decimal(counts["half_day"]) * HALF_DAY
        + Decimal(counts["unpaid_leave"])
    )
    if count_unmarked_as_absent:
        unpaid_days += counts["unmarked"]

    paid_days = max(Decimal(employed_days) - unpaid_days, Decimal(0))
    lop_days = Decimal(working_days) - paid_days  # also covers days before joining / after exit

    # --- Money ----------------------------------------------------------------
    hra = money(basic * HRA_PERCENT / 100)
    fixed_gross = basic + hra + other_allowances
    lop_deduction = money(fixed_gross * lop_days / working_days)

    earned_basic = basic * paid_days / working_days
    provident_fund = money(min(earned_basic, PF_WAGE_CEILING) * PF_PERCENT / 100)

    gross_earnings = fixed_gross + bonus
    earned_gross = gross_earnings - lop_deduction
    professional_tax = PT_AMOUNT if earned_gross > PT_THRESHOLD else Decimal("0.00")

    total_deductions = lop_deduction + provident_fund + professional_tax + tds + other_deductions
    net_salary = gross_earnings - total_deductions
    if net_salary < 0:
        raise PayrollError(
            f"Deductions are more than the earnings for {employee.full_name}. "
            "Reduce the TDS or other deductions."
        )

    return {
        "working_days": working_days,
        "paid_days": paid_days,
        "lop_days": lop_days,
        "absent_days": counts["absent"],
        "half_days": counts["half_day"],
        "unpaid_leave_days": counts["unpaid_leave"],
        "unmarked_days": counts["unmarked"],
        "count_unmarked_as_absent": bool(count_unmarked_as_absent),
        "basic_salary": basic,
        "hra": hra,
        "other_allowances": other_allowances,
        "bonus": bonus,
        "lop_deduction": lop_deduction,
        "provident_fund": provident_fund,
        "professional_tax": professional_tax,
        "tds": tds,
        "other_deductions": other_deductions,
        "gross_earnings": gross_earnings,
        "total_deductions": total_deductions,
        "net_salary": net_salary,
    }


# ---------------------------------------------------------------------------
# Generate
# ---------------------------------------------------------------------------
@transaction.atomic
def generate_payroll(employee, year, month, performed_by=None, **inputs):
    """Create a Draft payroll for one employee. `inputs` are the adjustable fields."""
    _validate_period(year, month)
    if Payroll.objects.filter(employee=employee, year=year, month=month).exists():
        raise PayrollError(f"Payroll for {employee.full_name} already exists for {month:02d}/{year}.") from None

    values = calculate_payroll(employee, year, month, **inputs)
    try:
        with transaction.atomic():
            return Payroll.objects.create(
                employee=employee, year=year, month=month, status=Status.DRAFT,
                created_by=performed_by, updated_by=performed_by, **values,
            )
    except IntegrityError:  # two HR users generating at the same moment
        raise PayrollError(f"Payroll for {employee.full_name} already exists for {month:02d}/{year}.")


def generate_bulk(year, month, department=None, count_unmarked_as_absent=False, performed_by=None):
    """
    Draft payroll for every employee who has none yet for this month.
    Each employee is its own transaction, so one failure never blocks the rest.
    Returns {"created": int, "existing": int, "failed": [(employee, reason), ...]}.
    """
    _validate_period(year, month)

    already = Payroll.objects.filter(year=year, month=month)
    employees = payable_employees(year, month, department).exclude(
        pk__in=already.values("employee_id")
    )
    existing = payable_employees(year, month, department).filter(
        pk__in=already.values("employee_id")
    ).count()

    created, failed = 0, []
    for employee in employees:
        try:
            generate_payroll(
                employee, year, month, performed_by=performed_by,
                count_unmarked_as_absent=count_unmarked_as_absent,
            )
            created += 1
        except PayrollError as exc:
            failed.append((employee, str(exc)))
    return {"created": created, "existing": existing, "failed": failed}


# ---------------------------------------------------------------------------
# Edit, pay, delete
# ---------------------------------------------------------------------------
def _lock(payroll):
    return (
        Payroll.objects.select_for_update()
        .select_related("employee__department")
        .get(pk=payroll.pk)
    )


@transaction.atomic
def recalculate_payroll(payroll, performed_by=None, **changes):
    """
    Draft only. Re-reads attendance, leave and the employee's current salary.
    `changes` may hold any ADJUSTABLE_FIELDS value plus `notes`; anything not
    given keeps its stored value.
    """
    payroll = _lock(payroll)
    if not payroll.is_draft:
        raise PayrollError("Only draft payroll can be changed. This one is already paid.")

    inputs = {name: changes.get(name, getattr(payroll, name)) for name in ADJUSTABLE_FIELDS}
    values = calculate_payroll(payroll.employee, payroll.year, payroll.month, **inputs)
    for name, value in values.items():
        setattr(payroll, name, value)
    if "notes" in changes:
        payroll.notes = (changes["notes"] or "").strip()
    payroll.updated_by = performed_by
    payroll.save()
    return payroll


def _check_payment_date(paid_on):
    paid_on = paid_on or timezone.localdate()
    if paid_on > timezone.localdate():
        raise PayrollError("The payment date cannot be in the future.")
    return paid_on


@transaction.atomic
def mark_paid(payroll, paid_on=None, reference="", performed_by=None):
    payroll = _lock(payroll)
    if not payroll.is_draft:
        raise PayrollError("This payroll is already marked as paid.")

    payroll.status = Status.PAID
    payroll.paid_on = _check_payment_date(paid_on)
    payroll.payment_reference = (reference or "").strip()
    payroll.updated_by = performed_by
    payroll.save(update_fields=[
        "status", "paid_on", "payment_reference", "updated_by", "updated_at",
    ])
    return payroll


@transaction.atomic
def mark_month_paid(year, month, paid_on=None, reference="", performed_by=None):
    """Mark every draft of one month as paid. Returns how many were updated."""
    return Payroll.objects.filter(year=year, month=month, status=Status.DRAFT).update(
        status=Status.PAID,
        paid_on=_check_payment_date(paid_on),
        payment_reference=(reference or "").strip(),
        updated_by=performed_by,
        updated_at=timezone.now(),
    )


@transaction.atomic
def reopen_payroll(payroll, performed_by=None):
    """Paid -> Draft, for correcting a mistake. Used from the admin site only."""
    payroll = _lock(payroll)
    if not payroll.is_paid:
        raise PayrollError("Only paid payroll can be reopened.")
    payroll.status = Status.DRAFT
    payroll.paid_on = None
    payroll.payment_reference = ""
    payroll.updated_by = performed_by
    payroll.save(update_fields=[
        "status", "paid_on", "payment_reference", "updated_by", "updated_at",
    ])
    return payroll


@transaction.atomic
def delete_draft(payroll):
    payroll = _lock(payroll)
    if not payroll.is_draft:
        raise PayrollError("Paid payroll cannot be deleted.")
    payroll.delete()


# ---------------------------------------------------------------------------
# Numbers for lists and the dashboard
# ---------------------------------------------------------------------------
def _total(field):
    return Coalesce(
        Sum(field),
        Value(Decimal("0.00")),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )


def summarize(queryset):
    """count, gross, deductions and net for any payroll queryset."""
    return queryset.aggregate(
        count=Count("pk"),
        gross=_total("gross_earnings"),
        deductions=_total("total_deductions"),
        net=_total("net_salary"),
    )


def get_payroll_stats():
    """Dashboard cards for the most recent month that can be processed."""
    year, month = previous_month()
    queryset = Payroll.objects.filter(year=year, month=month)
    stats = summarize(queryset)
    stats.update(
        year=year,
        month=month,
        drafts=queryset.filter(status=Status.DRAFT).count(),
        paid=queryset.filter(status=Status.PAID).count(),
        missing=payable_employees(year, month)
        .exclude(pk__in=queryset.values("employee_id"))
        .count(),
    )
    return stats


# ---------------------------------------------------------------------------
# CSV export (payroll register)
# ---------------------------------------------------------------------------
def write_payroll_csv(queryset, fileobj):
    writer = csv.writer(fileobj)
    writer.writerow([
        "Payslip no.", "Employee ID", "Employee", "Department", "Period",
        "Working days", "Paid days", "LOP days",
        "Basic", "HRA", "Other allowances", "Bonus", "Gross earnings",
        "LOP deduction", "Provident fund", "Professional tax", "TDS", "Other deductions",
        "Total deductions", "Net salary", "Status", "Paid on", "Payment reference",
    ])
    for p in queryset.select_related("employee__department").iterator(chunk_size=500):
        row = [
            p.payslip_number, p.employee.employee_id, p.employee.full_name,
            p.employee.department.name, p.period_label,
            p.working_days, f"{p.paid_days:g}", f"{p.lop_days:g}",
            p.basic_salary, p.hra, p.other_allowances, p.bonus, p.gross_earnings,
            p.lop_deduction, p.provident_fund, p.professional_tax, p.tds, p.other_deductions,
            p.total_deductions, p.net_salary, p.get_status_display(),
            p.paid_on or "", p.payment_reference,
        ]
        writer.writerow([_csv_safe(cell) for cell in row])