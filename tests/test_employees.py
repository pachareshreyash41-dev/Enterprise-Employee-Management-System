import io
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from pytest_django.asserts import assertContains, assertNotContains

from apps.attendance.models import Attendance
from apps.core.models import Role
from apps.employees import services
from apps.employees.forms import EmployeeForm
from apps.employees.models import Employee

Status = Employee.Status


def payload(department, **overrides):
    data = {
        "user": "", "first_name": "Asha", "last_name": "Rao", "gender": "F",
        "date_of_birth": "1992-04-15", "email": "asha.rao@example.com", "phone": "9876543210",
        "emergency_contact_name": "", "emergency_contact_phone": "", "address": "",
        "city": "Pune", "state": "Maharashtra", "postal_code": "411001", "country": "India",
        "department": department.pk, "manager": "", "designation": "Engineer",
        "employment_type": "full_time", "status": "active",
        "date_of_joining": "2024-06-01", "date_of_exit": "",
        "basic_salary": "60000", "pan_number": "abcde1234f", "bank_name": "SBI",
        "bank_account_number": "1234 5678 9012", "ifsc_code": "sbin0001234",
    }
    data.update(overrides)
    return data


# ------------------------------------------------------------------ model
def test_employee_ids_are_sequential_and_keep_counting_past_9999(make_employee):
    assert [make_employee().employee_id for _ in range(3)] == ["EMP0001", "EMP0002", "EMP0003"]


def test_employee_id_after_emp9999(make_employee):
    make_employee(employee_id="EMP9999")
    assert make_employee().employee_id == "EMP10000"
    assert make_employee().employee_id == "EMP10001"


def test_resaving_keeps_the_id_and_lowercases_the_email(make_employee):
    employee = make_employee(email="  Mixed@Example.COM ")
    assert employee.email == "mixed@example.com"
    employee.designation = "Lead"
    employee.save()
    assert employee.employee_id == "EMP0001"


def test_exit_date_rules(make_employee):
    employee = make_employee(date_of_joining=date(2024, 6, 1))
    employee.date_of_exit = date(2024, 5, 1)
    with pytest.raises(ValidationError) as exc:
        employee.clean()
    assert "date_of_exit" in exc.value.message_dict

    employee.date_of_exit = None
    employee.status = Status.INACTIVE  # leaving without an exit date
    with pytest.raises(ValidationError) as exc:
        employee.clean()
    assert "date_of_exit" in exc.value.message_dict


def test_manager_loops_are_rejected(make_employee):
    boss = make_employee()
    report = make_employee(manager=boss)
    boss.manager = report
    with pytest.raises(ValidationError) as exc:
        boss.clean()
    assert "manager" in exc.value.message_dict
    boss.manager = boss
    with pytest.raises(ValidationError):
        boss.clean()
    boss.manager = None
    report.clean()  # a normal reporting line is fine


@pytest.mark.parametrize("status, active", [
    (Status.ACTIVE, True), (Status.ON_LEAVE, True), (Status.INACTIVE, False), (Status.TERMINATED, False),
])
def test_is_active(make_employee, status, active):
    assert make_employee(status=status).is_active is active
    assert Employee.objects.active().exists() is active


def test_name_helpers_age_and_tenure(make_employee, frozen_today):
    employee = make_employee(first_name="asha", last_name="rao",
                             date_of_birth=date(1990, 3, 11), date_of_joining=date(2024, 1, 10))
    assert (employee.full_name, employee.initials) == ("asha rao", "AR")
    assert employee.age == 35  # turns 36 tomorrow
    assert employee.tenure == "2y 2m"
    employee.date_of_exit = date(2025, 1, 10)
    assert employee.tenure == "1y 0m"


# --------------------------------------------------------------- services
def test_get_employee_for_user(make_person, make_user):
    user, employee = make_person()
    assert services.get_employee_for_user(user) == employee
    assert services.get_employee_for_user(make_user()) is None
    assert services.get_employee_for_user(AnonymousUser()) is None


