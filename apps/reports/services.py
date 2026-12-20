"""
Report numbers, chart data and export tables.

Every report works on the employees the current user is allowed to see, so a
manager's reports only ever cover their own scope. Nothing here is stored:
it is all calculated from the employee, attendance, leave and payroll apps.
"""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.db.models import Count, DecimalField, F, IntegerField, Q, Sum, Value
from django.db.models.functions import Coalesce, ExtractMonth
from django.utils import timezone

from apps.accounts.permissions import can_manage_payroll, can_view_reports
from apps.attendance import services as attendance_services
from apps.attendance.models import Attendance
from apps.core.utils import get_month_range
from apps.departments.models import Department
from apps.employees import services as employee_services
from apps.employees.models import Employee
from apps.leaves import services as leave_services
from apps.leaves.models import LeaveRequest
from apps.payroll import services as payroll_services
from apps.payroll.models import Payroll

from .exporters import ReportTable

REPORTS = {
    "headcount": "Headcount",
    "attendance": "Attendance",
    "leaves": "Leaves",
    "payroll": "Payroll",
}

MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ---------------------------------------------------------------------------
# Filters and access
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ReportFilters:
    month_start: date
    department: "Department | None" = None

    @property
    def year(self):
        return self.month_start.year

    @property
    def month(self):
        return self.month_start.month

    @property
    def scope_label(self):
        return self.department.name if self.department else "All departments"


def available_reports(user):
    """[(key, label), ...] the user may open. Payroll is HR / Admin only."""
    if not can_view_reports(user):
        return []
    return [
        (key, label)
        for key, label in REPORTS.items()
        if key != "payroll" or can_manage_payroll(user)
    ]


def _check_access(report, user):
    if report not in REPORTS:
        raise ValueError(f"Unknown report: {report}")
    if report not in dict(available_reports(user)):
        raise PermissionDenied


def employees_in_scope(user, department=None):
    employees = employee_services.employees_visible_to(user)
    if department:
        employees = employees.filter(department=department)
    return employees


def departments_in_scope(user):
    visible = employee_services.employees_visible_to(user).values("department_id")
    return Department.objects.filter(pk__in=visible).order_by("name")


def _parse_month(raw):
    try:
        parsed = datetime.strptime(raw, "%Y-%m").date()
    except ValueError:
        return None
    return parsed if parsed.year >= 2000 else None


def parse_filters(params, user):
    """
    Read ?month=YYYY-MM&department=<id> safely.
    Returns (ReportFilters, [warning, ...]). Bad input falls back to the defaults.
    """
    this_month = timezone.localdate().replace(day=1)
    warnings = []

    month_start = this_month
    raw_month = (params.get("month") or "").strip()
    if raw_month:
        parsed = _parse_month(raw_month)
        if parsed is None:
            warnings.append("That month was not valid, so the current month is shown.")
        elif parsed > this_month:
            warnings.append("Reports cannot cover a future month, so the current month is shown.")
        else:
            month_start = parsed

    department = None
    raw_department = (params.get("department") or "").strip()
    if raw_department:
        if raw_department.isdigit() and len(raw_department) <= 9:
            department = departments_in_scope(user).filter(pk=int(raw_department)).first()
        if department is None:
            warnings.append("That department was not found, so all departments are shown.")

    return ReportFilters(month_start, department), warnings


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _int_sum(field, condition=None):
    return Coalesce(Sum(field, filter=condition), Value(0), output_field=IntegerField())


def _money_sum(field, condition=None):
    return Coalesce(
        Sum(field, filter=condition),
        Value(Decimal("0.00")),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )


def _percent(part, whole):
    if not whole:
        return Decimal("0.0")
    return min(Decimal(part) / Decimal(whole) * 100, Decimal(100)).quantize(Decimal("0.1"))


def _num(value):
    """Decimal / None -> float, so the value can go into chart JSON."""
    return float(value or 0)


