from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .forms import UserAdminChangeForm, UserAdminCreationForm
from .models import User


@admin.action(description="Activate selected users")
def activate_users(modeladmin, request, queryset):
    updated = queryset.update(is_active=True)
    modeladmin.message_user(request, f"{updated} user(s) activated.", messages.SUCCESS)


@admin.action(description="Deactivate selected users")
def deactivate_users(modeladmin, request, queryset):
    # Never let an admin deactivate their own account by accident
    updated = queryset.exclude(pk=request.user.pk).update(is_active=False)
    modeladmin.message_user(request, f"{updated} user(s) deactivated.", messages.WARNING)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    form = UserAdminChangeForm
    add_form = UserAdminCreationForm

    list_display = ("username", "email", "get_full_name", "role", "is_active", "is_staff", "last_login")
    list_filter = ("role", "is_active", "is_staff", "is_superuser")
    search_fields = ("username", "email", "first_name", "last_name", "phone")
    ordering = ("username",)
    readonly_fields = ("last_login", "date_joined", "created_at", "updated_at")
    actions = [activate_users, deactivate_users]

    fieldsets = BaseUserAdmin.fieldsets + (
        ("Role & Contact", {"fields": ("role", "phone")}),
        ("Audit", {"fields": ("created_at", "updated_at")}),
    )

    # Written out in full so it works on every Django version
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "username", "email", "first_name", "last_name",
                    "role", "phone", "password1", "password2",
                ),
            },
        ),
    )