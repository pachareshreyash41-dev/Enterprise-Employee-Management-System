from datetime import date

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse

from apps.core.models import AuditModel
from apps.core.utils import get_month_range


def _money(**kwargs):
    return models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
        **kwargs,
    )


class Payroll(AuditModel):
    """
    One payslip per employee per month. Every figure is stored when the payroll
    is generated, so later salary or rule changes never rewrite an old payslip.
    Only the "inputs" (other allowances, bonus, TDS, other deductions) can be
    edited, and only while the payroll is a draft.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PAID = "paid", "Paid"

    # PROTECT: an employee with payroll history can never be hard-deleted
    employee = models.ForeignKey(
        "employees.Employee", on_delete=models.PROTECT, related_name="payrolls"
    )
    year = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(2000), MaxValueValidator(2100)]
    )
    month = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(12)]
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True
    )

    # --- Attendance snapshot (working days = Mon-Fri) -----------------------
    working_days = models.PositiveSmallIntegerField(default=0, editable=False)
    paid_days = models.DecimalField(max_digits=4, decimal_places=1, default=0, editable=False)
    lop_days = models.DecimalField(
        "loss-of-pay days", max_digits=4, decimal_places=1, default=0, editable=False,
        help_text="Working days not paid. Includes days before joining or after exit.",
    )
    absent_days = models.PositiveSmallIntegerField(default=0, editable=False)
    half_days = models.PositiveSmallIntegerField(default=0, editable=False)
    unpaid_leave_days = models.PositiveSmallIntegerField(default=0, editable=False)
    unmarked_days = models.PositiveSmallIntegerField(
        default=0, editable=False,
        help_text="Working days with no attendance record at all.",
    )
    count_unmarked_as_absent = models.BooleanField(
        "count days with no attendance record as absent",
        default=False,
        help_text=(
            "There is no holiday calendar yet, so public holidays without a record "
            "would also be deducted if this is ticked."
        ),
    )

    # --- Earnings (monthly rate) ---------------------------------------------
    basic_salary = _money(editable=False)
    hra = _money(editable=False, verbose_name="HRA")
    other_allowances = _money(help_text="Extra fixed allowances for this month.")
    bonus = _money(help_text="One-off bonus or incentive for this month.")

    # --- Deductions ---------------------------------------------------------
    lop_deduction = _money(editable=False, verbose_name="loss-of-pay deduction")
    provident_fund = _money(editable=False)
    professional_tax = _money(editable=False)
    tds = _money(verbose_name="income tax (TDS)")
    other_deductions = _money(help_text="Advances, loan recovery or any other deduction.")

    # --- Totals -------------------------------------------------------------
    gross_earnings = _money(editable=False)
    total_deductions = _money(editable=False)
    net_salary = _money(editable=False)

    # --- Payment ------------------------------------------------------------
    paid_on = models.DateField(null=True, blank=True, editable=False)
    payment_reference = models.CharField(max_length=100, blank=True, editable=False)
    notes = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-year", "-month", "employee__employee_id"]
        verbose_name = "payroll"
        verbose_name_plural = "payrolls"
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "year", "month"], name="unique_payroll_per_employee_per_month"
            ),
        ]
        indexes = [models.Index(fields=["year", "month", "status"])]

    def __str__(self):
        return f"{self.employee.full_name} - {self.period_label}"

    def get_absolute_url(self):
        return reverse("payroll:detail", args=[self.pk])

    # ------------------------------------------------------------ helpers
    @property
    def period_start(self):
        return date(self.year, self.month, 1)

    @property
    def period_end(self):
        return get_month_range(self.year, self.month)[1]

    @property
    def period_label(self):
        return f"{self.period_start:%B %Y}"

    @property
    def payslip_number(self):
        return f"PS-{self.employee.employee_id}-{self.year}{self.month:02d}"

    @property
    def is_draft(self):
        return self.status == self.Status.DRAFT

    @property
    def is_paid(self):
        return self.status == self.Status.PAID

    @property
    def earning_lines(self):
        """(label, amount) rows, shared by the HTML payslip and the PDF."""
        lines = [
            ("Basic salary", self.basic_salary),
            ("House rent allowance (HRA)", self.hra),
        ]
        if self.other_allowances:
            lines.append(("Other allowances", self.other_allowances))
        if self.bonus:
            lines.append(("Bonus / incentive", self.bonus))
        return lines

    @property
    def deduction_lines(self):
        lines = []
        if self.lop_deduction:
            lines.append((f"Loss of pay ({self.lop_days:g} days)", self.lop_deduction))
        lines.append(("Provident fund (employee)", self.provident_fund))
        lines.append(("Professional tax", self.professional_tax))
        if self.tds:
            lines.append(("Income tax (TDS)", self.tds))
        if self.other_deductions:
            lines.append(("Other deductions", self.other_deductions))
        return lines