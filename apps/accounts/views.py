from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.contrib.messages.views import SuccessMessageMixin
from django.urls import reverse_lazy
from django.views.generic import TemplateView, UpdateView

from apps.core.mixins import PageTitleMixin

from .forms import LoginForm, ProfileForm, StyledPasswordChangeForm
from .models import User

REMEMBER_ME_SECONDS = 60 * 60 * 24 * 14  # 14 days


class CustomLoginView(PageTitleMixin, LoginView):
    template_name = "registration/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True
    page_title = "Sign in"

    def form_valid(self, form):
        response = super().form_valid(form)
        if form.cleaned_data.get("remember_me"):
            self.request.session.set_expiry(REMEMBER_ME_SECONDS)
        else:
            self.request.session.set_expiry(0)  # ends when the browser closes
        return response


class ProfileView(LoginRequiredMixin, PageTitleMixin, TemplateView):
    template_name = "accounts/profile.html"
    page_title = "My Profile"


class ProfileUpdateView(LoginRequiredMixin, PageTitleMixin, SuccessMessageMixin, UpdateView):
    model = User
    form_class = ProfileForm
    template_name = "accounts/profile_edit.html"
    success_url = reverse_lazy("accounts:profile")
    success_message = "Your profile was updated."
    page_title = "Edit Profile"

    def get_object(self, queryset=None):
        # Users can only ever edit their own record
        return self.request.user


class ChangePasswordView(SuccessMessageMixin, PageTitleMixin, PasswordChangeView):
    form_class = StyledPasswordChangeForm
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("accounts:profile")
    success_message = "Your password was changed."
    page_title = "Change Password"