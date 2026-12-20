"""Accounts, login and sessions, password reset, roles and permissions, project-wide checks."""
import io

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from pytest_django.asserts import assertContains, assertRedirects, assertTemplateUsed

from apps.accounts import permissions
from apps.accounts.views import REMEMBER_ME_SECONDS
from apps.core.context_processors import global_context
from apps.core.models import Role

User = get_user_model()
ALL = [Role.ADMIN, Role.HR, Role.MANAGER, Role.EMPLOYEE]
MANAGERS, HR_UP = ALL[:3], ALL[:2]


# ------------------------------------------------------------ the User model
def test_email_is_stored_lower_case_and_stays_unique(make_user):
    user = make_user(email="Mixed.Case@Example.COM")
    user.refresh_from_db()
    assert user.email == "mixed.case@example.com"
    with pytest.raises(IntegrityError), transaction.atomic():
        make_user(email="MIXED.case@example.com")


@pytest.mark.parametrize("role, flags", [
    (Role.ADMIN, (True, True, True)),
    (Role.HR, (False, True, True)),
    (Role.MANAGER, (False, False, True)),
    (Role.EMPLOYEE, (False, False, False)),
])
def test_role_helpers_include_the_roles_above_them(make_user, role, flags):
    user = make_user(role)
    assert (user.is_admin, user.is_hr, user.is_manager) == flags


def test_superusers_always_carry_the_admin_role(make_user):
    assert make_user(Role.EMPLOYEE, is_superuser=True).role == Role.ADMIN
    root = User.objects.create_superuser("root", "root@example.com", "Root-Pass-12345")
    assert root.role == Role.ADMIN and root.is_staff


def test_str_prefers_the_full_name(make_user):
    assert str(make_user(first_name="Asha", last_name="Rao")) == "Asha Rao"
    assert str(make_user(username="plainname")) == "plainname"


def test_phone_number_is_validated(make_user):
    user = make_user()
    user.phone = "not-a-number"
    with pytest.raises(ValidationError) as exc:
        user.clean_fields()
    assert "phone" in exc.value.message_dict
    user.phone = "+919876543210"
    user.clean_fields()


# ------------------------------------------------------------- permissions
RULES = {
    "can_manage_users": [Role.ADMIN],
    "can_manage_employees": HR_UP,
    "can_manage_departments": HR_UP,
    "can_manage_payroll": HR_UP,
    "can_view_team": MANAGERS,
    "can_approve_leaves": MANAGERS,
    "can_view_reports": MANAGERS,
}


@pytest.mark.parametrize("rule", RULES)
@pytest.mark.parametrize("role", ALL)
def test_permission_rules_by_role(make_user, rule, role):
    assert bool(getattr(permissions, rule)(make_user(role))) == (role in RULES[rule])


def test_superusers_and_anonymous_users_in_permission_rules(make_user):
    root = User.objects.create_superuser("root", "root@example.com", "Root-Pass-12345")
    assert all(getattr(permissions, rule)(root) for rule in RULES)
    assert permissions.has_role(AnonymousUser(), Role.ADMIN) is False


def test_user_data_access(make_user):
    owner, other, hr = make_user(), make_user(), make_user(Role.HR)
    assert permissions.can_access_user_data(owner, owner)
    assert permissions.can_access_user_data(hr, owner)
    assert not permissions.can_access_user_data(other, owner)
    assert not permissions.can_access_user_data(AnonymousUser(), owner)


@permissions.hr_required
def hr_view(request):
    return HttpResponse("ok")


def request_for(user):
    request = RequestFactory().get("/secret/")
    request.user = user
    return request


def test_role_decorators(make_user):
    anonymous = hr_view(request_for(AnonymousUser()))
    assert anonymous.status_code == 302 and "next=/secret/" in anonymous.url
    with pytest.raises(PermissionDenied):
        hr_view(request_for(make_user(Role.EMPLOYEE)))
    for role in (Role.HR, Role.ADMIN):
        assert hr_view(request_for(make_user(role))).status_code == 200


