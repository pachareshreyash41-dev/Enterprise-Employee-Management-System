from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.accounts.permissions import (
    can_approve_leaves,
    can_manage_employees,
    can_view_team,
)
from apps.attendance import services as attendance_services
from apps.core.utils import count_working_days, get_month_range
from apps.employees import services as employee_services
from apps.employees.models import Employee

from .models import LeaveBalance, LeaveRequest, LeaveType

Status = LeaveRequest.Status

DEFAULT_LEAVE_TYPES = [
    {"code": "CL", "name": "Casual Leave", "annual_quota": Decimal("12")},
    {"code": "SL", "name": "Sick Leave", "annual_quota": Decimal("12")},
    {"code": "EL", "name": "Earned Leave", "annual_quota": Decimal("15")},
    {"code": "LOP", "name": "Unpaid Leave", "annual_quota": Decimal("0"),
     "is_paid": False, "is_unlimited": True},
]


class LeaveError(Exception):
    """An action was refused. The message is safe to show the user."""


def format_days(value):
    """Decimal('2.0') -> '2', Decimal('1.5') -> '1.5', Decimal('20') -> '20'"""
    return format(Decimal(str(value)).normalize(), "f")


def _my_employee(user):
    return employee_services.get_employee_for_user(user)


# ---------------------------------------------------------------------------
# Who can see / review / cancel what
# ---------------------------------------------------------------------------
def leaves_visible_to(user):
    """
    Admin / HR  -> every request
    Manager     -> their own and their direct reports' requests
    Employee    -> only their own
    """
    queryset = LeaveRequest.objects.select_related(
        "employee__department", "leave_type", "reviewed_by"
    )
    if not getattr(user, "is_authenticated", False):
        return queryset.none()
    if can_manage_employees(user):
        return queryset

    me = _my_employee(user)
    if me is None:
        return queryset.none()
    if can_view_team(user):
        return queryset.filter(Q(employee=me) | Q(employee__manager=me))
    return queryset.filter(employee=me)


def can_review(user, leave_request):
    """
    Nobody reviews their own request. HR and Admin review anyone's.
    A manager reviews only their direct reports'.
    """
    if leave_request.status != Status.PENDING or not can_approve_leaves(user):
        return False
    me = _my_employee(user)
    if me is not None and leave_request.employee_id == me.pk:
        return False
    if can_manage_employees(user):
        return True
    return me is not None and leave_request.employee.manager_id == me.pk


def can_cancel(user, leave_request):
    """
    Owner: pending requests any time, approved ones only before they start.
    HR / Admin: any pending or approved request of someone else.
    """
    if leave_request.status not in LeaveRequest.BLOCKING_STATUSES:
        return False
    me = _my_employee(user)
    if me is not None and leave_request.employee_id == me.pk:
        return (
            leave_request.status == Status.PENDING
            or leave_request.start_date > timezone.localdate()
        )
    return can_manage_employees(user)


def reviewable_by(user):
    """Pending requests this user is allowed to approve or reject."""
    queryset = leaves_visible_to(user).filter(status=Status.PENDING)
    if not can_approve_leaves(user):
        return queryset.none()
    me = _my_employee(user)
    if me is not None:
        queryset = queryset.exclude(employee=me)
    if can_manage_employees(user):
        return queryset
    if me is None:
        return queryset.none()
    return queryset.filter(employee__manager=me)


def filter_requests(queryset, user, q="", scope="", status="", leave_type=None,
                    date_from=None, date_to=None):
    for term in (q or "").split():
        queryset = queryset.filter(
            Q(employee__employee_id__icontains=term)
            | Q(employee__first_name__icontains=term)
            | Q(employee__last_name__icontains=term)
        )
    if scope == "mine":
        me = _my_employee(user)
        queryset = queryset.filter(employee=me) if me else queryset.none()
    elif scope == "review":
        queryset = queryset.filter(pk__in=reviewable_by(user).values("pk"))
    if status:
        queryset = queryset.filter(status=status)
    if leave_type:
        queryset = queryset.filter(leave_type=leave_type)
    # A request matches when it overlaps the chosen date range
    if date_from:
        queryset = queryset.filter(end_date__gte=date_from)
    if date_to:
        queryset = queryset.filter(start_date__lte=date_to)
    return queryset