# ---------------------------------------------------------------------------
# Headcount
# ---------------------------------------------------------------------------
def _status_counts():
    status = Employee.Status
    return {
        "active": Count("id", filter=Q(status=status.ACTIVE)),
        "on_leave": Count("id", filter=Q(status=status.ON_LEAVE)),
        "inactive": Count("id", filter=Q(status=status.INACTIVE)),
        "terminated": Count("id", filter=Q(status=status.TERMINATED)),
    }


def _breakdown(employees, field, choices):
    labels = dict(choices)
    rows = (
        employees.values(field)
        .annotate(count=Count("id"))
        .order_by(field)
    )
    return [
        {"key": row[field], "label": labels.get(row[field], row[field]), "count": row["count"]}
        for row in rows
    ]


def get_headcount_report(employees, year, month):
    """Current headcount, plus who joined and who left during the chosen month."""
    first, last = get_month_range(year, month)

    totals = employees.aggregate(
        total=Count("id"),
        joined=Count("id", filter=Q(date_of_joining__range=(first, last))),
        left=Count("id", filter=Q(date_of_exit__range=(first, last))),
        **_status_counts(),
    )
    totals["current"] = totals["active"] + totals["on_leave"]

    by_department = list(
        employees.values(department_name=F("department__name"))
        .annotate(total=Count("id"), **_status_counts())
        .order_by("department_name")
    )
    for row in by_department:
        row["current"] = row["active"] + row["on_leave"]

    return {
        "year": year,
        "month": month,
        "period_start": first,
        "totals": totals,
        "by_department": by_department,
        "by_employment_type": _breakdown(
            employees, "employment_type", Employee.EmploymentType.choices
        ),
        "by_gender": _breakdown(employees, "gender", Employee.Gender.choices),
        "joiners": list(
            employees.filter(date_of_joining__range=(first, last))
            .order_by("date_of_joining", "employee_id")[:50]
        ),
        "leavers": list(
            employees.filter(date_of_exit__range=(first, last))
            .order_by("date_of_exit", "employee_id")[:50]
        ),
    }


# ---------------------------------------------------------------------------
# Attendance
# ---------------------------------------------------------------------------
def get_attendance_report(employees, year, month):
    first, last = get_month_range(year, month)
    monthly = attendance_services.get_monthly_report(employees, year, month)
    rows = monthly["rows"]

    buckets = {}
    for row in rows:
        name = row["employee"].department.name
        bucket = buckets.setdefault(name, {
            "department": name, "employees": 0,
            "present": 0, "late": 0, "half_day": 0, "absent": 0, "on_leave": 0,
            "worked_days": Decimal(0), "working_days": 0,
        })
        bucket["employees"] += 1
        for key in ("present", "late", "half_day", "absent", "on_leave"):
            bucket[key] += row[key]
        bucket["worked_days"] += row["worked_days"]
        bucket["working_days"] += row["working_days"]

    for bucket in buckets.values():
        bucket["attendance_percent"] = _percent(bucket["worked_days"], bucket["working_days"])
    by_department = sorted(buckets.values(), key=lambda bucket: bucket["department"])

    worked = sum((row["worked_days"] for row in rows), Decimal(0))
    expected = sum(row["working_days"] for row in rows)

    low_attendance = sorted(
        (r for r in rows if r["working_days"] and r["attendance_percent"] < 100),
        key=lambda r: (r["attendance_percent"], r["employee"].employee_id),
    )[:5]

    present_states = (Attendance.Status.PRESENT, Attendance.Status.LATE)
    daily = list(
        Attendance.objects.filter(employee__in=employees.values("pk"), date__range=(first, last))
        .values("date")
        .annotate(
            present=Count("id", filter=Q(status__in=present_states)),
            half_day=Count("id", filter=Q(status=Attendance.Status.HALF_DAY)),
            absent=Count("id", filter=Q(status=Attendance.Status.ABSENT)),
            on_leave=Count("id", filter=Q(status=Attendance.Status.ON_LEAVE)),
        )
        .order_by("date")
    )

    return {
        "year": year,
        "month": month,
        "period_start": first,
        "rows": rows,
        "totals": monthly["totals"],
        "employee_count": len(rows),
        "overall_percent": _percent(worked, expected),
        "by_department": by_department,
        "low_attendance": low_attendance,
        "daily": daily,
    }