def test_global_context_flags(make_user):
    request = RequestFactory().get("/")
    request.user = make_user(Role.HR)
    context = global_context(request)
    assert context["user_role"] == Role.HR
    assert context["is_hr"] and context["is_manager"] and not context["is_admin"]

    request.user = AnonymousUser()
    context = global_context(request)
    assert context["user_role"] is None
    assert not (context["is_hr"] or context["is_manager"] or context["is_admin"])


# ------------------------------------------------------------ login and logout
def test_login_page_renders(client):
    response = client.get(reverse("login"))
    assert response.status_code == 200
    assertTemplateUsed(response, "registration/login.html")


def test_successful_login(client, make_user, password):
    make_user(username="priya")
    response = client.post(reverse("login"), {"username": "priya", "password": password})
    assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
    assert "_auth_user_id" in client.session


def test_wrong_password_and_inactive_accounts_cannot_sign_in(client, make_user, password):
    make_user(username="priya")
    make_user(username="gone", is_active=False)
    for username, given in (("priya", "wrong-password"), ("gone", password)):
        response = client.post(reverse("login"), {"username": username, "password": given})
        assert response.status_code == 200
        assert response.context["form"].errors
        assert "_auth_user_id" not in client.session


def test_remember_me_controls_session_length(client, make_user, password):
    make_user(username="priya")
    client.post(reverse("login"), {"username": "priya", "password": password})
    assert client.session.get_expire_at_browser_close() is True

    client.logout()
    client.post(reverse("login"), {"username": "priya", "password": password, "remember_me": "on"})
    assert client.session.get_expiry_age() == REMEMBER_ME_SECONDS


def test_login_follows_only_safe_next_urls(client, make_user, password):
    make_user(username="priya")
    data = {"username": "priya", "password": password}
    assert client.post(reverse("login"), {**data, "next": "/leaves/"}).url == "/leaves/"
    client.logout()
    assert client.post(reverse("login"), {**data, "next": "https://evil.example/"}).url == reverse("dashboard")


def test_signed_in_users_skip_the_login_page(client_for, make_user):
    response = client_for(make_user()).get(reverse("login"))
    assert response.status_code == 302 and response.url == reverse("dashboard")


def test_logout_ends_the_session(client_for, make_user):
    client = client_for(make_user())
    client.post(reverse("logout"))
    assert "_auth_user_id" not in client.session


# ------------------------------------------------------------ access control
PROTECTED = [
    "dashboard", "accounts:profile", "employees:list", "employees:me", "departments:list",
    "attendance:list", "leaves:list", "payroll:list", "reports:dashboard",
]


@pytest.mark.parametrize("name", PROTECTED)
def test_anonymous_users_are_sent_to_login(client, db, name):
    response = client.get(reverse(name))
    assert response.status_code == 302
    assert response.url.startswith(reverse("login") + "?next=")


PAGES = [
    ("dashboard", ALL), ("accounts:profile", ALL), ("attendance:list", ALL),
    ("leaves:list", ALL), ("payroll:list", ALL),
    ("employees:list", MANAGERS), ("departments:list", MANAGERS),
    ("attendance:report", MANAGERS), ("reports:dashboard", MANAGERS),
    ("employees:create", HR_UP), ("departments:create", HR_UP),
    ("attendance:create", HR_UP), ("payroll:generate", HR_UP),
]
ACCESS = [(name, role, 200 if role in allowed else 403) for name, allowed in PAGES for role in ALL]


@pytest.mark.parametrize("name, role, expected", ACCESS)
def test_page_access_by_role(client_for, make_user, name, role, expected):
    assert client_for(make_user(role)).get(reverse(name)).status_code == expected


def test_custom_error_pages(client, client_for, make_user):
    forbidden = client_for(make_user()).get(reverse("employees:list"))
    assertContains(forbidden, "Access denied", status_code=403)
    assertContains(client.get("/no/such/page/"), "Page not found", status_code=404)


# ------------------------------------------------------------------ profile
def test_profile_pages_render(client_for, make_user):
    client = client_for(make_user())
    for name in ("accounts:profile", "accounts:profile_edit", "accounts:password_change"):
        assert client.get(reverse(name)).status_code == 200


