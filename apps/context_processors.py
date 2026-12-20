from django.utils import timezone

from .models import Role


def global_context(request):
    """Variables available in every template."""
    user = request.user
    role = getattr(user, "role", None) if user.is_authenticated else None

    return {
        "SITE_NAME": "Enterprise Employee Management System",
        "SITE_SHORT_NAME": "EEMS",
        "CURRENT_YEAR": timezone.localdate().year,
        "user_role": role,
        "is_admin": user.is_authenticated and (user.is_superuser or role == Role.ADMIN),
        "is_hr": user.is_authenticated and (user.is_superuser or role in (Role.ADMIN, Role.HR)),
        "is_manager": user.is_authenticated
        and (user.is_superuser or role in (Role.ADMIN, Role.HR, Role.MANAGER)),
    }