def test_visibility_follows_the_role(org, make_user):
    def visible(user):
        return set(services.employees_visible_to(user).values_list("pk", flat=True))

    everyone = {org.manager.pk, org.plain.pk, org.report.pk, org.colleague.pk, org.outsider.pk}
    assert visible(make_user(Role.HR)) == everyone
    assert visible(org.manager_user) == {org.manager.pk, org.plain.pk, org.report.pk, org.colleague.pk}
    assert visible(org.plain_user) == {org.plain.pk}
    assert visible(AnonymousUser()) == set()


def test_deactivate_and_reactivate(make_person):
    user, employee = make_person()
    services.deactivate_employee(employee, exit_date=date(2025, 5, 31), updated_by=user)
    employee.refresh_from_db()
    user.refresh_from_db()
    assert (employee.status, employee.date_of_exit, user.is_active) == (Status.INACTIVE, date(2025, 5, 31), False)
    assert employee.updated_by == user

    services.reactivate_employee(employee)
    employee.refresh_from_db()
    user.refresh_from_db()
    assert (employee.status, employee.date_of_exit, user.is_active) == (Status.ACTIVE, None, True)


def test_deactivate_options_and_limits(make_employee, make_user):
    employee = make_employee(date_of_joining=date(2024, 1, 1))
    with pytest.raises(ValueError):
        services.deactivate_employee(employee, exit_date=date(2020, 1, 1))
    services.deactivate_employee(employee, exit_date=date(2025, 1, 1), terminated=True)
    assert employee.status == Status.TERMINATED

    root = make_user(is_superuser=True)  # superusers are never locked out
    linked = make_employee(user=root)
    services.deactivate_employee(linked, exit_date=date(2025, 1, 1))
    root.refresh_from_db()
    assert root.is_active is True


def test_deactivating_the_head_leaves_the_post_empty(make_employee, make_department):
    dept = make_department("Finance", "FIN")
    head = make_employee(department=dept)
    dept.head = head
    dept.save()
    services.deactivate_employee(head)  # relies on the one-line change from the departments step
    dept.refresh_from_db()
    assert dept.head is None


def test_employee_stats(make_employee, make_department):
    other = make_department("Other", "OTH")
    make_employee()
    make_employee(status=Status.ON_LEAVE)
    make_employee(status=Status.INACTIVE, date_of_exit=date(2025, 1, 1), department=other)
    make_employee(date_of_joining=timezone.localdate())
    stats = services.get_employee_stats()
    assert (stats["total"], stats["active"], stats["on_leave"], stats["exited"], stats["new_this_month"]) == (4, 2, 1, 1, 1)
    assert {r["department_name"]: r["count"] for r in stats["by_department"]} == {"Engineering": 3}


@pytest.mark.parametrize("value, expected", [
    ("=SUM(A1)", "'=SUM(A1)"), ("+91 98765", "'+91 98765"), ("@cmd", "'@cmd"),
    ("-5", "-5"), ("-5.25", "-5.25"), ("Normal", "Normal"), (None, ""), ("", ""), (0, "0"),
])
def test_csv_values_cannot_run_as_formulas(value, expected):
    assert services._csv_safe(value) == expected


def test_csv_export_hides_sensitive_columns_unless_asked(make_employee):
    import csv

    make_employee(first_name="=EVIL()", basic_salary=Decimal("12345.00"))

    def export(**kwargs):
        buffer = io.StringIO()
        services.write_employee_csv(Employee.objects.all(), buffer, **kwargs)
        return list(csv.reader(io.StringIO(buffer.getvalue())))

    plain = export()
    assert "Basic salary (monthly)" not in plain[0]
    assert plain[1][:2] == ["EMP0001", "'=EVIL()"]
    assert export(include_sensitive=True)[1][-1] == "12345.00"


# ------------------------------------------------------------------ forms
def test_form_normalises_pan_ifsc_and_account(department):
    form = EmployeeForm(data=payload(department))
    assert form.is_valid(), form.errors
    employee = form.save()
    assert (employee.pan_number, employee.ifsc_code, employee.bank_account_number) == (
        "ABCDE1234F", "SBIN0001234", "123456789012")


def test_form_age_rule(department):
    today = timezone.localdate()
    day = min(today.day, 28)
    too_young = date(today.year - 17, today.month, day).isoformat()
    just_old_enough = date(today.year - 18, today.month, day).isoformat()
    assert "date_of_birth" in EmployeeForm(data=payload(department, date_of_birth=too_young)).errors
    assert "date_of_birth" not in EmployeeForm(data=payload(department, date_of_birth=just_old_enough)).errors


