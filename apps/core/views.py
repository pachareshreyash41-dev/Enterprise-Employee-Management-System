from datetime import date

from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import TemplateView

from apps.attendance import services as attendance_services
from apps.employees import services as employee_services
from apps.leaves import services as leave_services
from apps.reports.services import get_dashboard_summary

from .mixins import PageTitleMixin


class DashboardView(LoginRequiredMixin, PageTitleMixin, TemplateView):
    template_name = "dashboard.html"
    page_title = "Dashboard"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user

        employee = employee_services.get_employee_for_user(user)
        summary = get_dashboard_summary(user)
        payroll = summary.get("payroll")

        context.update(
            summary=summary,
            my_employee=employee,
            punch=attendance_services.get_punch_state(employee),
            balances=leave_services.get_balances(employee) if employee else [],
            payroll_period=date(payroll["year"], payroll["month"], 1) if payroll else None,
        )
        return context