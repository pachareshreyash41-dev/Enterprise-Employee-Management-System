from django.contrib import admin, messages

from . import services
from .models import Employee


@admin.action(description="Deactivate selected employees")
def deactivate_employees(modeladmin, request, queryset):
    done = skipped = 0
    for employee in queryset.select_related("user").exclude(status__in=Employee.EXIT_STATUSES):
        if employee.user_id == request.user.pk:
            skipped += 1  # never lock yourself out
            continue
        try:
            services.deactivate_employee(employee, updated_by=request.user)
            done += 1
        except ValueError:
            skipped += 1
    level = messages.WARNING if skipped else messages.SUCCESS
    modeladmin.message_user(request, f"{done} deactivated, {skipped} skipped.", level)


@admin.action(description="Reactivate selected employees")
def reactivate_employees(modeladmin, request, queryset):
    done = 0
    for employee in queryset.select_related("user").filter(status__in=Employee.EXIT_STATUSES):
        services.reactivate_employee(employee, updated_by=request.user)
        done += 1
    modeladmin.message_user(request, f"{done} employee(s) reactivated.", messages.SUCCESS)


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = (
        "employee_id", "name", "department", "designation",
        "employment_type", "status", "date_of_joining",
    )
    list_filter = ("status", "department", "employment_type", "gender")
    search_fields = ("employee_id", "first_name", "last_name", "email", "phone", "designation")
    list_select_related = ("department", "manager", "user")
    autocomplete_fields = ("user", "manager")
    readonly_fields = ("employee_id", "created_at", "updated_at", "created_by", "updated_by")
    date_hierarchy = "date_of_joining"
    ordering = ("employee_id",)
    actions = [deactivate_employees, reactivate_employees]

    fieldsets = (
        ("Identity", {"fields": ("employee_id", "user", "photo")}),
        ("Personal", {"fields": (("first_name", "last_name"), ("gender", "date_of_birth"))}),
        ("Contact & address", {"fields": (
            ("email", "phone"),
            ("emergency_contact_name", "emergency_contact_phone"),
            "address", ("city", "state"), ("postal_code", "country"),
        )}),
        ("Job", {"fields": (
            "department", "designation", "manager",
            ("employment_type", "status"), ("date_of_joining", "date_of_exit"),
        )}),
        ("Salary & bank", {"classes": ("collapse",), "fields": (
            "basic_salary", "pan_number", "bank_name", "bank_account_number", "ifsc_code",
        )}),
        ("Audit", {"classes": ("collapse",), "fields": (
            "created_at", "updated_at", "created_by", "updated_by",
        )}),
    )

    @admin.display(description="Name", ordering="first_name")
    def name(self, obj):
        return obj.full_name

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
        services.sync_user_access(obj)