# ---------------------------------------------------------------------------
# Balances
#   remaining = allocated - approved days
#   available = remaining - days still waiting for a decision
# ---------------------------------------------------------------------------
def _allocated(employee, leave_type, year):
    allocated = (
        LeaveBalance.objects.filter(employee=employee, leave_type=leave_type, year=year)
        .values_list("allocated", flat=True)
        .first()
    )
    return leave_type.annual_quota if allocated is None else allocated


def _days_total(employee, leave_type, year, status):
    total = LeaveRequest.objects.filter(
        employee=employee, leave_type=leave_type, status=status, start_date__year=year
    ).aggregate(total=Sum("days"))["total"]
    return Decimal(total or 0)


def _days_by_type(employee, year, status):
    rows = (
        LeaveRequest.objects.filter(employee=employee, status=status, start_date__year=year)
        .values("leave_type_id")
        .annotate(total=Sum("days"))
        .order_by()
    )
    return {row["leave_type_id"]: Decimal(row["total"] or 0) for row in rows}


def get_used_days(employee, leave_type, year):
    return _days_total(employee, leave_type, year, Status.APPROVED)


def get_remaining_days(employee, leave_type, year):
    """None for unlimited leave types."""
    if leave_type.is_unlimited:
        return None
    return _allocated(employee, leave_type, year) - get_used_days(employee, leave_type, year)


def get_available_days(employee, leave_type, year):
    """What can still be requested right now. None for unlimited leave types."""
    remaining = get_remaining_days(employee, leave_type, year)
    if remaining is None:
        return None
    return remaining - _days_total(employee, leave_type, year, Status.PENDING)


def get_balances(employee, year=None):
    """One row per active leave type. Reads only, never creates balance rows."""
    year = year or timezone.localdate().year
    allocations = dict(
        LeaveBalance.objects.filter(employee=employee, year=year)
        .values_list("leave_type_id", "allocated")
    )
    approved = _days_by_type(employee, year, Status.APPROVED)
    pending = _days_by_type(employee, year, Status.PENDING)

    rows = []
    for leave_type in LeaveType.objects.filter(is_active=True).order_by("name"):
        used = approved.get(leave_type.pk, Decimal(0))
        waiting = pending.get(leave_type.pk, Decimal(0))
        if leave_type.is_unlimited:
            allocated = remaining = available = None
        else:
            allocated = allocations.get(leave_type.pk, leave_type.annual_quota)
            remaining = allocated - used
            available = remaining - waiting
        rows.append({
            "leave_type": leave_type,
            "year": year,
            "is_unlimited": leave_type.is_unlimited,
            "allocated": allocated,
            "used": used,
            "pending": waiting,
            "remaining": remaining,
            "available": available,
        })
    return rows


def check_balance(employee, leave_type, year, days):
    available = get_available_days(employee, leave_type, year)
    if available is not None and days > available:
        raise LeaveError(
            f"Not enough {leave_type.name} balance: {format_days(max(available, Decimal(0)))} "
            f"day(s) available for {year}, {days} requested."
        )


def _ensure_balance(employee, leave_type, year):
    balance, _ = LeaveBalance.objects.get_or_create(
        employee=employee,
        leave_type=leave_type,
        year=year,
        defaults={"allocated": leave_type.annual_quota},
    )
    return balance


# ---------------------------------------------------------------------------
# Workflow: submit -> approve / reject -> cancel
# ---------------------------------------------------------------------------
def _lock_employee(pk):
    """Serialises everything that touches one employee's leave (no-op on SQLite)."""
    return Employee.objects.select_for_update().get(pk=pk)


def _lock_request(leave_request):
    return LeaveRequest.objects.select_for_update().get(pk=leave_request.pk)


@transaction.atomic
def submit_request(leave_request, performed_by=None):
    """
    Save a new, already form-validated LeaveRequest as Pending.
    Re-checks dates, overlap and balance under a lock so two quick submissions
    cannot both pass.
    """
    employee = _lock_employee(leave_request.employee_id)
    leave_type = leave_request.leave_type

    if not leave_type.is_active:
        raise LeaveError(f"{leave_type.name} can no longer be requested.")
    if employee.status not in Employee.ACTIVE_STATUSES:
        raise LeaveError("Your employment record is not active, so leave cannot be requested.")

    try:
        leave_request.clean()
    except ValidationError as exc:
        raise LeaveError(" ".join(exc.messages)) from exc

    year = leave_request.start_date.year
    days = leave_request.calculate_days(leave_request.start_date, leave_request.end_date)
    if not leave_type.is_unlimited:
        _ensure_balance(employee, leave_type, year)
        check_balance(employee, leave_type, year, days)

    leave_request.status = Status.PENDING
    leave_request.created_by = performed_by
    leave_request.updated_by = performed_by
    leave_request.save()
    return leave_request


