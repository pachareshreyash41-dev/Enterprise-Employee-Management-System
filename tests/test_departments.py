"""Department model, form and views."""
from datetime import date

import pytest
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.urls import reverse

from apps.core.models import Role
from apps.departments.forms import DepartmentForm
from apps.departments.models import Department
from apps.employees import services as employee_services

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
class TestDepartmentModel:
    def test_code_is_capitalised_and_name_is_tidied(self):
        department = Department.objects.create(name="  Human   Resources ", code="hr")
        assert (department.name, department.code) == ("Human Resources", "HR")
        assert str(department) == "Human Resources"

    def test_counts_split_active_from_total(self, make_employee, department):
        make_employee()
        make_employee()
        make_employee(status="on_leave")
        make_employee(status="inactive", date_of_exit=date(2026, 1, 1))
        counted = Department.objects.with_counts().get(pk=department.pk)
        assert counted.active_count == 3  # active + on leave
        assert counted.total_count == 4

    def test_the_head_must_be_an_active_employee(self, make_employee, department):
        gone = make_employee(status="inactive", date_of_exit=date(2026, 1, 1))
        department.head = gone
        with pytest.raises(ValidationError) as error:
            department.clean()
        assert "head" in error.value.message_dict

        department.head = make_employee()
        department.clean()  # no error

    def test_a_department_with_employees_cannot_be_deleted(self, make_employee, department):
        make_employee()
        with pytest.raises(ProtectedError):
            department.delete()

    def test_deleting_the_head_leaves_the_post_empty(self, make_employee, department):
        head = make_employee()
        department.head = head
        department.save()
        head.delete()
        department.refresh_from_db()
        assert department.head is None

    def test_deactivating_the_head_clears_the_post(self, make_employee, department):
        """Needs the `employee.headed_departments.update(head=None)` line in deactivate_employee()."""
        head = make_employee()
        department.head = head
        department.save()
        employee_services.deactivate_employee(head)
        department.refresh_from_db()
        assert department.head is None


# ---------------------------------------------------------------------------
# Form
# ---------------------------------------------------------------------------
class TestDepartmentForm:
    def test_valid_form_uppercases_the_code(self):
        form = DepartmentForm(data={"name": "Operations", "code": "ops", "description": "", "head": ""})
        assert form.is_valid(), form.errors
        assert form.cleaned_data["code"] == "OPS"

    def test_name_is_unique_ignoring_case(self, make_department):
        make_department(name="Finance", code="FIN")
        form = DepartmentForm(data={"name": "finance", "code": "FN2", "description": "", "head": ""})
        assert not form.is_valid()
        assert "name" in form.errors

    def test_code_is_unique_after_uppercasing(self, make_department):
        make_department(name="Finance", code="FIN")
        form = DepartmentForm(data={"name": "Funds", "code": "fin", "description": "", "head": ""})
        assert not form.is_valid()
        assert "code" in form.errors

    def test_head_choices_are_active_employees_plus_the_current_head(
        self, make_employee, department
    ):
        active = make_employee()
        on_leave = make_employee(status="on_leave")
        gone = make_employee(status="inactive", date_of_exit=date(2026, 1, 1))

        choices = set(DepartmentForm().fields["head"].queryset)
        assert {active, on_leave} <= choices
        assert gone not in choices

        department.head = active
        department.save()
        active.status = "inactive"
        active.date_of_exit = date(2026, 12, 1)
        active.save()
        # the saved head stays selectable so the edit form can still show it
        assert active in set(DepartmentForm(instance=department).fields["head"].queryset)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
class TestDepartmentList:
    def test_employees_are_forbidden(self, client_for, worker_user):
        assert client_for(worker_user).get(reverse("departments:list")).status_code == 403

    def test_search_by_name_code_or_head(self, client_for, manager_user, make_department, make_employee):
        head = make_employee(first_name="Asha")
        make_department(name="Sales", code="SAL", head=head)
        make_department(name="Finance", code="FIN")
        client = client_for(manager_user)

        def names(**params):
            response = client.get(reverse("departments:list"), params)
            assert response.status_code == 200
            return {d.name for d in response.context["departments"]}

        assert names(q="sal") == {"Sales"}
        assert names(q="asha") == {"Sales"}
        assert names(q="finance") == {"Finance"}
        assert {"Sales", "Finance"} <= names()

    def test_only_hr_gets_the_manage_buttons(self, client_for, manager_user, hr_user):
        assert client_for(manager_user).get(reverse("departments:list")).context["can_manage"] is False
        assert client_for(hr_user).get(reverse("departments:list")).context["can_manage"] is True


