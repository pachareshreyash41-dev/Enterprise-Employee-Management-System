from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.accounts.forms import BootstrapFormMixin
from apps.employees.models import Employee

from .models import Department


class DepartmentForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Department
        fields = ("name", "code", "description", "head")
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Head: any active employee, plus the current head so the form can display them
        head_filter = Q(status__in=Employee.ACTIVE_STATUSES)
        if self.instance.head_id:
            head_filter |= Q(pk=self.instance.head_id)

        head = self.fields["head"]
        head.queryset = (
            Employee.objects.filter(head_filter)
            .select_related("department")
            .order_by("first_name", "last_name")
        )
        head.empty_label = "No head assigned"
        head.label_from_instance = (
            lambda e: f"{e.full_name} ({e.employee_id}) - {e.department.name}"
        )

        self.fields["code"].widget.attrs["style"] = "text-transform: uppercase;"

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        qs = Department.objects.filter(name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("A department with this name already exists.")
        return name

    def clean_code(self):
        # Uppercased here so the uniqueness check also sees the final value
        return self.cleaned_data["code"].strip().upper()