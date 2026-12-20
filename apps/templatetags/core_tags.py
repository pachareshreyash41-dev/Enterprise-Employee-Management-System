from django import template

from apps.core.utils import format_inr

register = template.Library()

BADGE_CLASSES = {
    "present": "success",
    "approved": "success",
    "paid": "success",
    "active": "success",
    "absent": "danger",
    "rejected": "danger",
    "inactive": "danger",
    "pending": "warning",
    "late": "warning",
    "half_day": "warning",
    "on_leave": "info",
    "draft": "secondary",
}


@register.filter
def inr(value):
    """{{ salary|inr }} -> ₹12,34,567.00"""
    return format_inr(value)


@register.filter
def status_badge(status):
    """{{ leave.status|status_badge }} -> Bootstrap colour name"""
    return BADGE_CLASSES.get(str(status).lower(), "secondary")


@register.filter
def has_role(user, roles):
    """{% if request.user|has_role:"admin,hr" %}"""
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    allowed = [r.strip() for r in roles.split(",")]
    return getattr(user, "role", None) in allowed


@register.simple_tag(takes_context=True)
def url_replace(context, **kwargs):
    """Keep current filters while changing one param: ?{% url_replace page=3 %}"""
    query = context["request"].GET.copy()
    for key, value in kwargs.items():
        query[key] = value
    return query.urlencode()


@register.simple_tag(takes_context=True)
def nav_active(context, *app_names):
    """<li class="{% nav_active 'employees' %}"> -> 'active' on that app's pages"""
    match = getattr(context["request"], "resolver_match", None)
    if match and match.app_name in app_names:
        return "active"
    return ""