def test_form_rejects_duplicate_email_in_any_case(department, make_employee):
    make_employee(email="dup@example.com")
    assert "email" in EmployeeForm(data=payload(department, email="DUP@Example.com")).errors


def test_form_requires_an_exit_date_for_leavers(department):
    form = EmployeeForm(data=payload(department, status="inactive"))
    assert "date_of_exit" in form.errors


def test_form_manager_and_login_choices(department, make_employee, make_person, make_user):
    employee = make_employee()
    form = EmployeeForm(data=payload(department, email=employee.email, manager=employee.pk), instance=employee)
    assert "manager" in form.errors  # nobody reports to themselves

    linked_user, _ = make_person()
    assert "user" in EmployeeForm(data=payload(department, user=linked_user.pk)).errors
    free_user = make_user()
    form = EmployeeForm(data=payload(department, user=free_user.pk))
    assert form.is_valid(), form.errors


# ------------------------------------------------------------------ views
def test_hr_can_create_an_employee(client_for, make_user, department):
    hr = make_user(Role.HR)
    client = client_for(hr)
    assert client.get(reverse("employees:create")).status_code == 200

    response = client.post(reverse("employees:create"), payload(department))
    employee = Employee.objects.get()
    assert response.status_code == 302 and response.url == employee.get_absolute_url()
    assert employee.employee_id == "EMP0001"
    assert employee.created_by == hr and employee.updated_by == hr


def test_invalid_create_shows_errors_and_saves_nothing(client_for, make_user, department):
    response = client_for(make_user(Role.HR)).post(reverse("employees:create"), payload(department, first_name=""))
    assert response.status_code == 200
    assert "first_name" in response.context["form"].errors
    assert Employee.objects.count() == 0


def test_hr_can_edit_an_employee(client_for, make_user, make_employee):
    hr = make_user(Role.HR)
    employee = make_employee(email="asha.rao@example.com")
    response = client_for(hr).post(
        reverse("employees:update", args=[employee.pk]),
        payload(employee.department, designation="Lead"),
    )
    assert response.status_code == 302
    employee.refresh_from_db()
    assert employee.designation == "Lead" and employee.updated_by == hr


def test_detail_pages_are_scoped(client_for, org, make_user):
    plain = client_for(org.plain_user)
    assert plain.get(org.plain.get_absolute_url()).status_code == 200
    assert plain.get(org.outsider.get_absolute_url()).status_code == 404

    manager = client_for(org.manager_user)
    assert manager.get(org.report.get_absolute_url()).status_code == 200
    assert manager.get(org.outsider.get_absolute_url()).status_code == 404

    assert client_for(make_user(Role.HR)).get(org.outsider.get_absolute_url()).status_code == 200


def test_salary_is_shown_to_hr_and_the_employee_only(client_for, org, make_user):
    org.report.basic_salary = Decimal("54321.50")
    org.report.save()
    org.plain.basic_salary = Decimal("43210.00")
    org.plain.save()

    assertContains(client_for(make_user(Role.HR)).get(org.report.get_absolute_url()), "₹54,321.50")
    assertContains(client_for(org.plain_user).get(org.plain.get_absolute_url()), "₹43,210.00")
    response = client_for(org.manager_user).get(org.report.get_absolute_url())
    assert response.status_code == 200 and response.context["can_view_salary"] is False
    assertNotContains(response, "54,321.50")


def test_my_profile_shortcut(client_for, make_person, make_user):
    user, employee = make_person()
    assert client_for(user).get(reverse("employees:me")).url == employee.get_absolute_url()
    assert client_for(make_user()).get(reverse("employees:me")).url == reverse("accounts:profile")