# ---------------------------------------------------------------------------
# Leaves (whole calendar year, counted by start date like the leave balances)
# ---------------------------------------------------------------------------
def _leave_requests(user, employees, year):
    # leaves_visible_to keeps the leaves app's own rules (a manager sees their
    # own and their direct reports' requests); the employee scope narrows it further
    return leave_services.leaves_visible_to(user).filter(
        employee__in=employees.values("pk"), start_date__year=year
    )


def get_leave_report(user, employees, year):
    status = LeaveRequest.Status
    approved = Q(status=status.APPROVED)
    pending = Q(status=status.PENDING)
    counted = Q(status__in=LeaveRequest.BLOCKING_STATUSES)

    base = _leave_requests(user, employees, year).select_related(None).order_by()

    totals = base.aggregate(
        pending=Count("id", filter=pending),
        approved=Count("id", filter=approved),
        rejected=Count("id", filter=Q(status=status.REJECTED)),
        cancelled=Count("id", filter=Q(status=status.CANCELLED)),
        approved_days=_int_sum("days", approved),
        pending_days=_int_sum("days", pending),
    )

    by_type = list(
        base.values(name=F("leave_type__name"), code=F("leave_type__code"))
        .annotate(
            approved_days=_int_sum("days", approved),
            pending_days=_int_sum("days", pending),
            requests=Count("id", filter=counted),
        )
        .order_by("name")
    )

    by_department = list(
        base.values(department_name=F("employee__department__name"))
        .annotate(
            approved_days=_int_sum("days", approved),
            pending_days=_int_sum("days", pending),
            requests=Count("id", filter=counted),
        )
        .order_by("department_name")
    )

    monthly_days = [0] * 12
    month_rows = (
        base.filter(approved)
        .annotate(start_month=ExtractMonth("start_date"))
        .values("start_month")
        .annotate(approved_days=Sum("days"))
        .order_by("start_month")
    )
    for row in month_rows:
        monthly_days[row["start_month"] - 1] = row["approved_days"] or 0

    top_rows = (
        base.filter(approved)
        .values(
            "employee_id", "employee__employee_id",
            "employee__first_name", "employee__last_name",
            department_name=F("employee__department__name"),
        )
        .annotate(total_days=Sum("days"), request_count=Count("id"))
        .order_by("-total_days", "employee__employee_id")[:10]
    )
    top_takers = [
        {
            "pk": row["employee_id"],
            "employee_id": row["employee__employee_id"],
            "name": f"{row['employee__first_name']} {row['employee__last_name']}".strip(),
            "department": row["department_name"],
            "days": row["total_days"],
            "requests": row["request_count"],
        }
        for row in top_rows
    ]

    return {
        "year": year,
        "totals": totals,
        "by_type": by_type,
        "by_department": by_department,
        "monthly_days": monthly_days,
        "top_takers": top_takers,
    }


# ---------------------------------------------------------------------------
# Payroll (HR / Admin only)
# ---------------------------------------------------------------------------
def _payrolls(user, employees):
    return payroll_services.payrolls_visible_to(user).filter(employee__in=employees.values("pk"))


