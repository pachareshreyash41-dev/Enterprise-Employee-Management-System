from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Count, Q
from django.urls import reverse

from apps.core.models import AuditModel

code_validator = RegexValidator(r"^[A-Za-z0-9]{2,10}$", "Use 2-10 letters or digits, no spaces.")


class DepartmentQuerySet(models.QuerySet):
    def with_counts(self):
        """Adds .active_count and .total_count (total includes inactive/terminated)."""
        # Imported here because employees.models points back at this app
        from apps.employees.models import Employee

        return self.annotate(
            active_count=Count(
                "employees", filter=Q(employees__status__in=Employee.ACTIVE_STATUSES)
            ),
            total_count=Count("employees"),
        ).order_by("name")


class Department(AuditModel):
    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(
        max_length=10,
        unique=True,
        validators=[code_validator],
        help_text="Short unique code, e.g. ENG, HR, FIN. Saved in capitals.",
    )
    description = models.TextField(blank=True)
    head = models.ForeignKey(
        "employees.Employee",  # string reference avoids a circular import
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="headed_departments",
        verbose_name="department head",
    )

    objects = DepartmentQuerySet.as_manager()

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("departments:detail", args=[self.pk])

    def clean(self):
        super().clean()
        if self.head_id and not self.head.is_active:
            raise ValidationError({"head": "The department head must be an active employee."})

    def save(self, *args, **kwargs):
        self.name = " ".join(self.name.split())
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)