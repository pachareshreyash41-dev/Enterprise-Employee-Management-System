from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import include, path
from django.views.generic import TemplateView

from apps.accounts.views import CustomLoginView

admin.site.site_header = "Enterprise Employee Management System"
admin.site.site_title = "EEMS Admin"
admin.site.index_title = "Administration"


class DashboardView(LoginRequiredMixin, TemplateView):
    """Temporary home view. Move it to apps/core/views.py later."""
    template_name = "dashboard.html"


urlpatterns = [
    path("admin/", admin.site.urls),
    path("", DashboardView.as_view(), name="dashboard"),

    # Our login view must come before django.contrib.auth.urls, which has its own "login"
    path("accounts/login/", CustomLoginView.as_view(), name="login"),
    # Built-in logout and password reset views (templates in templates/registration/)
    path("accounts/", include("django.contrib.auth.urls")),
    path("accounts/", include("apps.accounts.urls")),

    path("employees/", include("apps.employees.urls")),
    path("departments/", include("apps.departments.urls")),
    path("attendance/", include("apps.attendance.urls")),
    path("leaves/", include("apps.leaves.urls")),
    path("payroll/", include("apps.payroll.urls")),
    path("reports/", include("apps.reports.urls")),
]

# Serve uploaded files (employee photos) during development only
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)