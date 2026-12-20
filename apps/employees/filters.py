import django_filters
from django import forms
from django.db.models import Q

from apps.departments.models import Department

from .models import Employee


class EmployeeFilter(django_filters.FilterSet):
    q = django_filters.CharFilter(method="search", label="Search")
    department = django_filters.ModelChoiceFilter(
        queryset=lambda request: Department.objects.order_by("name"),
        empty_label="All departments",
    )
    status = django_filters.ChoiceFilter(
        choices=Employee.Status.choices, empty_label="All statuses"
    )
    employment_type = django_filters.ChoiceFilter(
        choices=Employee.EmploymentType.choices, empty_label="All types"
    )
    gender = django_filters.ChoiceFilter(
        choices=Employee.Gender.choices, empty_label="Any gender"
    )
    joined_from = django_filters.DateFilter(
        field_name="date_of_joining",
        lookup_expr="gte",
        label="Joined from",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    joined_to = django_filters.DateFilter(
        field_name="date_of_joining",
        lookup_expr="lte",
        label="Joined to",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    ordering = django_filters.OrderingFilter(
        fields=(
            ("employee_id", "employee_id"),
            ("first_name", "name"),
            ("department__name", "department"),
            ("date_of_joining", "joined"),
            ("status", "status"),
        ),
        field_labels={
            "employee_id": "Employee ID",
            "name": "Name",
            "department": "Department",
            "joined": "Date of joining",
            "status": "Status",
        },
        label="Sort by",
    )

    class Meta:
        model = Employee
        fields = []  # every filter is declared above

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.form.fields.values():
            css = "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            field.widget.attrs["class"] = f"{field.widget.attrs.get('class', '')} {css}".strip()
        self.form.fields["q"].widget.attrs["placeholder"] = "Search name, ID, email, phone..."

    def search(self, queryset, name, value):
        """Every word must match somewhere, so 'john doe' finds first=John, last=Doe."""
        terms = value.split()
        if not terms:
            return queryset
        condition = Q()
        for term in terms:
            condition &= (
                Q(employee_id__icontains=term)
                | Q(first_name__icontains=term)
                | Q(last_name__icontains=term)
                | Q(email__icontains=term)
                | Q(phone__icontains=term)
                | Q(designation__icontains=term)
            )
        return queryset.filter(condition)