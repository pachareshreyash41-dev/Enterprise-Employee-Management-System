from django.contrib import admin

from .models import Department


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "head", "active_employees", "total_employees")
    search_fields = ("name", "code", "head__first_name", "head__last_name")
    list_select_related = ("head",)
    autocomplete_fields = ("head",)  # works because EmployeeAdmin defines search_fields
    ordering = ("name",)
    readonly_fields = ("created_at", "updated_at", "created_by", "updated_by")

    fieldsets = (
        (None, {"fields": (("name", "code"), "description", "head")}),
        ("Audit", {"classes": ("collapse",), "fields": (
            "created_at", "updated_at", "created_by", "updated_by",
        )}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).with_counts()

    @admin.display(description="Active", ordering="active_count")
    def active_employees(self, obj):
        return obj.active_count

    @admin.display(description="Total", ordering="total_count")
    def total_employees(self, obj):
        return obj.total_count

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)