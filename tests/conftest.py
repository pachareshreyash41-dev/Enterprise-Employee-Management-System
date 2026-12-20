"""
Fixtures shared by every test file.

The clock is frozen at Monday 14 December 2026, 10:00 (Asia/Kolkata) for every test,
so "today", month ends and weekdays never change under a test. Use `set_clock(...)`
to move it. Dates used across the tests:

    Mon 7 Dec  Tue 8  Wed 9  Thu 10  Fri 11  Sat 12  Sun 13
    Mon 14 Dec (today)  Tue 15  Wed 16  Thu 17  Fri 18  Sat 19  Sun 20  Mon 21

November 2026 has 21 working days (Mon-Fri) and December 2026 has 23.
"""
import csv
import io
import itertools
from datetime import date, datetime
from datetime import timezone as dt_timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import Client
from django.utils import timezone

from apps.core.models import Role
from apps.departments.models import Department
from apps.employees.models import Employee
from apps.leaves.models import LeaveType
from apps.leaves.services import create_default_leave_types

User = get_user_model()

PASSWORD = "Test-Pass-12345"
FROZEN_LOCAL_NOW = datetime(2026, 12, 14, 10, 0, 0)  # a Monday


# ---------------------------------------------------------------------------
# Clock
# ---------------------------------------------------------------------------
def _freeze(monkeypatch, naive_local):
    moment = timezone.make_aware(naive_local)
    # localtime(), localdate(), auto_now fields and the services all go through this
    monkeypatch.setattr(timezone, "now", lambda: moment.astimezone(dt_timezone.utc))
    return moment


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    return _freeze(monkeypatch, FROZEN_LOCAL_NOW)


@pytest.fixture
def set_clock(monkeypatch):
    """set_clock(2026, 12, 14, 9, 30) moves "now" to that local time."""
    def _set(year, month, day, hour=10, minute=0, second=0):
        return _freeze(monkeypatch, datetime(year, month, day, hour, minute, second))
    return _set


@pytest.fixture
def today():
    return timezone.localdate()


@pytest.fixture
def password():
    return PASSWORD


# ---------------------------------------------------------------------------
# Factories
# ---------------------------------------------------------------------------
@pytest.fixture
def make_user(db):
    counter = itertools.count(1)

    def _make(username=None, role=None, **extra):
        # Both styles are used by the tests: make_user("asha", role=Role.HR) and make_user(Role.HR)
        if role is None and username in Role.values:
            username, role = None, username
        role = role or Role.EMPLOYEE
        number = next(counter)
        username = username or f"user{number}"
        extra.setdefault("email", f"{username}@example.com")
        return User.objects.create_user(username=username, password=PASSWORD, role=role, **extra)

    return _make


def _default_department():
    return Department.objects.get_or_create(code="ENG", defaults={"name": "Engineering"})[0]


@pytest.fixture
def department(db):
    """The default department every employee lands in unless a test says otherwise."""
    return _default_department()


@pytest.fixture
def make_department(db):
    counter = itertools.count(1)

    def _make(name=None, code=None, **extra):
        number = next(counter)
        return Department.objects.create(
            name=name or f"Department {number}", code=code or f"D{number:02d}", **extra
        )

    return _make


@pytest.fixture
def make_employee(db):
    counter = itertools.count(1)

    def _make(**kwargs):
        number = next(counter)
        data = {
            "first_name": f"First{number}",
            "last_name": f"Last{number}",
            "gender": Employee.Gender.MALE,
            "date_of_birth": date(1990, 5, 20),
            "email": f"employee{number}@example.com",
            "phone": f"9{number:09d}",
            "designation": "Developer",
            "date_of_joining": date(2020, 1, 1),
            "basic_salary": Decimal("50000.00"),
        }
        data.update(kwargs)
        if "department" not in data:
            data["department"] = _default_department()
        return Employee.objects.create(**data)

    return _make


@pytest.fixture
def make_account(make_user, make_employee):
    """make_account("asha", Role.MANAGER) -> (login user, linked Employee)."""
    def _make(username, role=Role.EMPLOYEE, **employee_kwargs):
        user = make_user(username, role=role)
        employee_kwargs.setdefault("first_name", username.title())
        employee_kwargs.setdefault("email", user.email)
        return user, make_employee(user=user, **employee_kwargs)

    return _make


@pytest.fixture
def make_person(make_user, make_employee):
    """make_person(role, **employee_fields) -> (user, employee) linked to each other."""
    def _make(role=Role.EMPLOYEE, **employee_fields):
        user = make_user(role)
        employee_fields.setdefault("email", user.email)
        return user, make_employee(user=user, **employee_fields)

    return _make


@pytest.fixture
def org(make_department, make_person, make_employee):
    """Two departments. The manager sees themselves, the report, the colleague and the plain
    employee (same department), but not the outsider."""
    platform = make_department("Platform", "PLT")
    support = make_department("Support", "SUP")
    manager_user, manager = make_person(Role.MANAGER, department=platform)
    plain_user, plain = make_person(Role.EMPLOYEE, department=platform)
    return SimpleNamespace(
        platform=platform, support=support,
        manager_user=manager_user, manager=manager,
        plain_user=plain_user, plain=plain,
        report=make_employee(department=support, manager=manager),
        colleague=make_employee(department=platform),
        outsider=make_employee(department=support),
    )


@pytest.fixture
def freeze_time(monkeypatch):
    """freeze_time(2026, 3, 10, 9, 30) makes the app believe it is that local time."""
    real_localtime = timezone.localtime

    def _freeze(year, month, day, hour=10, minute=0, second=0):
        frozen = timezone.make_aware(datetime(year, month, day, hour, minute, second))

        def fake_localtime(value=None, *args, **kwargs):
            return frozen if value is None else real_localtime(value, *args, **kwargs)

        monkeypatch.setattr(timezone, "localtime", fake_localtime)
        return frozen

    return _freeze


@pytest.fixture
def frozen_today(freeze_time):
    """'Now' becomes Tuesday 10 March 2026, 10:00. Returns that date."""
    freeze_time(2026, 3, 10, 10, 0)
    return date(2026, 3, 10)


@pytest.fixture
def messages_of():
    def _messages(response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    return _messages


@pytest.fixture
def csv_rows():
    def _rows(response):
        return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))

    return _rows


# ---------------------------------------------------------------------------
# One ready-made login per role. All except site_admin have a linked Employee
# (reachable as `user.employee`) in the default Engineering department.
# ---------------------------------------------------------------------------
@pytest.fixture
def site_admin(db):
    return User.objects.create_superuser("siteadmin", "siteadmin@example.com", PASSWORD)


@pytest.fixture
def hr_user(make_account):
    return make_account("hruser", Role.HR)[0]


@pytest.fixture
def manager_user(make_account):
    return make_account("manageruser", Role.MANAGER)[0]


@pytest.fixture
def worker_user(make_account):
    return make_account("workeruser", Role.EMPLOYEE)[0]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
@pytest.fixture
def client_for():
    """client_for(user) -> a test client that is already signed in as that user."""
    def _client_for(user):
        client = Client()
        client.force_login(user)
        return client

    return _client_for


@pytest.fixture
def flash():
    """flash(response) -> the flash messages that request produced, as strings."""
    def _flash(response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    return _flash


@pytest.fixture
def leave_types(db):
    """The four default leave types keyed by code: CL, SL, EL and LOP (unpaid, no limit)."""
    create_default_leave_types()
    return {leave_type.code: leave_type for leave_type in LeaveType.objects.all()}