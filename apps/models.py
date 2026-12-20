from django.conf import settings
from django.db import models


class Role(models.TextChoices):
    """Single source of truth for user roles. Import this in accounts.User."""
    ADMIN = "admin", "Administrator"
    HR = "hr", "HR Manager"
    MANAGER = "manager", "Department Manager"
    EMPLOYEE = "employee", "Employee"


class TimeStampedModel(models.Model):
    """Adds created_at / updated_at to any model that inherits it."""
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class AuditModel(TimeStampedModel):
    """TimeStampedModel plus who created / last changed the record."""
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        abstract = True