def test_profile_edit_never_changes_the_role(client_for, make_user):
    user = make_user(Role.EMPLOYEE)
    response = client_for(user).post(reverse("accounts:profile_edit"), {
        "first_name": "Priya", "last_name": "Shah", "email": "Priya.Shah@Example.com",
        "phone": "9876543210", "role": "admin",
    })
    assert response.status_code == 302 and response.url == reverse("accounts:profile")
    user.refresh_from_db()
    assert (user.first_name, user.email, user.role) == ("Priya", "priya.shah@example.com", Role.EMPLOYEE)


def test_profile_edit_rejects_an_email_used_by_someone_else(client_for, make_user):
    make_user(email="taken@example.com")
    response = client_for(make_user()).post(reverse("accounts:profile_edit"), {
        "first_name": "A", "last_name": "B", "email": "TAKEN@example.com", "phone": "",
    })
    assert response.status_code == 200
    assert "email" in response.context["form"].errors


def test_password_change(client_for, make_user, password):
    user = make_user()
    client = client_for(user)
    new = "Another#Pass-2026"
    url = reverse("accounts:password_change")

    wrong = client.post(url, {"old_password": "nope", "new_password1": new, "new_password2": new})
    assert wrong.status_code == 200
    user.refresh_from_db()
    assert user.check_password(password)

    ok = client.post(url, {"old_password": password, "new_password1": new, "new_password2": new})
    assert ok.status_code == 302
    user.refresh_from_db()
    assert user.check_password(new)
    assert client.get(reverse("accounts:profile")).status_code == 200  # still signed in


# ------------------------------------------------------------ password reset
def test_reset_email_goes_to_active_accounts_only(client, make_user):
    make_user(email="active@example.com")
    make_user(email="gone@example.com", is_active=False)
    for address in ("active@example.com", "gone@example.com", "nobody@example.com"):
        response = client.post(reverse("password_reset"), {"email": address})
        assert response.status_code == 302 and response.url == reverse("password_reset_done")
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == ["active@example.com"]
    assert message.subject == "Reset your EEMS password"
    assert "/accounts/reset/" in message.body


def test_full_password_reset_flow(client, make_user):
    user = make_user()
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)

    response = client.get(reverse("password_reset_confirm", kwargs={"uidb64": uid, "token": token}), follow=True)
    assert response.status_code == 200 and response.context["validlink"] is True
    set_password_url = response.redirect_chain[-1][0]

    new = "Brand-New#Pass-2026"
    response = client.post(set_password_url, {"new_password1": new, "new_password2": new})
    assert response.status_code == 302 and response.url == reverse("password_reset_complete")
    user.refresh_from_db()
    assert user.check_password(new)


def test_bad_reset_link_is_explained(client, make_user):
    user = make_user()
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    response = client.get(reverse("password_reset_confirm", kwargs={"uidb64": uid, "token": "bad-token"}))
    assertContains(response, "Link no longer valid")


# --------------------------------------------------- project-wide checks
def test_seed_demo_data_only_runs_in_debug(settings, db):
    settings.DEBUG = False
    with pytest.raises(CommandError):
        call_command("seed_demo_data", stdout=io.StringIO())


def test_seed_demo_data_creates_one_user_per_role(settings, db):
    settings.DEBUG = True
    for _ in range(2):  # the second run must not duplicate anything
        call_command("seed_demo_data", stdout=io.StringIO())
    roles = dict(User.objects.values_list("username", "role"))
    assert roles == {"admin": "admin", "hr": "hr", "manager": "manager", "employee": "employee"}
    assert User.objects.get(username="admin").is_superuser
    assert User.objects.get(username="hr").check_password("Demo@12345")


def test_django_system_checks_pass():
    call_command("check")


@pytest.mark.parametrize("name", ["admin:accounts_user_changelist", "admin:accounts_user_add"])
def test_user_admin_pages_open(admin_client, name):
    assert admin_client.get(reverse(name)).status_code == 200