def get_payroll_report(user, employees, year, month):
    base = _payrolls(user, employees)
    month_qs = base.filter(year=year, month=month)

    totals = payroll_services.summarize(month_qs)
    totals["average_net"] = (
        (totals["net"] / totals["count"]).quantize(Decimal("0.01"))
        if totals["count"] else Decimal("0.00")
    )

    statuses = month_qs.aggregate(
        draft=Count("id", filter=Q(status=Payroll.Status.DRAFT)),
        paid=Count("id", filter=Q(status=Payroll.Status.PAID)),
    )

    by_department = list(
        month_qs.select_related(None)
        .values(department_name=F("employee__department__name"))
        .annotate(
            count=Count("id"),
            gross=_money_sum("gross_earnings"),
            deductions=_money_sum("total_deductions"),
            net=_money_sum("net_salary"),
        )
        .order_by("department_name")
    )

    gross_by_month = [Decimal("0.00")] * 12
    net_by_month = [Decimal("0.00")] * 12
    trend_rows = (
        base.filter(year=year).select_related(None)
        .values("month")
        .annotate(gross=_money_sum("gross_earnings"), net=_money_sum("net_salary"))
        .order_by("month")
    )
    for row in trend_rows:
        gross_by_month[row["month"] - 1] = row["gross"]
        net_by_month[row["month"] - 1] = row["net"]

    missing = 0
    if payroll_services.period_has_ended(year, month):
        missing = (
            payroll_services.payable_employees(year, month)
            .filter(pk__in=employees.values("pk"))
            .exclude(pk__in=month_qs.values("employee_id"))
            .count()
        )

    return {
        "year": year,
        "month": month,
        "period_start": date(year, month, 1),
        "totals": totals,
        "statuses": statuses,
        "missing": missing,
        "by_department": by_department,
        "gross_by_month": gross_by_month,
        "net_by_month": net_by_month,
    }


# ---------------------------------------------------------------------------
# One entry point for the views
# ---------------------------------------------------------------------------
def get_report(report, user, filters):
    _check_access(report, user)
    employees = employees_in_scope(user, filters.department)
    year, month = filters.year, filters.month

    if report == "headcount":
        return get_headcount_report(employees, year, month)
    if report == "attendance":
        return get_attendance_report(employees, year, month)
    if report == "leaves":
        return get_leave_report(user, employees, year)
    return get_payroll_report(user, employees, year, month)


def get_chart_data(report, data):
    """JSON-safe numbers for Chart.js. Keys depend on the report."""
    if report == "headcount":
        return {
            "departments": {
                "labels": [r["department_name"] for r in data["by_department"]],
                "values": [r["current"] for r in data["by_department"]],
            },
            "employment_types": {
                "labels": [r["label"] for r in data["by_employment_type"]],
                "values": [r["count"] for r in data["by_employment_type"]],
            },
        }
    if report == "attendance":
        return {
            "daily": {
                "labels": [r["date"].day for r in data["daily"]],
                "present": [r["present"] for r in data["daily"]],
                "half_day": [r["half_day"] for r in data["daily"]],
                "absent": [r["absent"] for r in data["daily"]],
                "on_leave": [r["on_leave"] for r in data["daily"]],
            },
            "departments": {
                "labels": [r["department"] for r in data["by_department"]],
                "values": [_num(r["attendance_percent"]) for r in data["by_department"]],
            },
        }
    if report == "leaves":
        return {
            "types": {
                "labels": [r["name"] for r in data["by_type"]],
                "values": [r["approved_days"] for r in data["by_type"]],
            },
            "months": {"labels": MONTH_LABELS, "values": data["monthly_days"]},
        }
    return {
        "departments": {
            "labels": [r["department_name"] for r in data["by_department"]],
            "values": [_num(r["net"]) for r in data["by_department"]],
        },
        "trend": {
            "labels": MONTH_LABELS,
            "gross": [_num(v) for v in data["gross_by_month"]],
            "net": [_num(v) for v in data["net_by_month"]],
        },
    }


# ---------------------------------------------------------------------------
# Export tables
# ---------------------------------------------------------------------------
def _headcount_table(employees, filters):
    data = get_headcount_report(employees, filters.year, filters.month)
    totals = data["totals"]
    return ReportTable(
        title="Headcount by department",
        subtitle=f"{filters.scope_label} - as of {timezone.localdate():%d %b %Y}",
        columns=["Department", "Active", "On leave", "Inactive", "Terminated", "Total"],
        rows=[
            [r["department_name"], r["active"], r["on_leave"], r["inactive"],
             r["terminated"], r["total"]]
            for r in data["by_department"]
        ],
        totals=["Total", totals["active"], totals["on_leave"], totals["inactive"],
                totals["terminated"], totals["total"]],
        filename="headcount",
    )


