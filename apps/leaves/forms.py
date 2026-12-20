from django import forms
from django.utils import timezone

from apps.accounts.forms import BootstrapFormMixin
from apps.core.utils import count_working_days

from . import services
from .models import LeaveRequest, LeaveType


def _date_widget():
    return forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class LeaveRequestForm(BootstrapFormMixin, forms.ModelForm):
    """Self-service form. The employee is always the logged-in user's own record."""

    class Meta:
        model = LeaveRequest
        fields = ("leave_type", "start_date", "end_date", "reason")
        widgets = {
            "start_date": _date_widget(),
            "end_date": _date_widget(),
            "reason": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, employee, **kwargs):
        super().__init__(*args, **kwargs)
        self.employee = employee
        self.instance.employee = employee  # model.clean() needs it

        balances = {row["leave_type"].pk: row for row in services.get_balances(employee)}

        def label(leave_type):
            row = balances.get(leave_type.pk)
            if leave_type.is_unlimited or row is None:
                return f"{leave_type.name} (no limit)" if leave_type.is_unlimited else leave_type.name
            left = services.format_days(max(row["available"], 0))
            return f"{leave_type.name} - {left} day(s) left in {row['year']}"

        field = self.fields["leave_type"]
        field.queryset = LeaveType.objects.filter(is_active=True).order_by("name")
        field.empty_label = "Select leave type"
        field.label_from_instance = label

        today = timezone.localdate().isoformat()
        self.fields["start_date"].initial = today
        self.fields["end_date"].initial = today

    def clean(self):
        cleaned = super().clean()
        leave_type = cleaned.get("leave_type")
        start, end = cleaned.get("start_date"), cleaned.get("end_date")

        # Early, friendly balance check. submit_request() repeats it under a lock.
        if leave_type and start and end and start <= end and start.year == end.year:
            days = count_working_days(start, end)
            if days:
                try:
                    services.check_balance(self.employee, leave_type, start.year, days)
                except services.LeaveError as exc:
                    self.add_error("leave_type", str(exc))
        return cleaned


class LeaveReviewForm(BootstrapFormMixin, forms.Form):
    # The two submit buttons send name="action" value="approve" / "reject"
    action = forms.ChoiceField(
        choices=[("approve", "Approve"), ("reject", "Reject")],
        widget=forms.HiddenInput,
    )
    review_note = forms.CharField(
        required=False,
        max_length=500,
        label="Note",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional when approving. Required when rejecting.",
    )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("action") == "reject" and not (cleaned.get("review_note") or "").strip():
            self.add_error("review_note", "Please give a reason for rejecting the request.")
        return cleaned


class LeaveFilterForm(BootstrapFormMixin, forms.Form):
    q = forms.CharField(required=False, label="Search")
    scope = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All requests I can see"),
            ("mine", "My requests"),
            ("review", "Awaiting my review"),
        ],
    )
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), *LeaveRequest.Status.choices],
    )
    leave_type = forms.ModelChoiceField(
        queryset=LeaveType.objects.order_by("name"),
        required=False,
        empty_label="All leave types",
    )
    date_from = forms.DateField(required=False, label="From", widget=_date_widget())
    date_to = forms.DateField(required=False, label="To", widget=_date_widget())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["q"].widget.attrs["placeholder"] = "Search name or employee ID..."

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("date_from"), cleaned.get("date_to")
        if start and end and start > end:
            self.add_error("date_to", "The end date cannot be before the start date.")
        return cleaned