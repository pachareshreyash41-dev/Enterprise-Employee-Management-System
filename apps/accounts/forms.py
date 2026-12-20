from django import forms
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordChangeForm,
)
from django.contrib.auth.forms import (
    UserChangeForm as BaseUserChangeForm,
)
from django.contrib.auth.forms import (
    UserCreationForm as BaseUserCreationForm,
)

from .models import User


class BootstrapFormMixin:
    """Adds Bootstrap 5 CSS classes to every field widget."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                css = "form-check-input"
            elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
                css = "form-select"
            else:
                css = "form-control"
            widget.attrs["class"] = f"{widget.attrs.get('class', '')} {css}".strip()


class UniqueEmailMixin:
    """Case-insensitive email uniqueness check (works for create and update)."""

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        qs = User.objects.filter(email__iexact=email)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("A user with this email already exists.")
        return email


# ---------------------------------------------------------------------------
# Public-facing forms (Bootstrap styled)
# ---------------------------------------------------------------------------
class LoginForm(BootstrapFormMixin, AuthenticationForm):
    remember_me = forms.BooleanField(required=False, label="Remember me")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs["placeholder"] = "Username"
        self.fields["password"].widget.attrs["placeholder"] = "Password"


class ProfileForm(BootstrapFormMixin, UniqueEmailMixin, forms.ModelForm):
    """Fields a user may change on their own profile. Role is deliberately excluded."""

    class Meta:
        model = User
        fields = ("first_name", "last_name", "email", "phone")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        self.fields["last_name"].required = True


class StyledPasswordChangeForm(BootstrapFormMixin, PasswordChangeForm):
    pass


# ---------------------------------------------------------------------------
# Django admin forms (no Bootstrap classes, the admin has its own styling)
# ---------------------------------------------------------------------------
class UserAdminCreationForm(UniqueEmailMixin, BaseUserCreationForm):
    class Meta(BaseUserCreationForm.Meta):
        model = User
        fields = ("username", "email", "first_name", "last_name", "role", "phone")


class UserAdminChangeForm(UniqueEmailMixin, BaseUserChangeForm):
    class Meta(BaseUserChangeForm.Meta):
        model = User