def test_list_search_and_filters(client_for, make_user, make_employee, make_department):
    ops = make_department("Operations", "OPS")
    asha = make_employee(first_name="Asha", last_name="Rao")
    vikram = make_employee(first_name="Vikram", last_name="Singh", department=ops,
                           status=Status.INACTIVE, date_of_exit=date(2025, 1, 1))
    client = client_for(make_user(Role.HR))

    def found(**params):
        return {e.pk for e in client.get(reverse("employees:list"), params).context["employees"]}

    assert found() == {asha.pk, vikram.pk}
    assert found(q="asha rao") == {asha.pk}
    assert found(q=vikram.employee_id) == {vikram.pk}
    assert found(department=ops.pk) == {vikram.pk}
    assert found(status="inactive") == {vikram.pk}


def test_list_is_paginated_and_scoped(client_for, make_user, make_employee, org):
    for _ in range(11):
        make_employee()  # 5 from org + 11 = 16
    hr = client_for(make_user(Role.HR))
    assert len(hr.get(reverse("employees:list")).context["employees"]) == 15
    assert len(hr.get(reverse("employees:list"), {"page": 2}).context["employees"]) == 1

    seen = {e.pk for e in client_for(org.manager_user).get(reverse("employees:list")).context["employees"]}
    assert org.outsider.pk not in seen and org.report.pk in seen


def test_export_follows_filters_and_role(client_for, org, make_user, csv_rows):
    hr_rows = csv_rows(client_for(make_user(Role.HR)).get(reverse("employees:export"), {"q": org.report.employee_id}))
    assert [row[0] for row in hr_rows[1:]] == [org.report.employee_id]
    assert "Basic salary (monthly)" in hr_rows[0]

    manager_response = client_for(org.manager_user).get(reverse("employees:export"))
    assert "Basic salary (monthly)" not in csv_rows(manager_response)[0]
    assert client_for(org.plain_user).get(reverse("employees:export")).status_code == 403


def test_deactivate_view(client_for, make_user, make_person, messages_of):
    hr_user, hr_employee = make_person(Role.HR)
    user, employee = make_person()
    client = client_for(hr_user)
    url = reverse("employees:deactivate", args=[employee.pk])

    assert client.get(url).status_code == 405
    assert client_for(user).post(url).status_code == 403

    response = client.post(url, {"date_of_exit": "2025-05-31", "terminate": "on"})
    assert response.status_code == 302
    employee.refresh_from_db()
    user.refresh_from_db()
    assert (employee.status, user.is_active) == (Status.TERMINATED, False)

    own = client.post(reverse("employees:deactivate", args=[hr_employee.pk]))
    hr_employee.refresh_from_db()
    assert hr_employee.status == Status.ACTIVE
    assert "cannot deactivate your own record" in " ".join(messages_of(own))


def test_deactivate_rejects_a_date_before_joining(client_for, make_user, make_employee):
    employee = make_employee(date_of_joining=date(2024, 1, 1))
    client_for(make_user(Role.HR)).post(
        reverse("employees:deactivate", args=[employee.pk]), {"date_of_exit": "2023-01-01"})
    employee.refresh_from_db()
    assert employee.status == Status.ACTIVE


def test_only_admins_can_delete_and_history_blocks_it(client_for, make_user, make_employee):
    clean, with_history = make_employee(), make_employee()
    Attendance.objects.create(employee=with_history, date=date(2025, 9, 8), check_in="09:00")
    admin = client_for(make_user(Role.ADMIN))

    assert client_for(make_user(Role.HR)).post(reverse("employees:delete", args=[clean.pk])).status_code == 403
    assert admin.get(reverse("employees:delete", args=[with_history.pk])).status_code == 200

    blocked = admin.post(reverse("employees:delete", args=[with_history.pk]))
    assert blocked.url == with_history.get_absolute_url()
    assert Employee.objects.filter(pk=with_history.pk).exists()

    done = admin.post(reverse("employees:delete", args=[clean.pk]))
    assert done.url == reverse("employees:list")
    assert not Employee.objects.filter(pk=clean.pk).exists()


def test_employee_admin(admin_client, make_employee):
    employee = make_employee()
    assert admin_client.get(reverse("admin:employees_employee_changelist")).status_code == 200
    assert admin_client.get(reverse("admin:employees_employee_change", args=[employee.pk])).status_code == 200
    admin_client.post(reverse("admin:employees_employee_changelist"), {
        "action": "deactivate_employees", "_selected_action": [employee.pk], "index": 0})
    employee.refresh_from_db()
    assert employee.status == Status.INACTIVE