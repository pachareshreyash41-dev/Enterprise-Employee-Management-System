from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db.models import Q
from django.utils import timezone

from apps.accounts.forms import BootstrapFormMixin
from apps.departments.models import Department

from .models import Employee

User = get_user_model()

MIN_AGE = 18
MAX_PHOTO_SIZE = 2 * 1024 * 1024  # 2 MB

# Single source for the form layout. Meta.fields is built from it.
FORM_SECTIONS = (
    ("Login account", ("user",)),
    ("Personal information", ("photo", "first_name", "last_name", "gender", "date_of_birth")),
    (
        "Contact & address",
        (
            "email", "phone", "emergency_contact_name", "emergency_contact_phone",
            "address", "city", "state", "postal_code", "country",
        ),
    ),
    (
        "Job details",
        (
            "department", "designation", "manager", "employment_type",
            "status", "date_of_joining", "date_of_exit",
        ),
    ),
    (
        "Salary & bank details",
        ("basic_salary", "pan_number", "bank_name", "bank_account_number", "ifsc_code"),
    ),
)


def _date_widget():
    return forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class EmployeeForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Employee
        fields = [name for _, names in FORM_SECTIONS for name in names]
        widgets = {
            "date_of_birth": _date_widget(),
            "date_of_joining": _date_widget(),
            "date_of_exit": _date_widget(),
            "address": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["department"].queryset = Department.objects.order_by("name")
        self.fields["department"].empty_label = "Select department"

        # Reporting manager: active employees (plus the current one), never themselves
        manager_filter = Q(status__in=Employee.ACTIVE_STATUSES)
        if self.instance.manager_id:
            manager_filter |= Q(pk=self.instance.manager_id)
        managers = Employee.objects.filter(manager_filter).order_by("first_name", "last_name")
        if self.instance.pk:
            managers = managers.exclude(pk=self.instance.pk)
        self.fields["manager"].queryset = managers
        self.fields["manager"].empty_label = "No manager"

        # Login account: only users not already linked to another employee
        user_filter = Q(employee__isnull=True)
        if self.instance.user_id:
            user_filter |= Q(pk=self.instance.user_id)
        self.fields["user"].queryset = User.objects.filter(user_filter).order_by("username")
        self.fields["user"].empty_label = "No login account"
        self.fields["user"].label_from_instance = (
            lambda u: f"{u.username} ({u.get_full_name() or u.email})"
        )

    def get_sections(self):
        """For templates: {% for title, fields in form.get_sections %}"""
        return [(title, [self[name] for name in names]) for title, names in FORM_SECTIONS]

    # ------------------------------------------------------------ cleaning
    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        qs = Employee.objects.filter(email__iexact=email)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("An employee with this email already exists.")
        return email

    def clean_date_of_birth(self):
        dob = self.cleaned_data["date_of_birth"]
        today = timezone.localdate()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if age < MIN_AGE:
            raise ValidationError(f"Employee must be at least {MIN_AGE} years old.")
        return dob

    def clean_pan_number(self):
        return self.cleaned_data["pan_number"].strip().upper()

    def clean_ifsc_code(self):
        return self.cleaned_data["ifsc_code"].strip().upper()

    def clean_bank_account_number(self):
        return "".join(self.cleaned_data["bank_account_number"].split())

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        # Only freshly uploaded files have a content_type; existing files do not
        if photo and hasattr(photo, "content_type") and photo.size > MAX_PHOTO_SIZE:
            raise ValidationError("Photo must be smaller than 2 MB.")
        return photo

    # -------------------------------------------------------------- saving
    def save(self, commit=True):
        """Remove the old photo file from disk when it is replaced or cleared."""
        old_photo = None
        if self.instance.pk and "photo" in self.changed_data:
            old_photo = (
                Employee.objects.filter(pk=self.instance.pk)
                .values_list("photo", flat=True)
                .first()
            )
        employee = super().save(commit=commit)
        if commit and old_photo and old_photo != employee.photo.name:
            default_storage.delete(old_photo)
        return employee


class DeactivateEmployeeForm(BootstrapFormMixin, forms.Form):
    date_of_exit = forms.DateField(required=False, widget=_date_widget(), label="Last working day")
    terminate = forms.BooleanField(required=False, label="Mark as terminated (instead of inactive)")

    def clean_date_of_exit(self):
        return self.cleaned_data.get("date_of_exit") or timezone.localdate()