def _load_for_review(leave_request, reviewer):
    req = _lock_request(leave_request)
    if req.status != Status.PENDING:
        raise LeaveError(f"This request was already {req.get_status_display().lower()}.")
    me = _my_employee(reviewer)
    if me is not None and req.employee_id == me.pk:
        raise LeaveError("You cannot approve or reject your own leave request.")
    if not can_review(reviewer, req):
        raise LeaveError("You are not allowed to review this request.")
    return req


def _stamp(req, status, reviewer, note):
    req.status = status
    req.reviewed_by = reviewer
    req.reviewed_at = timezone.now()
    req.review_note = (note or "").strip()
    req.updated_by = reviewer
    req.save(update_fields=[
        "status", "reviewed_by", "reviewed_at", "review_note", "updated_by", "updated_at",
    ])


@transaction.atomic
def approve_request(leave_request, reviewer, note=""):
    req = _load_for_review(leave_request, reviewer)
    employee = _lock_employee(req.employee_id)

    if employee.status not in Employee.ACTIVE_STATUSES:
        raise LeaveError(f"{employee.full_name} is no longer an active employee.")

    remaining = get_remaining_days(employee, req.leave_type, req.start_date.year)
    if remaining is not None and req.days > remaining:
        raise LeaveError(
            f"{employee.full_name} has only {format_days(max(remaining, Decimal(0)))} "
            f"{req.leave_type.name} day(s) left for {req.start_date.year}; "
            f"this request needs {req.days}."
        )

    _stamp(req, Status.APPROVED, reviewer, note)
    # Weekdays become On leave in attendance (days already worked are left alone)
    attendance_services.mark_on_leave(
        employee, req.start_date, req.end_date, performed_by=reviewer
    )
    return req


@transaction.atomic
def reject_request(leave_request, reviewer, note=""):
    if not (note or "").strip():
        raise LeaveError("Please give a reason for rejecting the request.")
    req = _load_for_review(leave_request, reviewer)
    _stamp(req, Status.REJECTED, reviewer, note)
    return req


@transaction.atomic
def cancel_request(leave_request, cancelled_by):
    req = _lock_request(leave_request)
    if req.status not in LeaveRequest.BLOCKING_STATUSES:
        raise LeaveError(f"This request is already {req.get_status_display().lower()}.")
    if not can_cancel(cancelled_by, req):
        raise LeaveError("You cannot cancel this request.")

    was_approved = req.status == Status.APPROVED
    req.status = Status.CANCELLED
    req.updated_by = cancelled_by
    req.save(update_fields=["status", "updated_by", "updated_at"])

    if was_approved:
        attendance_services.clear_on_leave(req.employee, req.start_date, req.end_date)
    return req


# ---------------------------------------------------------------------------
# Numbers for other apps
# ---------------------------------------------------------------------------
def get_leave_stats(user):
    """Dashboard cards, scoped to what the user may see."""
    today = timezone.localdate()
    visible = leaves_visible_to(user)
    me = _my_employee(user)
    return {
        "pending_review": reviewable_by(user).count(),
        "on_leave_today": visible.filter(
            status=Status.APPROVED, start_date__lte=today, end_date__gte=today
        ).count(),
        "my_pending": (
            visible.filter(employee=me, status=Status.PENDING).count() if me else 0
        ),
    }


def get_unpaid_leave_days(employee, year, month):
    """
    For payroll: working days of approved unpaid leave that fall inside the month.
    A request running across two months is split correctly.
    """
    first, last = get_month_range(year, month)
    ranges = LeaveRequest.objects.filter(
        employee=employee,
        status=Status.APPROVED,
        leave_type__is_paid=False,
        start_date__lte=last,
        end_date__gte=first,
    ).values_list("start_date", "end_date")
    return sum(
        count_working_days(max(start, first), min(end, last)) for start, end in ranges
    )


def create_default_leave_types():
    """Creates CL, SL, EL and LOP if missing. Safe to run more than once."""
    created = 0
    for data in DEFAULT_LEAVE_TYPES:
        defaults = {key: value for key, value in data.items() if key != "code"}
        _, was_created = LeaveType.objects.get_or_create(code=data["code"], defaults=defaults)
        created += was_created
    return created