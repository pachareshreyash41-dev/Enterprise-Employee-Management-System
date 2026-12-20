import csv
import re

from django.db import transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from apps.accounts.permissions import can_manage_employees, can_view_team
from apps.core.utils import get_month_range

from .models import Employee

_NUMERIC = re.compile(r"[+-]?\d+(\.\d+)?")


# ---------------------------------------------------------------------------
# Who is who
# ---------------------------------------------------------------------------
def get_employee_for_user(user):
    """The Employee record linked to this login, or None. Cached on the user object."""
    if not getattr(user, "is_authenticated", False):
        return None
    if not hasattr(user, "_employee_cache"):
        user._employee_cache = (
            Employee.objects.select_related("department").filter(user=user).first()
        )
    return user._employee_cache


def employees_visible_to(user):
    """
    Admin / HR  -> every employee
    Manager     -> themselves, their direct reports and their department
    Employee    -> only themselves
    """
    employees = Employee.objects.with_related()
    if not getattr(user, "is_authenticated", False):
        return employees.none()
    if can_manage_employees(user):
        return employees

    me = get_employee_for_user(user)
    if me is None:
        return employees.none()
    if can_view_team(user):
        return employees.filter(
            Q(pk=me.pk) | Q(manager=me) | Q(department_id=me.department_id)
        )
    return employees.filter(pk=me.pk)


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------
def sync_user_access(employee):
    """Login access follows employment status. Superusers are never locked out."""
    user = employee.user
    if user is None or user.is_superuser:
        return
    should_be_active = employee.status in Employee.ACTIVE_STATUSES
    if user.is_active != should_be_active:
        user.is_active = should_be_active
        user.save(update_fields=["is_active"])


@transaction.atomic
def deactivate_employee(employee, exit_date=None, terminated=False, updated_by=None):
    exit_date = exit_date or timezone.localdate()
    if exit_date < employee.date_of_joining:
        raise ValueError("Exit date cannot be before the joining date.")

    employee.status = Employee.Status.TERMINATED if terminated else Employee.Status.INACTIVE
    employee.date_of_exit = exit_date
    fields = ["status", "date_of_exit", "updated_at"]
    if updated_by is not None:
        employee.updated_by = updated_by
        fields.append("updated_by")
    employee.save(update_fields=fields)

    # An ex-employee cannot keep heading a department
    employee.headed_departments.update(head=None)

    sync_user_access(employee)
    return employee


@transaction.atomic
def reactivate_employee(employee, updated_by=None):
    employee.status = Employee.Status.ACTIVE
    employee.date_of_exit = None
    fields = ["status", "date_of_exit", "updated_at"]
    if updated_by is not None:
        employee.updated_by = updated_by
        fields.append("updated_by")
    employee.save(update_fields=fields)

    sync_user_access(employee)
    return employee


# ---------------------------------------------------------------------------
# Numbers for the dashboard
# ---------------------------------------------------------------------------
def get_employee_stats():
    today = timezone.localdate()
    first_day, last_day = get_month_range(today.year, today.month)

    totals = Employee.objects.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(status=Employee.Status.ACTIVE)),
        on_leave=Count("id", filter=Q(status=Employee.Status.ON_LEAVE)),
        exited=Count("id", filter=Q(status__in=Employee.EXIT_STATUSES)),
        new_this_month=Count("id", filter=Q(date_of_joining__range=(first_day, last_day))),
    )
    by_department = list(
        Employee.objects.active()
        .values(department_name=F("department__name"))
        .annotate(count=Count("id"))
        .order_by("-count", "department_name")
    )
    return {**totals, "by_department": by_department}


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------
def _csv_safe(value):
    """Stop spreadsheet apps from running text like =CMD(...) as a formula."""
    text = "" if value is None else str(value)
    if text and text[0] in "=+-@\t\r" and not _NUMERIC.fullmatch(text):
        return "'" + text
    return text


def write_employee_csv(queryset, fileobj, include_sensitive=False):
    """Write employees to any file-like object (e.g. an HttpResponse)."""
    header = [
        "Employee ID", "First name", "Last name", "Email", "Phone", "Gender",
        "Department", "Designation", "Reporting manager", "Employment type",
        "Status", "Date of joining", "Date of exit",
    ]
    if include_sensitive:
        header += ["Date of birth", "Basic salary (monthly)"]

    writer = csv.writer(fileobj)
    writer.writerow(header)

    for emp in queryset.select_related("department", "manager").iterator(chunk_size=500):
        row = [
            emp.employee_id,
            emp.first_name,
            emp.last_name,
            emp.email,
            emp.phone,
            emp.get_gender_display(),
            emp.department.name,
            emp.designation,
            emp.manager.full_name if emp.manager else "",
            emp.get_employment_type_display(),
            emp.get_status_display(),
            emp.date_of_joining,
            emp.date_of_exit or "",
        ]
        if include_sensitive:
            row += [emp.date_of_birth, emp.basic_salary]
        writer.writerow([_csv_safe(cell) for cell in row])