def _attendance_table(employees, filters):
    monthly = attendance_services.get_monthly_report(employees, filters.year, filters.month)
    totals = monthly["totals"]
    return ReportTable(
        title=f"Attendance report - {filters.month_start:%B %Y}",
        subtitle=f"{filters.scope_label}. Working days are Monday to Friday; half days count as 0.5.",
        columns=["Employee ID", "Employee", "Department", "Present", "Late", "Half day",
                 "Absent", "On leave", "Working days", "Days worked", "Attendance %",
                 "Total hours"],
        rows=[
            [r["employee"].employee_id, r["employee"].full_name, r["employee"].department.name,
             r["present"], r["late"], r["half_day"], r["absent"], r["on_leave"],
             r["working_days"], r["worked_days"], r["attendance_percent"], r["total_hours"]]
            for r in monthly["rows"]
        ],
        totals=["Total", "", "", totals["present"], totals["late"], totals["half_day"],
                totals["absent"], totals["on_leave"], "", "", "", totals["total_hours"]],
        filename="attendance",
    )


def _leave_table(user, employees, filters):
    requests = _leave_requests(user, employees, filters.year).order_by(
        "start_date", "employee__employee_id"
    )
    return ReportTable(
        title=f"Leave register - {filters.year}",
        subtitle=f"{filters.scope_label}. Requests that start in {filters.year}.",
        columns=["Employee ID", "Employee", "Department", "Leave type", "From", "To",
                 "Days", "Status"],
        rows=[
            [r.employee.employee_id, r.employee.full_name, r.employee.department.name,
             r.leave_type.name, r.start_date, r.end_date, r.days, r.get_status_display()]
            for r in requests
        ],
        filename="leave_register",
    )


def _payroll_table(user, employees, filters):
    queryset = _payrolls(user, employees).filter(year=filters.year, month=filters.month)
    totals = payroll_services.summarize(queryset)
    return ReportTable(
        title=f"Payroll summary - {filters.month_start:%B %Y}",
        subtitle=f"{filters.scope_label}. Amounts in INR.",
        columns=["Payslip no.", "Employee ID", "Employee", "Department", "Paid days",
                 "LOP days", "Gross earnings", "Total deductions", "Net salary",
                 "Status", "Paid on"],
        rows=[
            [p.payslip_number, p.employee.employee_id, p.employee.full_name,
             p.employee.department.name, p.paid_days, p.lop_days, p.gross_earnings,
             p.total_deductions, p.net_salary, p.get_status_display(), p.paid_on]
            for p in queryset.order_by("employee__employee_id")
        ],
        totals=["Total", "", "", "", "", "", totals["gross"], totals["deductions"],
                totals["net"], "", ""],
        filename="payroll_summary",
    )


def get_export_table(report, user, filters):
    _check_access(report, user)
    employees = employees_in_scope(user, filters.department)
    if report == "headcount":
        return _headcount_table(employees, filters)
    if report == "attendance":
        return _attendance_table(employees, filters)
    if report == "leaves":
        return _leave_table(user, employees, filters)
    return _payroll_table(user, employees, filters)


# ---------------------------------------------------------------------------
# Main dashboard cards
# ---------------------------------------------------------------------------
def get_dashboard_summary(user):
    """Numbers for dashboard.html, scoped to what this user may see."""
    employees = employee_services.employees_visible_to(user)
    summary = {"leaves": leave_services.get_leave_stats(user)}

    if can_view_reports(user):
        status = Employee.Status
        summary["headcount"] = employees.aggregate(
            total=Count("id"),
            active=Count("id", filter=Q(status=status.ACTIVE)),
            on_leave=Count("id", filter=Q(status=status.ON_LEAVE)),
        )
        summary["attendance"] = attendance_services.get_daily_summary(employees)

    if can_manage_payroll(user):
        summary["payroll"] = payroll_services.get_payroll_stats()
    return summary