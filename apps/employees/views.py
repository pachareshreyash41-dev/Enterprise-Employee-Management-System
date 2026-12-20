from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.files.storage import default_storage
from django.db.models import ProtectedError, RestrictedError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic import CreateView, DeleteView, DetailView, UpdateView
from django_filters.views import FilterView

from apps.accounts.permissions import can_manage_employees
from apps.core.mixins import (
    AdminRequiredMixin,
    AuditFormMixin,
    HRRequiredMixin,
    ManagerRequiredMixin,
    PageTitleMixin,
)

from . import services
from .filters import EmployeeFilter
from .forms import DeactivateEmployeeForm, EmployeeForm
from .models import Employee


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------
class EmployeeListView(ManagerRequiredMixin, PageTitleMixin, FilterView):
    filterset_class = EmployeeFilter
    template_name = "employees/employee_list.html"
    context_object_name = "employees"
    paginate_by = 15
    page_title = "Employees"

    def get_queryset(self):
        return services.employees_visible_to(self.request.user)


class EmployeeDetailView(LoginRequiredMixin, PageTitleMixin, DetailView):
    template_name = "employees/employee_detail.html"
    context_object_name = "employee"

    def get_queryset(self):
        # Anyone outside the user's scope gets a 404, so existence is not leaked
        return services.employees_visible_to(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        employee = self.object
        user = self.request.user
        is_own = employee.user_id == user.pk
        context.update(
            page_title=employee.full_name,
            is_own_profile=is_own,
            can_edit=can_manage_employees(user),
            can_delete=user.is_admin,
            can_view_salary=can_manage_employees(user) or is_own,
            direct_reports=employee.direct_reports.active().select_related("department"),
        )
        return context


class MyProfileView(LoginRequiredMixin, View):
    """Shortcut for the navbar: /employees/me/"""

    def get(self, request):
        employee = services.get_employee_for_user(request.user)
        if employee is None:
            messages.info(
                request,
                "No employee record is linked to your account yet. Please contact HR.",
            )
            return redirect("accounts:profile")
        return redirect(employee)


class EmployeeExportView(ManagerRequiredMixin, View):
    """CSV of whatever the list page is currently showing (filters included)."""

    def get(self, request):
        visible = services.employees_visible_to(request.user)
        employees = EmployeeFilter(request.GET, queryset=visible, request=request).qs

        filename = f"employees_{timezone.localdate():%Y%m%d}.csv"
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response.write("\ufeff")  # BOM so Excel opens it as UTF-8
        services.write_employee_csv(
            employees, response, include_sensitive=can_manage_employees(request.user)
        )
        return response


# ---------------------------------------------------------------------------
# Create / update
# ---------------------------------------------------------------------------
class EmployeeFormMixin(HRRequiredMixin, AuditFormMixin, PageTitleMixin):
    model = Employee
    form_class = EmployeeForm
    template_name = "employees/employee_form.html"
    success_verb = "saved"

    def form_valid(self, form):
        response = super().form_valid(form)  # saves the employee, sets self.object
        services.sync_user_access(self.object)  # login follows employment status
        messages.success(
            self.request,
            f"Employee {self.object.full_name} ({self.object.employee_id}) was {self.success_verb}.",
        )
        return response


class EmployeeCreateView(EmployeeFormMixin, CreateView):
    page_title = "Add Employee"
    success_verb = "created"


class EmployeeUpdateView(EmployeeFormMixin, UpdateView):
    queryset = Employee.objects.with_related()
    context_object_name = "employee"
    page_title = "Edit Employee"
    success_verb = "updated"


# ---------------------------------------------------------------------------
# Deactivate / delete
# ---------------------------------------------------------------------------
class EmployeeDeactivateView(HRRequiredMixin, View):
    """POST only. Keeps all history; the employee simply stops being active."""

    http_method_names = ["post"]

    def post(self, request, pk):
        employee = get_object_or_404(Employee.objects.select_related("user"), pk=pk)
        form = DeactivateEmployeeForm(request.POST)

        if employee.user_id == request.user.pk:
            messages.error(request, "You cannot deactivate your own record.")
        elif employee.status in Employee.EXIT_STATUSES:
            messages.info(request, f"{employee.full_name} is already {employee.get_status_display().lower()}.")
        elif not form.is_valid():
            problems = "; ".join(e for errs in form.errors.values() for e in errs)
            messages.error(request, f"Could not deactivate: {problems}")
        else:
            try:
                services.deactivate_employee(
                    employee,
                    exit_date=form.cleaned_data["date_of_exit"],
                    terminated=form.cleaned_data["terminate"],
                    updated_by=request.user,
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"{employee.full_name} was marked {employee.get_status_display().lower()}.")
        return redirect(employee)


class EmployeeDeleteView(AdminRequiredMixin, PageTitleMixin, DeleteView):
    """Permanent delete, Admin only. HR should use deactivate instead."""

    queryset = Employee.objects.with_related()
    template_name = "employees/employee_confirm_delete.html"
    context_object_name = "employee"
    success_url = reverse_lazy("employees:list")
    page_title = "Delete Employee"

    def form_valid(self, form):
        employee = self.object
        name, photo_name = employee.full_name, employee.photo.name
        try:
            response = super().form_valid(form)
        except (ProtectedError, RestrictedError):
            messages.error(
                self.request,
                f"{name} has linked records (attendance, leave or payroll) and cannot be "
                "deleted. Deactivate the employee instead.",
            )
            return redirect(employee)

        if photo_name:
            default_storage.delete(photo_name)
        messages.success(self.request, f"Employee {name} was deleted.")
        return response