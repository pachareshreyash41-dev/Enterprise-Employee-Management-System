import logging

from django.contrib.auth.signals import (
    user_logged_in,
    user_logged_out,
    user_login_failed,
)
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from apps.core.models import Role

from .models import User

logger = logging.getLogger(__name__)


def _client_ip(request):
    if request is None:
        return "unknown"
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


@receiver(pre_save, sender=User)
def superusers_are_admins(sender, instance, **kwargs):
    """A superuser always carries the Administrator role."""
    if instance.is_superuser and instance.role != Role.ADMIN:
        instance.role = Role.ADMIN


@receiver(post_save, sender=User)
def log_user_created(sender, instance, created, **kwargs):
    if created:
        logger.info("User created: %s (role=%s)", instance.username, instance.role)
        # TODO: once the employees app exists, create or link an Employee record here


@receiver(user_logged_in)
def log_login(sender, request, user, **kwargs):
    logger.info("Login: %s from %s", user.username, _client_ip(request))


@receiver(user_logged_out)
def log_logout(sender, request, user, **kwargs):
    if user:
        logger.info("Logout: %s from %s", user.username, _client_ip(request))


@receiver(user_login_failed)
def log_failed_login(sender, credentials, request=None, **kwargs):
    # Only the username is logged, never the password
    logger.warning(
        "Failed login for '%s' from %s",
        credentials.get("username", "unknown"),
        _client_ip(request),
    )