from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.core.mixins import ManagerRequiredMixin, PageTitleMixin

from . import exporters, services


def _query(filters, **extra):
    """Query string that keeps the current month and department."""
    params = {"month": f"{filters.month_start:%Y-%m}", **extra}
    if filters.department:
        params["department"] = filters.department.pk
    return urlencode(params)


class ReportsDashboardView(ManagerRequiredMixin, PageTitleMixin, TemplateView):
    """One page, one report at a time: ?report=headcount|attendance|leaves|payroll"""

    template_name = "reports/reports_dashboard.html"
    page_title = "Reports"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user

        filters, warnings = services.parse_filters(self.request.GET, user)
        for text in warnings:
            messages.warning(self.request, text)

        tabs = services.available_reports(user)
        keys = [key for key, _ in tabs]
        active = self.request.GET.get("report", "")
        if active not in keys:
            active = keys[0]

        report = services.get_report(active, user, filters)
        dashboard_url = reverse("reports:dashboard")
        export_url = reverse("reports:export")

        context.update(
            filters=filters,
            month_value=f"{filters.month_start:%Y-%m}",
            max_month=f"{timezone.localdate():%Y-%m}",
            departments=services.departments_in_scope(user),
            active_report=active,
            report=report,
            charts=services.get_chart_data(active, report),
            report_tabs=[
                {
                    "key": key,
                    "label": label,
                    "active": key == active,
                    "url": f"{dashboard_url}?{_query(filters, report=key)}",
                }
                for key, label in tabs
            ],
            export_links=[
                {
                    "format": fmt,
                    "label": label,
                    "url": f"{export_url}?{_query(filters, report=active, format=fmt)}",
                }
                for fmt, label in exporters.FORMAT_CHOICES
            ],
        )
        return context


class ReportExportView(ManagerRequiredMixin, View):
    """CSV, Excel or PDF of the report currently on screen (same month and department)."""

    def get(self, request):
        report = request.GET.get("report", "")
        fmt = request.GET.get("format", "csv")

        if report not in services.REPORTS:
            raise Http404("Unknown report.")
        if fmt not in exporters.EXPORT_FORMATS:
            raise Http404("Unknown export format.")

        # The service raises PermissionDenied (403) for a report the user may not open
        filters, _ = services.parse_filters(request.GET, request.user)
        table = services.get_export_table(report, request.user, filters)
        return exporters.export_response(table, fmt)