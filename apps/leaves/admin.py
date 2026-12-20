from django.contrib import admin, messages

from . import services
from .models import LeaveBalance, LeaveRequest, LeaveType

AUDIT_FIELDS = ("created_at", "updated_at", "created_by", "updated_by")


class AuditAdminMixin:
    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(LeaveType)
class LeaveTypeAdmin(AuditAdminMixin, admin.ModelAdmin):
    list_display = ("name", "code", "annual_quota", "is_paid", "is_unlimited", "is_active")
    list_filter = ("is_paid", "is_unlimited", "is_active")
    search_fields = ("name", "code")
    readonly_fields = AUDIT_FIELDS
    fieldsets = (
        (None, {"fields": (("name", "code"), "description", "is_active")}),
        ("Rules", {"fields": ("annual_quota", ("is_paid", "is_unlimited"))}),
        ("Audit", {"classes": ("collapse",), "fields": AUDIT_FIELDS}),
    )


@admin.register(LeaveBalance)
class LeaveBalanceAdmin(AuditAdminMixin, admin.ModelAdmin):
    list_display = ("employee", "leave_type", "year", "allocated", "used", "remaining")
    list_filter = ("year", "leave_type")
    search_fields = ("employee__employee_id", "employee__first_name", "employee__last_name")
    list_select_related = ("employee", "leave_type")
    autocomplete_fields = ("employee",)
    list_per_page = 50
    readonly_fields = AUDIT_FIELDS

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        if obj:  # to change who/what/when, add a new row instead
            fields += ("employee", "leave_type", "year")
        return fields

    @admin.display(description="Used")
    def used(self, obj):
        return services.get_used_days(obj.employee, obj.leave_type, obj.year)

    @admin.display(description="Remaining")
    def remaining(self, obj):
        return obj.allocated - services.get_used_days(obj.employee, obj.leave_type, obj.year)


def _bulk(modeladmin, request, queryset, action, verb):
    done = failed = 0
    for leave_request in queryset.select_related("employee", "leave_type"):
        try:
            action(leave_request)
            done += 1
        except services.LeaveError:
            failed += 1
    level = messages.WARNING if failed else messages.SUCCESS
    modeladmin.message_user(request, f"{done} request(s) {verb}, {failed} skipped.", level)


@admin.action(description="Approve selected requests")
def approve_requests(modeladmin, request, queryset):
    _bulk(
        modeladmin, request, queryset,
        lambda lr: services.approve_request(lr, request.user, "Approved from the admin site."),
        "approved",
    )


@admin.action(description="Reject selected requests")
def reject_requests(modeladmin, request, queryset):
    _bulk(
        modeladmin, request, queryset,
        lambda lr: services.reject_request(lr, request.user, "Rejected from the admin site."),
        "rejected",
    )


@admin.action(description="Cancel selected requests")
def cancel_requests(modeladmin, request, queryset):
    _bulk(
        modeladmin, request, queryset,
        lambda lr: services.cancel_request(lr, request.user),
        "cancelled",
    )


@admin.register(LeaveRequest)
class LeaveRequestAdmin(AuditAdminMixin, admin.ModelAdmin):
    list_display = ("employee", "leave_type", "start_date", "end_date", "days", "status", "reviewed_by")
    list_filter = ("status", "leave_type", "start_date")
    search_fields = ("employee__employee_id", "employee__first_name", "employee__last_name")
    list_select_related = ("employee", "leave_type", "reviewed_by")
    autocomplete_fields = ("employee",)
    date_hierarchy = "start_date"
    list_per_page = 50
    actions = [approve_requests, reject_requests, cancel_requests]

    # Status only changes through the actions above (or the app), so attendance
    # and balances can never get out of step with it.
    readonly_fields = (
        "days", "status", "reviewed_by", "reviewed_at", "review_note", *AUDIT_FIELDS,
    )

    fieldsets = (
        (None, {"fields": ("employee", "leave_type", ("start_date", "end_date"), "days", "reason")}),
        ("Decision", {"fields": ("status", "reviewed_by", "reviewed_at", "review_note")}),
        ("Audit", {"classes": ("collapse",), "fields": AUDIT_FIELDS}),
    )

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        if obj:  # cancel and re-apply instead of editing an existing request
            fields += ("employee", "leave_type", "start_date", "end_date")
        return fields