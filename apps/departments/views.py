from django.contrib import messages
from django.db.models import ProtectedError, Q, RestrictedError
from django.shortcuts import redirect
from django.urls import reverse_lazy
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    UpdateView,
)

from apps.accounts.permissions import can_manage_departments
from apps.core.mixins import (
    AuditFormMixin,
    HRRequiredMixin,
    ManagerRequiredMixin,
    PageTitleMixin,
)
from apps.employees import services as employee_services

from .forms import DepartmentForm
from .models import Department


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------
class DepartmentListView(ManagerRequiredMixin, PageTitleMixin, ListView):
    template_name = "departments/department_list.html"
    context_object_name = "departments"
    paginate_by = 20
    page_title = "Departments"

    def get_queryset(self):
        queryset = Department.objects.select_related("head").with_counts()
        term = self.request.GET.get("q", "").strip()
        if term:
            queryset = queryset.filter(
                Q(name__icontains=term)
                | Q(code__icontains=term)
                | Q(head__first_name__icontains=term)
                | Q(head__last_name__icontains=term)
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            q=self.request.GET.get("q", "").strip(),
            can_manage=can_manage_departments(self.request.user),
        )
        return context


class DepartmentDetailView(ManagerRequiredMixin, PageTitleMixin, DetailView):
    template_name = "departments/department_detail.html"
    context_object_name = "department"

    def get_queryset(self):
        return Department.objects.select_related("head").with_counts()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        department = self.object
        user = self.request.user
        show_all = self.request.GET.get("all") == "1"

        # Only employees this user is allowed to see (a manager sees their own scope)
        employees = employee_services.employees_visible_to(user).filter(department=department)
        if not show_all:
            employees = employees.active()

        can_manage = can_manage_departments(user)
        context.update(
            page_title=department.name,
            employees=employees.order_by("first_name", "last_name"),
            show_all=show_all,
            can_edit=can_manage,
            can_delete=can_manage and department.total_count == 0,
        )
        return context


# ---------------------------------------------------------------------------
# Create / update
# ---------------------------------------------------------------------------
class DepartmentFormMixin(HRRequiredMixin, AuditFormMixin, PageTitleMixin):
    model = Department
    form_class = DepartmentForm
    template_name = "departments/department_form.html"
    success_verb = "saved"

    def form_valid(self, form):
        response = super().form_valid(form)  # saves and sets self.object
        messages.success(
            self.request, f"Department {self.object.name} was {self.success_verb}."
        )
        return response  # redirects to Department.get_absolute_url()


class DepartmentCreateView(DepartmentFormMixin, CreateView):
    page_title = "Add Department"
    success_verb = "created"


class DepartmentUpdateView(DepartmentFormMixin, UpdateView):
    queryset = Department.objects.select_related("head")
    context_object_name = "department"
    page_title = "Edit Department"
    success_verb = "updated"


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------
class DepartmentDeleteView(HRRequiredMixin, PageTitleMixin, DeleteView):
    """Only empty departments can be deleted; employees (even inactive) block it."""

    template_name = "departments/department_confirm_delete.html"
    context_object_name = "department"
    success_url = reverse_lazy("departments:list")
    page_title = "Delete Department"

    def get_queryset(self):
        return Department.objects.select_related("head").with_counts()

    def form_valid(self, form):
        department = self.object
        name = department.name
        try:
            response = super().form_valid(form)
        except (ProtectedError, RestrictedError):
            messages.error(
                self.request,
                f"{name} still has employees (including inactive ones). "
                "Move them to another department first.",
            )
            return redirect(department)

        messages.success(self.request, f"Department {name} was deleted.")
        return response