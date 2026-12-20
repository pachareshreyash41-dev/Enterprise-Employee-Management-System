"""
Role checks for function-based views, services and templates.
Class-based views use the mixins in apps/core/mixins.py.
"""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

from apps.core.models import Role

ADMIN_ROLES = (Role.ADMIN,)
HR_ROLES = (Role.ADMIN, Role.HR)
MANAGER_ROLES = (Role.ADMIN, Role.HR, Role.MANAGER)


def has_role(user, *roles):
    """True if the user is authenticated and a superuser or has one of the roles."""
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    return getattr(user, "role", None) in roles


# ---------------------------------------------------------------------------
# What each role may do. Change a rule here and it changes everywhere.
# ---------------------------------------------------------------------------
def can_manage_users(user):
    return has_role(user, *ADMIN_ROLES)


def can_manage_employees(user):
    return has_role(user, *HR_ROLES)


def can_manage_departments(user):
    return has_role(user, *HR_ROLES)


def can_manage_payroll(user):
    return has_role(user, *HR_ROLES)


def can_view_team(user):
    return has_role(user, *MANAGER_ROLES)


def can_approve_leaves(user):
    return has_role(user, *MANAGER_ROLES)


def can_view_reports(user):
    return has_role(user, *MANAGER_ROLES)


def can_access_user_data(user, target_user):
    """Own data always; anyone else's only for HR/Admin (e.g. payslips)."""
    if not getattr(user, "is_authenticated", False):
        return False
    return user.pk == target_user.pk or has_role(user, *HR_ROLES)


# ---------------------------------------------------------------------------
# Decorators for function-based views
# ---------------------------------------------------------------------------
def role_required(*roles):
    """
    @role_required(Role.ADMIN, Role.HR)
    def my_view(request): ...

    Anonymous users go to the login page; logged-in users without access get a 403.
    """
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            user = request.user
            if not user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not has_role(user, *roles):
                raise PermissionDenied
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


admin_required = role_required(*ADMIN_ROLES)
hr_required = role_required(*HR_ROLES)
manager_required = role_required(*MANAGER_ROLES)