class TestDepartmentDetail:
    def test_inactive_employees_are_listed_on_request(
        self, client_for, hr_user, make_employee, department
    ):
        make_employee(first_name="Active")
        make_employee(first_name="Retired", status="inactive", date_of_exit=date(2026, 1, 1))
        url = reverse("departments:detail", args=[department.pk])

        default = client_for(hr_user).get(url)
        assert "Retired" not in {e.first_name for e in default.context["employees"]}

        everyone = client_for(hr_user).get(url, {"all": "1"})
        assert everyone.context["show_all"] is True
        assert {"Active", "Retired"} <= {e.first_name for e in everyone.context["employees"]}

    def test_only_an_empty_department_can_be_deleted(
        self, client_for, hr_user, make_department, make_employee
    ):
        empty = make_department(name="Empty", code="EMP")
        busy = make_department(name="Busy", code="BSY")
        make_employee(department=busy)
        client = client_for(hr_user)
        assert client.get(reverse("departments:detail", args=[empty.pk])).context["can_delete"] is True
        assert client.get(reverse("departments:detail", args=[busy.pk])).context["can_delete"] is False

    def test_a_manager_sees_counts_for_everyone_but_only_their_own_scope(
        self, client_for, make_account, make_employee, make_department
    ):
        sales = make_department(name="Sales", code="SAL")
        manager, _ = make_account("boss", Role.MANAGER)  # works in Engineering
        make_employee(department=sales)
        response = client_for(manager).get(reverse("departments:detail", args=[sales.pk]))
        assert response.status_code == 200
        assert list(response.context["employees"]) == []
        assert response.context["department"].total_count == 1
        assert response.context["can_edit"] is False


class TestDepartmentCreateAndUpdate:
    def test_hr_creates_a_department(self, client_for, hr_user):
        response = client_for(hr_user).post(
            reverse("departments:create"),
            {"name": "Operations", "code": "ops", "description": "Runs things", "head": ""},
        )
        department = Department.objects.get(name="Operations")
        assert response.status_code == 302
        assert response.url == department.get_absolute_url()
        assert department.code == "OPS"
        assert department.created_by == hr_user

    def test_duplicate_is_redisplayed_with_errors(self, client_for, hr_user, make_department):
        make_department(name="Finance", code="FIN")
        response = client_for(hr_user).post(
            reverse("departments:create"),
            {"name": "FINANCE", "code": "FN2", "description": "", "head": ""},
        )
        assert response.status_code == 200
        assert "name" in response.context["form"].errors
        assert not Department.objects.filter(code="FN2").exists()

    @pytest.mark.parametrize("fixture_name", ["worker_user", "manager_user"])
    def test_only_hr_may_create(self, request, client_for, fixture_name):
        user = request.getfixturevalue(fixture_name)
        response = client_for(user).post(
            reverse("departments:create"),
            {"name": "Nope", "code": "NO", "description": "", "head": ""},
        )
        assert response.status_code == 403

    def test_hr_assigns_a_head(self, client_for, hr_user, department, make_employee):
        head = make_employee()
        response = client_for(hr_user).post(
            reverse("departments:update", args=[department.pk]),
            {"name": department.name, "code": department.code, "description": "", "head": head.pk},
        )
        assert response.status_code == 302
        department.refresh_from_db()
        assert department.head == head
        assert department.updated_by == hr_user

    def test_an_inactive_employee_cannot_become_head(
        self, client_for, hr_user, department, make_employee
    ):
        gone = make_employee(status="inactive", date_of_exit=date(2026, 1, 1))
        response = client_for(hr_user).post(
            reverse("departments:update", args=[department.pk]),
            {"name": department.name, "code": department.code, "description": "", "head": gone.pk},
        )
        assert response.status_code == 200
        assert "head" in response.context["form"].errors


class TestDepartmentDelete:
    def test_an_empty_department_is_deleted(self, client_for, hr_user, make_department, flash):
        department = make_department(name="Temp", code="TMP")
        response = client_for(hr_user).post(reverse("departments:delete", args=[department.pk]))
        assert response.status_code == 302
        assert response.url == reverse("departments:list")
        assert not Department.objects.filter(pk=department.pk).exists()
        assert any("was deleted" in message for message in flash(response))

    def test_a_department_with_employees_is_kept(
        self, client_for, hr_user, make_employee, department, flash
    ):
        make_employee(status="inactive", date_of_exit=date(2026, 1, 1))  # even inactive ones count
        response = client_for(hr_user).post(reverse("departments:delete", args=[department.pk]))
        assert response.status_code == 302
        assert response.url == department.get_absolute_url()
        assert Department.objects.filter(pk=department.pk).exists()
        assert any("still has employees" in message for message in flash(response))

    def test_the_confirmation_page_explains_why(self, client_for, hr_user, make_employee, department):
        make_employee()
        response = client_for(hr_user).get(reverse("departments:delete", args=[department.pk]))
        assert response.status_code == 200
        assert b"cannot be deleted" in response.content

    def test_managers_cannot_delete(self, client_for, manager_user, make_department):
        department = make_department(name="Temp", code="TMP")
        response = client_for(manager_user).post(reverse("departments:delete", args=[department.pk]))
        assert response.status_code == 403
        assert Department.objects.filter(pk=department.pk).exists()