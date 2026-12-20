from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

from apps.core.models import AuditModel
from apps.core.utils import count_working_days

MAX_BACKDATE_DAYS = 30  # leave may be applied for up to 30 days after it started

code_validator = RegexValidator(r"^[A-Za-z0-9]{2,10}$", "Use 2-10 letters or digits, no spaces.")


def current_year():
    return timezone.localdate().year


class LeaveType(AuditModel):
    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(
        max_length=10,
        unique=True,
        validators=[code_validator],
        help_text="Short unique code, e.g. CL, SL, EL. Saved in capitals.",
    )
    description = models.TextField(blank=True)
    annual_quota = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        default=0,
        validators=[MinValueValidator(0)],
        help_text="Days given to each employee per calendar year.",
    )
    is_paid = models.BooleanField(
        default=True, help_text="Unpaid leave reduces salary in payroll."
    )
    is_unlimited = models.BooleanField(
        default=False,
        help_text="No balance limit (use for unpaid leave). The quota is ignored.",
    )
    is_active = models.BooleanField(
        default=True, help_text="Inactive types cannot be chosen for new requests."
    )

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.name = " ".join(self.name.split())
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)


class LeaveBalance(AuditModel):
    """
    Days allocated to one employee for one leave type in one calendar year.
    A row is created the first time the employee applies, copying the type's
    quota at that moment, so changing the quota later does not rewrite past years.
    HR can adjust `allocated` in the admin (carry-forward, extra days, correction).
    "Used" is never stored: it is always summed from approved requests.
    """

    employee = models.ForeignKey(
        "employees.Employee", on_delete=models.PROTECT, related_name="leave_balances"
    )
    leave_type = models.ForeignKey(
        LeaveType, on_delete=models.PROTECT, related_name="balances"
    )
    year = models.PositiveSmallIntegerField(default=current_year)
    allocated = models.DecimalField(
        max_digits=5, decimal_places=1, default=0, validators=[MinValueValidator(0)]
    )

    class Meta:
        ordering = ["-year", "leave_type__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "leave_type", "year"],
                name="unique_leave_balance_per_year",
            ),
        ]

    def __str__(self):
        return f"{self.employee.full_name} - {self.leave_type.code} {self.year}"


class LeaveRequest(AuditModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    # Requests in these states hold on to dates and balance
    BLOCKING_STATUSES = (Status.PENDING, Status.APPROVED)

    # PROTECT: deleting an employee or leave type must never wipe leave history
    employee = models.ForeignKey(
        "employees.Employee", on_delete=models.PROTECT, related_name="leave_requests"
    )
    leave_type = models.ForeignKey(
        LeaveType, on_delete=models.PROTECT, related_name="requests"
    )
    start_date = models.DateField()
    end_date = models.DateField()
    days = models.PositiveSmallIntegerField(
        default=0,
        editable=False,
        help_text="Working days (Mon-Fri) between the dates, calculated automatically.",
    )
    reason = models.TextField(max_length=500)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True
    )

    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="reviewed_leave_requests",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True, editable=False)
    review_note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["employee", "status"]),
            models.Index(fields=["start_date", "end_date"]),
        ]

    def __str__(self):
        return (
            f"{self.employee.full_name} - {self.leave_type.code} "
            f"{self.start_date:%d %b} to {self.end_date:%d %b %Y}"
        )

    def get_absolute_url(self):
        return reverse("leaves:detail", args=[self.pk])

    # -------------------------------------------------------------- days
    @staticmethod
    def calculate_days(start_date, end_date):
        if not start_date or not end_date:
            return 0
        return count_working_days(start_date, end_date)  # no holiday calendar yet

    def save(self, *args, **kwargs):
        # Days follow the dates while the request is pending, then freeze,
        # so a later rule change can never alter an approved request's balance.
        if self.status == self.Status.PENDING or not self.days:
            self.days = self.calculate_days(self.start_date, self.end_date)
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "days"}
        super().save(*args, **kwargs)

    # -------------------------------------------------------- validation
    def clean(self):
        super().clean()
        if not (self.start_date and self.end_date):
            return  # the field errors already say what is wrong

        errors = {}

        if self.end_date < self.start_date:
            errors["end_date"] = "End date cannot be before the start date."
        else:
            if self.start_date.year != self.end_date.year:
                errors["end_date"] = (
                    "A request cannot span two calendar years. "
                    "Please submit a separate request for each year."
                )
            elif not self.calculate_days(self.start_date, self.end_date):
                errors["end_date"] = "These dates contain no working days (Mon-Fri)."

            earliest = timezone.localdate() - timedelta(days=MAX_BACKDATE_DAYS)
            if self._state.adding and self.start_date < earliest:
                errors["start_date"] = (
                    f"Leave cannot start more than {MAX_BACKDATE_DAYS} days in the past."
                )

            if self.employee_id:
                employee = self.employee
                if self.start_date < employee.date_of_joining:
                    errors.setdefault("start_date", "This date is before the joining date.")
                if employee.date_of_exit and self.end_date > employee.date_of_exit:
                    errors.setdefault("end_date", "This date is after the exit date.")

                overlapping = LeaveRequest.objects.filter(
                    employee_id=self.employee_id,
                    status__in=self.BLOCKING_STATUSES,
                    start_date__lte=self.end_date,
                    end_date__gte=self.start_date,
                )
                if self.pk:
                    overlapping = overlapping.exclude(pk=self.pk)
                if overlapping.exists():
                    errors.setdefault(
                        "start_date",
                        "A pending or approved leave request already covers some of these dates.",
                    )

        if errors:
            raise ValidationError(errors)

    # ----------------------------------------------------------- helpers
    @property
    def days_label(self):
        return f"{self.days} day{'s' if self.days != 1 else ''}"

    @property
    def is_pending(self):
        return self.status == self.Status.PENDING

    @property
    def is_approved(self):
        return self.status == self.Status.APPROVED

    @property
    def is_ongoing(self):
        today = timezone.localdate()
        return self.is_approved and self.start_date <= today <= self.end_date