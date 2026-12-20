from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.accounts.forms import BootstrapFormMixin
from apps.departments.models import Department
from apps.employees.models import Employee

from . import services
from .models import Payroll


def _date_widget():
    return forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


def _month_widget():
    return forms.DateInput(attrs={"type": "month"}, format="%Y-%m")


class PayrollGenerateForm(BootstrapFormMixin, forms.Form):
    """Pick a finished month. Leave Employee empty to generate for everyone eligible."""

    month = forms.DateField(
        input_formats=["%Y-%m"],
        widget=_month_widget(),
        help_text="Only months that have already ended.",
    )
    employee = forms.ModelChoiceField(
        queryset=Employee.objects.none(),
        required=False,
        empty_label="All eligible employees",
    )
    department = forms.ModelChoiceField(
        queryset=Department.objects.order_by("name"),
        required=False,
        empty_label="All departments",
        help_text="Ignored when a single employee is selected.",
    )
    count_unmarked_as_absent = forms.BooleanField(
        required=False,
        label="Count working days with no attendance record as absent",
        help_text=(
            "There is no holiday calendar yet, so public holidays without a record "
            "would also be deducted. Leave unticked unless attendance is complete."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        year, month = services.previous_month()
        self.fields["month"].initial = timezone.localdate().replace(year=year, month=month, day=1)

        employee = self.fields["employee"]
        employee.queryset = Employee.objects.order_by("first_name", "last_name")
        employee.label_from_instance = lambda e: f"{e.full_name} ({e.employee_id})"

    def clean_month(self):
        month = self.cleaned_data["month"].replace(day=1)
        if not services.period_has_ended(month.year, month.month):
            raise ValidationError("Payroll can only be generated for a month that has already ended.")
        return month

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("employee"):
            cleaned["department"] = None
        return cleaned


class PayrollAdjustmentForm(BootstrapFormMixin, forms.ModelForm):
    """The only fields HR can change on a draft. Everything else is calculated."""

    class Meta:
        model = Payroll
        fields = (
            "other_allowances", "bonus", "tds", "other_deductions",
            "count_unmarked_as_absent", "notes",
        )


class MarkPaidForm(BootstrapFormMixin, forms.Form):
    paid_on = forms.DateField(label="Payment date", widget=_date_widget())
    payment_reference = forms.CharField(
        required=False, max_length=100, label="Payment reference",
        help_text="Bank transfer or batch reference (optional).",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["paid_on"].initial = timezone.localdate()

    def clean_paid_on(self):
        paid_on = self.cleaned_data["paid_on"]
        if paid_on > timezone.localdate():
            raise ValidationError("The payment date cannot be in the future.")
        return paid_on


class BulkMarkPaidForm(MarkPaidForm):
    """Marks every draft of one month as paid. year and month are hidden fields."""

    year = forms.IntegerField(min_value=2000, max_value=2100, widget=forms.HiddenInput)
    month = forms.IntegerField(min_value=1, max_value=12, widget=forms.HiddenInput)


class PayrollFilterForm(BootstrapFormMixin, forms.Form):
    q = forms.CharField(required=False, label="Search")
    month = forms.DateField(required=False, input_formats=["%Y-%m"], widget=_month_widget())
    department = forms.ModelChoiceField(
        queryset=Department.objects.order_by("name"),
        required=False,
        empty_label="All departments",
    )
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), *Payroll.Status.choices],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["q"].widget.attrs["placeholder"] = "Search name or employee ID..."