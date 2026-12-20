from django.contrib.auth.mixins import AccessMixin

from .models import Role


class RoleRequiredMixin(AccessMixin):
    """
    Restrict a view to the roles listed in `allowed_roles`.
    Superusers always pass. Anonymous users are sent to login;
    logged-in users without access get a 403 page.
    """
    allowed_roles = ()

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return self.handle_no_permission()
        if not (user.is_superuser or getattr(user, "role", None) in self.allowed_roles):
            return self.handle_no_permission()
        return super().dispatch(request, *args, **kwargs)


class AdminRequiredMixin(RoleRequiredMixin):
    allowed_roles = (Role.ADMIN,)


class HRRequiredMixin(RoleRequiredMixin):
    allowed_roles = (Role.ADMIN, Role.HR)


class ManagerRequiredMixin(RoleRequiredMixin):
    allowed_roles = (Role.ADMIN, Role.HR, Role.MANAGER)


class PageTitleMixin:
    """Set `page_title = "Employees"` on a view to get {{ page_title }} in the template."""
    page_title = ""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = self.page_title
        return context


class AuditFormMixin:
    """For Create/UpdateViews whose model inherits AuditModel."""

    def form_valid(self, form):
        obj = form.instance
        if not obj.pk:
            obj.created_by = self.request.user
        obj.updated_by = self.request.user
        return super().form_valid(form)