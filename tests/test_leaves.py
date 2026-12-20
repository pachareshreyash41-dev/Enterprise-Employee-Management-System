"""Leave types, balances, requests, the approval workflow, forms, views and admin actions."""
from datetime import date, time
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.urls import reverse

from apps.attendance.models import Attendance
from apps.core.models import Role
from apps.leaves import services
from apps.leaves.forms import LeaveFilterForm, LeaveRequestForm, LeaveReviewForm
from apps.leaves.models import LeaveBalance, LeaveRequest, LeaveType

pytestmark = pytest.mark.django_db

Status = LeaveRequest.Status

# The frozen clock is Monday 14 December 2026 (see conftest.py)
LAST_MON = date(2026, 12, 7)
LAST_TUE = date(2026, 12, 8)
LAST_WED = date(2026, 12, 9)
LAST_THU = date(2026, 12, 10)
LAST_FRI = date(2026, 12, 11)
SAT_BEFORE = date(2026, 12, 12)
TODAY = date(2026, 12, 14)
TUE = date(2026, 12, 15)
WED = date(2026, 12, 16)
THU = date(2026, 12, 17)
FRI = date(2026, 12, 18)
SAT = date(2026, 12, 19)
SUN = date(2026, 12, 20)
NEXT_MON = date(2026, 12, 21)


# ---------------------------------------------------------------------------
# Helpers and fixtures
# ---------------------------------------------------------------------------
def make_request(employee, leave_type, start, end, status=Status.PENDING, **extra):
    """A request saved straight to the database (no validation), in any state."""
    return LeaveRequest.objects.create(
        employee=employee, leave_type=leave_type, start_date=start, end_date=end,
        reason="Family function", status=status, **extra,
    )


def build(employee, leave_type, start, end, reason="Family function"):
    """An unsaved request, the way the form hands it to services.submit_request()."""
    return LeaveRequest(
        employee=employee, leave_type=leave_type, start_date=start, end_date=end, reason=reason
    )


def apply_data(leave_type, start, end, reason="Family function"):
    """A complete, valid payload for LeaveRequestForm and the apply view."""
    return {
        "leave_type": leave_type.pk,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "reason": reason,
    }


def row_for(employee, code, year=None):
    return next(
        row for row in services.get_balances(employee, year) if row["leave_type"].code == code
    )


def leave_dates(employee):
    return set(
        Attendance.objects.filter(employee=employee, status="on_leave")
        .values_list("date", flat=True)
    )


@pytest.fixture
def cl(leave_types):
    return leave_types["CL"]


@pytest.fixture
def sl(leave_types):
    return leave_types["SL"]


@pytest.fixture
def lop(leave_types):
    return leave_types["LOP"]


@pytest.fixture
def scene(manager_user, make_account, cl, sl):
    """A manager with one direct report and an unrelated colleague, each with a pending request."""
    manager_emp = manager_user.employee
    report_user, report_emp = make_account("asha", manager=manager_emp)
    other_user, other_emp = make_account("ravi")
    return SimpleNamespace(
        manager=manager_user, manager_emp=manager_emp,
        report=report_user, report_emp=report_emp,
        other=other_user, other_emp=other_emp,
        own=make_request(manager_emp, cl, LAST_MON, LAST_TUE),
        from_report=make_request(report_emp, cl, WED, THU),
        from_other=make_request(other_emp, sl, date(2026, 12, 22), date(2026, 12, 23)),
    )


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class TestLeaveTypeModel:
    def test_defaults_and_tidying(self):
        leave_type = LeaveType.objects.create(name="  Study   Leave ", code="stu")
        assert (leave_type.name, leave_type.code) == ("Study Leave", "STU")
        assert leave_type.annual_quota == 0
        assert leave_type.is_paid and leave_type.is_active and not leave_type.is_unlimited
        assert str(leave_type) == "Study Leave"

    def test_the_code_must_be_letters_and_digits(self):
        with pytest.raises(ValidationError) as error:
            LeaveType(name="Odd", code="a b").full_clean()
        assert "code" in error.value.message_dict

    def test_names_and_codes_are_unique(self, leave_types):
        with pytest.raises(IntegrityError), transaction.atomic():
            LeaveType.objects.create(name="Casual Leave", code="CL2")
        with pytest.raises(IntegrityError), transaction.atomic():
            LeaveType.objects.create(name="Another", code="cl")   # saved as CL


class TestLeaveBalanceModel:
    def test_one_row_per_employee_type_and_year(self, make_employee, cl):
        employee = make_employee()
        balance = LeaveBalance.objects.create(
            employee=employee, leave_type=cl, year=2026, allocated=Decimal("14")
        )
        assert str(balance) == f"{employee.full_name} - CL 2026"
        with pytest.raises(IntegrityError), transaction.atomic():
            LeaveBalance.objects.create(employee=employee, leave_type=cl, year=2026, allocated=1)
        LeaveBalance.objects.create(employee=employee, leave_type=cl, year=2027, allocated=1)

    def test_the_year_defaults_to_this_one(self, make_employee, cl):
        balance = LeaveBalance.objects.create(employee=make_employee(), leave_type=cl, allocated=5)
        assert balance.year == 2026


class TestLeaveRequestModel:
    @pytest.mark.parametrize(
        "start, end, expected",
        [
            (LAST_FRI, TODAY, 2),         # Friday to Monday
            (SAT, SUN, 0),                # a weekend
            (TODAY, TODAY, 1),
            (LAST_MON, FRI, 10),          # two full working weeks
            (FRI, LAST_FRI, 0),           # reversed
            (None, TODAY, 0),
        ],
    )
    def test_only_working_days_are_counted(self, start, end, expected):
        assert LeaveRequest.calculate_days(start, end) == expected

    def test_days_follow_the_dates_until_the_request_is_decided(self, make_employee, cl):
        request = make_request(make_employee(), cl, LAST_MON, LAST_WED)
        assert request.days == 3
        request.end_date = LAST_FRI
        request.save()
        assert request.days == 5          # still pending, so it follows the dates

        request.status = Status.APPROVED
        request.save()
        request.end_date = LAST_TUE       # a later change must not rewrite an approved request
        request.save()
        request.refresh_from_db()
        assert request.days == 5

    def test_labels_and_urls(self, make_employee, cl):
        employee = make_employee(first_name="Asha", last_name="Patil")
        three = make_request(employee, cl, WED, WED + (FRI - WED) * 0 + (THU - WED) * 2 // 2)
        one = make_request(employee, cl, WED, WED)
        assert one.days_label == "1 day"
        assert make_request(employee, cl, LAST_MON, LAST_WED).days_label == "3 days"
        assert str(one) == "Asha Patil - CL 16 Dec to 16 Dec 2026"
        assert one.get_absolute_url() == reverse("leaves:detail", args=[one.pk])
        assert three.days == 2

    def test_is_ongoing(self, make_employee, cl):
        employee = make_employee()
        assert make_request(employee, cl, TODAY, TUE, status=Status.APPROVED).is_ongoing
        assert not make_request(employee, cl, TODAY, TUE, status=Status.PENDING).is_ongoing
        assert not make_request(employee, cl, TUE, WED, status=Status.APPROVED).is_ongoing

    @pytest.mark.parametrize(
        "start, end, field",
        [
            (WED, TUE, "end_date"),                                  # ends before it starts
            (date(2026, 12, 30), date(2027, 1, 4), "end_date"),      # crosses into a new year
            (SAT, SUN, "end_date"),                                  # a weekend only
            (date(2026, 11, 13), date(2026, 11, 13), "start_date"),  # more than 30 days ago
        ],
    )
    def test_clean_rejects_bad_dates(self, make_employee, cl, start, end, field):
        with pytest.raises(ValidationError) as error:
            build(make_employee(), cl, start, end).clean()
        assert field in error.value.message_dict

    def test_leave_may_start_exactly_30_days_back(self, make_employee, cl):
        build(make_employee(), cl, date(2026, 11, 14), date(2026, 11, 16)).clean()  # no error

    def test_saved_requests_are_never_too_old_later(self, make_employee, cl):
        old = make_request(make_employee(), cl, date(2026, 11, 2), date(2026, 11, 3),
                           status=Status.APPROVED)
        old.clean()   # also proves a request does not overlap itself

    def test_dates_outside_employment_are_refused(self, make_employee, cl):
        newcomer = make_employee(date_of_joining=date(2026, 12, 20))
        with pytest.raises(ValidationError) as error:
            build(newcomer, cl, WED, THU).clean()
        assert "start_date" in error.value.message_dict

        leaver = make_employee(status="inactive", date_of_exit=date(2026, 12, 16))
        with pytest.raises(ValidationError) as error:
            build(leaver, cl, TUE, FRI).clean()
        assert "end_date" in error.value.message_dict

    @pytest.mark.parametrize(
        "existing_status, blocks",
        [
            (Status.PENDING, True),
            (Status.APPROVED, True),
            (Status.REJECTED, False),
            (Status.CANCELLED, False),
        ],
    )
    def test_overlaps_with_live_requests_are_refused(
        self, make_employee, cl, existing_status, blocks
    ):
        employee = make_employee()
        make_request(employee, cl, WED, THU, status=existing_status)
        overlapping = build(employee, cl, TUE, WED)
        if blocks:
            with pytest.raises(ValidationError) as error:
                overlapping.clean()
            assert "start_date" in error.value.message_dict
        else:
            overlapping.clean()

    def test_other_people_and_neighbouring_days_do_not_overlap(self, make_employee, cl):
        employee = make_employee()
        make_request(employee, cl, WED, THU)
        build(employee, cl, FRI, FRI).clean()                        # the very next day
        build(make_employee(), cl, WED, THU).clean()                 # somebody else

    def test_history_protects_the_employee_and_the_leave_type(self, make_employee, cl):
        employee = make_employee()
        make_request(employee, cl, WED, WED)
        with pytest.raises(ProtectedError):
            employee.delete()
        with pytest.raises(ProtectedError):
            cl.delete()


# ---------------------------------------------------------------------------
# Balances
# ---------------------------------------------------------------------------
class TestBalances:
    def test_a_fresh_employee_has_the_full_quota(self, make_employee, leave_types):
        employee = make_employee()
        casual = row_for(employee, "CL")
        assert casual["year"] == 2026
        assert (casual["allocated"], casual["used"], casual["pending"]) == (12, 0, 0)
        assert (casual["remaining"], casual["available"]) == (12, 12)

        unpaid = row_for(employee, "LOP")
        assert unpaid["is_unlimited"] is True
        assert unpaid["allocated"] is None and unpaid["remaining"] is None
        assert unpaid["available"] is None
        assert not LeaveBalance.objects.exists()    # reading never creates rows

    def test_used_pending_remaining_and_available(self, make_employee, cl):
        employee = make_employee()
        make_request(employee, cl, LAST_MON, LAST_WED, status=Status.APPROVED)   # 3 days
        make_request(employee, cl, THU, FRI, status=Status.PENDING)              # 2 days
        make_request(employee, cl, LAST_THU, LAST_FRI, status=Status.REJECTED)   # never counted
        make_request(employee, cl, TUE, TUE, status=Status.CANCELLED)            # never counted

        casual = row_for(employee, "CL")
        assert (casual["used"], casual["pending"]) == (3, 2)
        assert (casual["remaining"], casual["available"]) == (9, 7)
        assert services.get_used_days(employee, cl, 2026) == 3
        assert services.get_remaining_days(employee, cl, 2026) == 9
        assert services.get_available_days(employee, cl, 2026) == 7

    def test_each_calendar_year_is_separate(self, make_employee, cl):
        employee = make_employee()
        make_request(employee, cl, date(2027, 1, 4), date(2027, 1, 5), status=Status.APPROVED)
        assert row_for(employee, "CL", 2026)["used"] == 0
        assert row_for(employee, "CL", 2027)["used"] == 2

    def test_a_balance_row_overrides_the_quota(self, make_employee, cl):
        employee = make_employee()
        LeaveBalance.objects.create(employee=employee, leave_type=cl, year=2026,
                                    allocated=Decimal("20"))
        assert row_for(employee, "CL")["allocated"] == 20
        assert row_for(employee, "CL")["available"] == 20
        assert row_for(employee, "CL", 2027)["allocated"] == 12   # no row: back to the quota

    def test_unlimited_types_have_no_limits(self, make_employee, lop):
        employee = make_employee()
        assert services.get_remaining_days(employee, lop, 2026) is None
        assert services.get_available_days(employee, lop, 2026) is None
        services.check_balance(employee, lop, 2026, 999)   # no error

    def test_inactive_types_are_not_listed(self, make_employee, cl):
        cl.is_active = False
        cl.save()
        codes = {row["leave_type"].code for row in services.get_balances(make_employee())}
        assert "CL" not in codes

    def test_check_balance(self, make_employee, cl):
        employee = make_employee()
        LeaveBalance.objects.create(employee=employee, leave_type=cl, year=2026,
                                    allocated=Decimal("2"))
        services.check_balance(employee, cl, 2026, 2)   # exactly enough
        with pytest.raises(services.LeaveError, match="Not enough Casual Leave balance: 2 day"):
            services.check_balance(employee, cl, 2026, 3)

    @pytest.mark.parametrize("value, text", [(Decimal("2.0"), "2"), (Decimal("1.5"), "1.5")])
    def test_format_days(self, value, text):
        assert services.format_days(value) == text


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------
class TestSubmit:
    def test_submitting_saves_a_pending_request(self, make_employee, make_user, cl):
        employee, user = make_employee(), make_user()
        leave = services.submit_request(build(employee, cl, WED, THU), performed_by=user)
        leave.refresh_from_db()
        assert leave.status == Status.PENDING
        assert leave.days == 2
        assert leave.created_by == user and leave.updated_by == user
        # the first request of the year creates the balance row from the quota
        balance = LeaveBalance.objects.get(employee=employee, leave_type=cl, year=2026)
        assert balance.allocated == 12

    def test_unlimited_types_get_no_balance_row(self, make_employee, lop):
        leave = services.submit_request(build(make_employee(), lop, WED, THU))
        assert leave.pk
        assert not LeaveBalance.objects.exists()

    def test_pending_requests_hold_their_days(self, make_employee, cl):
        employee = make_employee()
        LeaveBalance.objects.create(employee=employee, leave_type=cl, year=2026,
                                    allocated=Decimal("3"))
        services.submit_request(build(employee, cl, WED, THU))               # 2 days, 1 left
        with pytest.raises(services.LeaveError, match="Not enough"):
            services.submit_request(build(employee, cl, date(2026, 12, 22), date(2026, 12, 23)))
        services.submit_request(build(employee, cl, date(2026, 12, 22), date(2026, 12, 22)))
        assert LeaveRequest.objects.count() == 2

    def test_asking_for_more_than_the_quota_leaves_nothing_behind(self, make_employee, cl):
        # Tuesday 15 to Thursday 31 December is 13 working days against a quota of 12
        with pytest.raises(services.LeaveError, match="Not enough Casual Leave balance: 12 day"):
            services.submit_request(build(make_employee(), cl, TUE, date(2026, 12, 31)))
        assert not LeaveRequest.objects.exists()
        assert not LeaveBalance.objects.exists()    # the balance row was rolled back too

    @pytest.mark.parametrize(
        "start, end, message",
        [
            (SAT, SUN, "no working days"),
            (date(2026, 12, 30), date(2027, 1, 4), "two calendar years"),
            (date(2026, 11, 13), date(2026, 11, 13), "more than 30 days"),
            (WED, TUE, "before the start date"),
        ],
    )
    def test_the_date_rules_are_checked_again(self, make_employee, cl, start, end, message):
        with pytest.raises(services.LeaveError, match=message):
            services.submit_request(build(make_employee(), cl, start, end))
        assert not LeaveRequest.objects.exists()

    def test_overlapping_requests_are_refused(self, make_employee, cl):
        employee = make_employee()
        make_request(employee, cl, WED, THU)
        with pytest.raises(services.LeaveError, match="already covers"):
            services.submit_request(build(employee, cl, THU, FRI))

    def test_inactive_types_and_employees_are_refused(self, make_employee, cl, sl):
        sl.is_active = False
        sl.save()
        with pytest.raises(services.LeaveError, match="can no longer be requested"):
            services.submit_request(build(make_employee(), sl, WED, THU))

        gone = make_employee(status="inactive")
        with pytest.raises(services.LeaveError, match="not active"):
            services.submit_request(build(gone, cl, WED, THU))


# ---------------------------------------------------------------------------
# Approving and rejecting
# ---------------------------------------------------------------------------
class TestApprove:
    def test_approval_records_the_decision_and_marks_attendance(
        self, make_employee, hr_user, cl
    ):
        employee = make_employee()
        leave = make_request(employee, cl, THU, NEXT_MON)    # Thursday, Friday and Monday
        assert leave.days == 3

        services.approve_request(leave, hr_user, note="Enjoy")
        leave.refresh_from_db()
        assert leave.status == Status.APPROVED
        assert leave.reviewed_by == hr_user
        assert leave.reviewed_at is not None
        assert leave.review_note == "Enjoy"
        assert leave.updated_by == hr_user
        assert leave_dates(employee) == {THU, FRI, NEXT_MON}
        assert Attendance.objects.filter(employee=employee).first().created_by == hr_user
        assert services.get_used_days(employee, cl, 2026) == 3

    def test_days_already_worked_stay_and_absences_become_leave(
        self, make_employee, hr_user, cl
    ):
        employee = make_employee()
        leave = make_request(employee, cl, LAST_TUE, LAST_WED)
        Attendance.objects.create(employee=employee, date=LAST_TUE, status="present",
                                  check_in=time(9, 30))
        Attendance.objects.create(employee=employee, date=LAST_WED, status="absent")

        services.approve_request(leave, hr_user)
        statuses = dict(
            Attendance.objects.filter(employee=employee).values_list("date", "status")
        )
        assert statuses == {LAST_TUE: "present", LAST_WED: "on_leave"}

    def test_managers_approve_their_direct_reports_only(self, scene, manager_user, hr_user):
        services.approve_request(scene.from_report, manager_user)
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.APPROVED
        with pytest.raises(services.LeaveError, match="not allowed"):
            services.approve_request(scene.from_other, manager_user)

    def test_other_managers_and_plain_employees_may_not(self, scene, make_account):
        other_manager, _ = make_account("othermgr", Role.MANAGER)
        for user in (other_manager, scene.other, scene.report):
            with pytest.raises(services.LeaveError, match="not allowed|your own"):
                services.approve_request(scene.from_report, user)
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.PENDING

    @pytest.mark.parametrize("fixture_name", ["hr_user", "manager_user"])
    def test_nobody_reviews_their_own_request(self, request, cl, fixture_name):
        user = request.getfixturevalue(fixture_name)
        own = make_request(user.employee, cl, WED, WED)
        with pytest.raises(services.LeaveError, match="your own leave request"):
            services.approve_request(own, user)
        with pytest.raises(services.LeaveError, match="your own leave request"):
            services.reject_request(own, user, "No")

    def test_a_request_is_decided_only_once(self, make_employee, hr_user, cl):
        leave = make_request(make_employee(), cl, WED, WED)
        services.approve_request(leave, hr_user)
        with pytest.raises(services.LeaveError, match="already approved"):
            services.approve_request(leave, hr_user)
        with pytest.raises(services.LeaveError, match="already approved"):
            services.reject_request(leave, hr_user, "Changed my mind")

    def test_not_enough_balance_is_refused_and_the_request_stays_pending(
        self, make_employee, hr_user, cl
    ):
        employee = make_employee()
        LeaveBalance.objects.create(employee=employee, leave_type=cl, year=2026,
                                    allocated=Decimal("2"))
        leave = make_request(employee, cl, THU, NEXT_MON)    # 3 days
        with pytest.raises(services.LeaveError, match="only 2 Casual Leave"):
            services.approve_request(leave, hr_user)
        leave.refresh_from_db()
        assert leave.status == Status.PENDING
        assert not Attendance.objects.exists()

    def test_two_pending_requests_cannot_overspend_the_balance(
        self, make_employee, hr_user, cl
    ):
        employee = make_employee()
        LeaveBalance.objects.create(employee=employee, leave_type=cl, year=2026,
                                    allocated=Decimal("3"))
        first = make_request(employee, cl, WED, THU)           # 2 days
        second = make_request(employee, cl, FRI, NEXT_MON)     # 2 days
        services.approve_request(first, hr_user)
        with pytest.raises(services.LeaveError, match="only 1 Casual Leave"):
            services.approve_request(second, hr_user)

    def test_unlimited_leave_is_approved_whatever_its_size(self, make_employee, hr_user, lop):
        leave = make_request(make_employee(), lop, LAST_MON, FRI)    # 10 days
        services.approve_request(leave, hr_user)
        leave.refresh_from_db()
        assert leave.status == Status.APPROVED

    def test_people_who_have_left_cannot_be_approved(self, make_employee, hr_user, cl):
        employee = make_employee()
        leave = make_request(employee, cl, WED, THU)
        employee.status = "inactive"
        employee.date_of_exit = TUE
        employee.save()
        with pytest.raises(services.LeaveError, match="no longer an active employee"):
            services.approve_request(leave, hr_user)


class TestReject:
    @pytest.mark.parametrize("note", ["", "   "])
    def test_a_reason_is_required(self, make_employee, hr_user, cl, note):
        leave = make_request(make_employee(), cl, WED, WED)
        with pytest.raises(services.LeaveError, match="reason"):
            services.reject_request(leave, hr_user, note)
        leave.refresh_from_db()
        assert leave.status == Status.PENDING

    def test_rejecting_records_the_decision_and_takes_no_days(
        self, make_employee, hr_user, cl
    ):
        employee = make_employee()
        leave = make_request(employee, cl, WED, THU)
        services.reject_request(leave, hr_user, "  Team is short that week  ")
        leave.refresh_from_db()
        assert leave.status == Status.REJECTED
        assert leave.review_note == "Team is short that week"
        assert leave.reviewed_by == hr_user and leave.reviewed_at is not None
        assert services.get_used_days(employee, cl, 2026) == 0
        assert not Attendance.objects.exists()


# ---------------------------------------------------------------------------
# Cancelling
# ---------------------------------------------------------------------------
class TestCancel:
    def test_the_owner_cancels_a_pending_request_even_after_it_started(
        self, make_account, cl
    ):
        user, employee = make_account("owner")
        leave = make_request(employee, cl, LAST_TUE, LAST_WED)
        services.cancel_request(leave, user)
        leave.refresh_from_db()
        assert leave.status == Status.CANCELLED
        assert leave.updated_by == user

    def test_approved_leave_can_be_cancelled_only_before_it_starts(
        self, make_account, hr_user, cl
    ):
        user, employee = make_account("owner")
        running = make_request(employee, cl, TODAY, TUE)
        services.approve_request(running, hr_user)
        with pytest.raises(services.LeaveError, match="cannot cancel"):
            services.cancel_request(running, user)

        upcoming = make_request(employee, cl, THU, THU)
        services.approve_request(upcoming, hr_user)
        services.cancel_request(upcoming, user)
        upcoming.refresh_from_db()
        assert upcoming.status == Status.CANCELLED

    def test_cancelling_approved_leave_returns_the_days_and_clears_attendance(
        self, make_account, hr_user, cl
    ):
        user, employee = make_account("owner")
        leave = make_request(employee, cl, WED, THU)
        services.approve_request(leave, hr_user)
        assert services.get_used_days(employee, cl, 2026) == 2
        assert leave_dates(employee) == {WED, THU}

        services.cancel_request(leave, user)
        assert services.get_used_days(employee, cl, 2026) == 0
        assert not Attendance.objects.filter(employee=employee).exists()

    def test_hr_can_cancel_leave_that_is_already_running(self, make_employee, hr_user, cl):
        employee = make_employee()
        leave = make_request(employee, cl, TODAY, TUE)
        services.approve_request(leave, hr_user)
        services.cancel_request(leave, hr_user)
        leave.refresh_from_db()
        assert leave.status == Status.CANCELLED
        assert not Attendance.objects.filter(employee=employee).exists()

    def test_managers_and_colleagues_cannot_cancel_it_for_someone_else(self, scene):
        for user in (scene.manager, scene.other):
            with pytest.raises(services.LeaveError, match="cannot cancel"):
                services.cancel_request(scene.from_report, user)
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.PENDING

    @pytest.mark.parametrize("status", [Status.REJECTED, Status.CANCELLED])
    def test_finished_requests_cannot_be_cancelled(self, make_account, cl, status):
        user, employee = make_account("owner")
        leave = make_request(employee, cl, WED, WED, status=status)
        with pytest.raises(services.LeaveError, match=f"already {status}"):
            services.cancel_request(leave, user)


# ---------------------------------------------------------------------------
# Who may do what, and who sees what
# ---------------------------------------------------------------------------
class TestPermissionRules:
    def test_can_review(self, scene, hr_user, site_admin, make_account, cl):
        pending = scene.from_report
        other_manager, _ = make_account("othermgr", Role.MANAGER)

        assert services.can_review(hr_user, pending)
        assert services.can_review(site_admin, pending)
        assert services.can_review(scene.manager, pending)            # their direct report
        assert not services.can_review(other_manager, pending)
        assert not services.can_review(scene.report, pending)         # the owner, and no reviewer
        assert not services.can_review(scene.other, pending)
        assert not services.can_review(scene.manager, scene.from_other)  # not a report
        assert not services.can_review(scene.manager, scene.own)         # their own

        decided = make_request(scene.report_emp, cl, THU, THU, status=Status.APPROVED)
        assert not services.can_review(hr_user, decided)

    def test_can_cancel(self, scene, hr_user, site_admin, cl):
        pending = scene.from_report
        assert services.can_cancel(scene.report, pending)             # the owner
        assert services.can_cancel(hr_user, pending)
        assert services.can_cancel(site_admin, pending)
        assert not services.can_cancel(scene.manager, pending)        # not even their manager
        assert not services.can_cancel(scene.other, pending)

        rejected = make_request(scene.report_emp, cl, THU, THU, status=Status.REJECTED)
        assert not services.can_cancel(hr_user, rejected)


class TestVisibility:
    def test_each_role_sees_its_own_scope(self, scene, hr_user, site_admin):
        def seen(user):
            return set(services.leaves_visible_to(user).values_list("pk", flat=True))

        everything = {scene.own.pk, scene.from_report.pk, scene.from_other.pk}
        assert seen(hr_user) == everything
        assert seen(site_admin) == everything
        # a manager sees their own and their reports', but a colleague in the same department stays hidden
        assert seen(scene.manager) == {scene.own.pk, scene.from_report.pk}
        assert seen(scene.report) == {scene.from_report.pk}
        assert seen(scene.other) == {scene.from_other.pk}

    def test_people_without_an_employee_record_see_nothing(self, scene, make_user):
        assert not services.leaves_visible_to(make_user("ghost")).exists()
        assert not services.leaves_visible_to(AnonymousUser()).exists()

    def test_reviewable_requests(self, scene, hr_user, cl):
        make_request(scene.report_emp, cl, TUE, TUE, status=Status.APPROVED)   # already decided

        def reviewable(user):
            return set(services.reviewable_by(user).values_list("pk", flat=True))

        assert reviewable(scene.manager) == {scene.from_report.pk}      # not their own request
        assert reviewable(hr_user) == {
            scene.own.pk, scene.from_report.pk, scene.from_other.pk
        }
        assert reviewable(scene.report) == set()                        # plain employees review nothing

        own = make_request(hr_user.employee, cl, THU, THU)
        assert own.pk not in reviewable(hr_user)


class TestFilters:
    def test_filters(self, scene, hr_user, sl):
        LeaveRequest.objects.filter(pk=scene.from_other.pk).update(status=Status.APPROVED)
        visible = services.leaves_visible_to(hr_user)

        def found(**criteria):
            queryset = services.filter_requests(visible, hr_user, **criteria)
            return set(queryset.values_list("pk", flat=True))

        own, report, other = scene.own.pk, scene.from_report.pk, scene.from_other.pk
        assert found(q="asha") == {report}
        assert found(q=scene.other_emp.employee_id) == {other}
        assert found(status="approved") == {other}
        assert found(leave_type=sl) == {other}
        assert found(scope="mine") == set()                    # HR has no requests of their own
        assert found(scope="review") == {own, report}          # the approved one is decided
        # a request matches when it overlaps the chosen range
        assert found(date_from=date(2026, 12, 16)) == {report, other}
        assert found(date_to=date(2026, 12, 16)) == {own, report}
        assert found(date_from=THU, date_to=THU) == {report}

    def test_scope_mine_and_review_for_a_manager(self, scene):
        visible = services.leaves_visible_to(scene.manager)

        def found(**criteria):
            queryset = services.filter_requests(visible, scene.manager, **criteria)
            return set(queryset.values_list("pk", flat=True))

        assert found(scope="mine") == {scene.own.pk}
        assert found(scope="review") == {scene.from_report.pk}

    def test_scope_mine_for_a_login_without_an_employee(self, make_user, scene):
        queryset = services.filter_requests(
            LeaveRequest.objects.all(), make_user("ghost"), scope="mine"
        )
        assert not queryset.exists()


class TestStats:
    def test_leave_stats(self, scene, cl):
        make_request(scene.report_emp, cl, TODAY, TUE, status=Status.APPROVED)   # on leave today
        assert services.get_leave_stats(scene.manager) == {
            "pending_review": 1, "on_leave_today": 1, "my_pending": 1,
        }
        assert services.get_leave_stats(scene.other) == {
            "pending_review": 0, "on_leave_today": 0, "my_pending": 1,
        }

    def test_a_login_without_an_employee_reviews_but_has_no_requests(self, scene, site_admin):
        stats = services.get_leave_stats(site_admin)
        assert stats["pending_review"] == 3
        assert stats["my_pending"] == 0


class TestPayrollHelpers:
    def test_unpaid_leave_is_split_across_months(self, make_employee, cl, lop):
        employee = make_employee()
        make_request(employee, lop, date(2026, 11, 30), date(2026, 12, 2), status=Status.APPROVED)
        make_request(employee, cl, LAST_MON, LAST_MON, status=Status.APPROVED)     # paid leave
        make_request(employee, lop, LAST_THU, LAST_THU, status=Status.PENDING)     # not decided
        make_request(employee, lop, LAST_FRI, LAST_FRI, status=Status.REJECTED)
        make_request(make_employee(), lop, LAST_WED, LAST_WED, status=Status.APPROVED)  # someone else

        assert services.get_unpaid_leave_days(employee, 2026, 11) == 1
        assert services.get_unpaid_leave_days(employee, 2026, 12) == 2
        assert services.get_unpaid_leave_days(employee, 2026, 10) == 0


class TestDefaultLeaveTypes:
    def test_the_defaults_are_created_once(self):
        assert services.create_default_leave_types() == 4
        assert services.create_default_leave_types() == 0

        types = {leave_type.code: leave_type for leave_type in LeaveType.objects.all()}
        assert set(types) == {"CL", "SL", "EL", "LOP"}
        assert (types["CL"].annual_quota, types["SL"].annual_quota) == (12, 12)
        assert types["EL"].annual_quota == 15
        assert types["LOP"].is_unlimited and not types["LOP"].is_paid

    def test_running_it_again_keeps_edited_quotas(self):
        services.create_default_leave_types()
        casual = LeaveType.objects.get(code="CL")
        casual.annual_quota = Decimal("20")
        casual.save()
        services.create_default_leave_types()
        casual.refresh_from_db()
        assert casual.annual_quota == 20


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------
class TestLeaveRequestForm:
    def test_a_valid_request(self, make_employee, cl):
        employee = make_employee()
        form = LeaveRequestForm(data=apply_data(cl, WED, THU), employee=employee)
        assert form.is_valid(), form.errors
        assert form.instance.employee == employee

    def test_only_active_leave_types_are_offered(self, make_employee, cl, sl):
        cl.is_active = False
        cl.save()
        form = LeaveRequestForm(data=apply_data(cl, WED, THU), employee=make_employee())
        offered = set(form.fields["leave_type"].queryset)
        assert cl not in offered and sl in offered
        assert not form.is_valid()
        assert "leave_type" in form.errors

    def test_options_show_the_days_left(self, make_employee, cl, lop):
        employee = make_employee()
        make_request(employee, cl, WED, THU)      # two pending days are held back
        field = LeaveRequestForm(employee=employee).fields["leave_type"]
        assert field.label_from_instance(cl) == "Casual Leave - 10 day(s) left in 2026"
        assert field.label_from_instance(lop) == "Unpaid Leave (no limit)"

    @pytest.mark.parametrize(
        "start, end, field",
        [
            (WED, TUE, "end_date"),
            (date(2026, 12, 30), date(2027, 1, 4), "end_date"),
            (SAT, SUN, "end_date"),
            (date(2026, 11, 13), date(2026, 11, 13), "start_date"),
        ],
    )
    def test_date_rules(self, make_employee, cl, start, end, field):
        form = LeaveRequestForm(data=apply_data(cl, start, end), employee=make_employee())
        assert not form.is_valid()
        assert field in form.errors

    def test_overlap_is_reported_on_the_start_date(self, make_employee, cl):
        employee = make_employee()
        make_request(employee, cl, WED, THU)
        form = LeaveRequestForm(data=apply_data(cl, WED, WED), employee=employee)
        assert not form.is_valid()
        assert "start_date" in form.errors

    def test_not_enough_balance_is_reported_on_the_leave_type(self, make_employee, cl):
        employee = make_employee()
        LeaveBalance.objects.create(employee=employee, leave_type=cl, year=2026,
                                    allocated=Decimal("1"))
        form = LeaveRequestForm(data=apply_data(cl, WED, THU), employee=employee)
        assert not form.is_valid()
        assert "Not enough Casual Leave balance" in " ".join(form.errors["leave_type"])

    def test_unlimited_leave_is_not_checked_against_a_balance(self, make_employee, lop):
        form = LeaveRequestForm(data=apply_data(lop, LAST_MON, FRI), employee=make_employee())
        assert form.is_valid(), form.errors

    def test_a_reason_is_required(self, make_employee, cl):
        form = LeaveRequestForm(data=apply_data(cl, WED, THU, reason=""), employee=make_employee())
        assert not form.is_valid()
        assert "reason" in form.errors


class TestReviewAndFilterForms:
    def test_rejecting_needs_a_note(self):
        for note in ("", "   "):
            form = LeaveReviewForm(data={"action": "reject", "review_note": note})
            assert not form.is_valid()
            assert "review_note" in form.errors

    def test_approving_needs_no_note(self):
        form = LeaveReviewForm(data={"action": "approve"})
        assert form.is_valid(), form.errors

    def test_unknown_actions_are_refused(self):
        form = LeaveReviewForm(data={"action": "delete", "review_note": "x"})
        assert not form.is_valid()
        assert "action" in form.errors

    def test_filter_form(self):
        assert LeaveFilterForm(data={}).is_valid()
        assert LeaveFilterForm(data={"scope": "review", "status": "pending"}).is_valid()
        assert not LeaveFilterForm(data={"scope": "everyone"}).is_valid()
        assert not LeaveFilterForm(data={"status": "bogus"}).is_valid()

        reversed_range = LeaveFilterForm(data={"date_from": "2026-12-10", "date_to": "2026-12-01"})
        assert not reversed_range.is_valid()
        assert "date_to" in reversed_range.errors


# ---------------------------------------------------------------------------
# The list page
# ---------------------------------------------------------------------------
class TestLeaveListView:
    @pytest.mark.parametrize("url_name", ["leaves:list", "leaves:create"])
    def test_anonymous_visitors_are_sent_to_the_login_page(self, client, url_name):
        response = client.get(reverse(url_name))
        assert response.status_code == 302
        assert response.url.startswith(reverse("login"))

    def test_each_role_sees_its_own_scope(self, client_for, scene, hr_user, site_admin):
        def shown(user):
            response = client_for(user).get(reverse("leaves:list"))
            assert response.status_code == 200
            return {leave.pk for leave in response.context["leave_requests"]}

        everything = {scene.own.pk, scene.from_report.pk, scene.from_other.pk}
        assert shown(hr_user) == everything
        assert shown(site_admin) == everything
        assert shown(scene.manager) == {scene.own.pk, scene.from_report.pk}
        assert shown(scene.report) == {scene.from_report.pk}
        assert shown(scene.other) == {scene.from_other.pk}

    def test_rows_carry_the_buttons_the_user_may_use(self, client_for, scene, hr_user):
        def rows(user):
            response = client_for(user).get(reverse("leaves:list"))
            return {leave.pk: leave for leave in response.context["leave_requests"]}

        as_hr = rows(hr_user)[scene.from_report.pk]
        assert as_hr.can_review and as_hr.can_cancel

        as_owner = rows(scene.report)[scene.from_report.pk]
        assert not as_owner.can_review and as_owner.can_cancel

        as_manager = rows(scene.manager)
        assert as_manager[scene.from_report.pk].can_review
        assert not as_manager[scene.from_report.pk].can_cancel
        assert not as_manager[scene.own.pk].can_review       # never your own
        assert as_manager[scene.own.pk].can_cancel

    def test_header_numbers(self, client_for, scene):
        response = client_for(scene.manager).get(reverse("leaves:list"))
        assert response.context["my_employee"] == scene.manager_emp
        assert response.context["pending_review_count"] == 1
        assert response.context["status_counts"]["pending"] == 2
        assert len(response.context["balances"]) == 4     # CL, SL, EL and LOP

    def test_status_counts_cover_every_matching_request(
        self, client_for, hr_user, make_employee, cl
    ):
        employee = make_employee()
        make_request(employee, cl, LAST_MON, LAST_MON, status=Status.PENDING)
        make_request(employee, cl, LAST_TUE, LAST_TUE, status=Status.APPROVED)
        make_request(employee, cl, LAST_WED, LAST_WED, status=Status.APPROVED)
        make_request(employee, cl, LAST_THU, LAST_THU, status=Status.REJECTED)
        make_request(employee, cl, LAST_FRI, LAST_FRI, status=Status.CANCELLED)
        counts = client_for(hr_user).get(reverse("leaves:list")).context["status_counts"]
        assert counts == {"pending": 1, "approved": 2, "rejected": 1, "cancelled": 1}

    def test_a_login_without_an_employee_can_still_look(self, client_for, site_admin, scene):
        response = client_for(site_admin).get(reverse("leaves:list"))
        assert response.status_code == 200
        assert response.context["my_employee"] is None
        assert response.context["balances"] == []
        assert len(response.context["leave_requests"]) == 3

    def test_filters(self, client_for, scene, hr_user, sl):
        LeaveRequest.objects.filter(pk=scene.from_other.pk).update(status=Status.APPROVED)

        def shown(user, **params):
            response = client_for(user).get(reverse("leaves:list"), params)
            assert response.status_code == 200
            return {leave.pk for leave in response.context["leave_requests"]}

        own, report, other = scene.own.pk, scene.from_report.pk, scene.from_other.pk
        assert shown(hr_user, status="approved") == {other}
        assert shown(hr_user, q="asha") == {report}
        assert shown(hr_user, leave_type=sl.pk) == {other}
        assert shown(scene.manager, scope="mine") == {own}
        assert shown(scene.manager, scope="review") == {report}
        assert shown(hr_user, scope="review") == {own, report}

    def test_an_invalid_filter_lists_everything_and_shows_the_error(
        self, client_for, scene, hr_user
    ):
        response = client_for(hr_user).get(
            reverse("leaves:list"), {"date_from": "2026-12-20", "date_to": "2026-12-01"}
        )
        assert response.status_code == 200
        assert "date_to" in response.context["filter_form"].errors
        assert len(response.context["leave_requests"]) == 3

    def test_pages_hold_fifteen_requests(self, client_for, hr_user, make_employee, cl):
        employee = make_employee()
        for _ in range(16):
            make_request(employee, cl, WED, WED)
        client = client_for(hr_user)
        first = client.get(reverse("leaves:list"))
        assert first.context["page_obj"].paginator.count == 16
        assert len(first.context["leave_requests"]) == 15
        assert len(client.get(reverse("leaves:list"), {"page": 2}).context["leave_requests"]) == 1


# ---------------------------------------------------------------------------
# The detail page
# ---------------------------------------------------------------------------
class TestLeaveDetailView:
    def test_the_owner_sees_cancel_but_not_review(self, client_for, scene):
        leave = scene.from_report
        response = client_for(scene.report).get(leave.get_absolute_url())
        assert response.status_code == 200
        assert response.context["is_own_request"] is True
        assert response.context["can_cancel"] and not response.context["can_review"]
        content = response.content.decode()
        assert reverse("leaves:cancel", args=[leave.pk]) in content
        assert reverse("leaves:review", args=[leave.pk]) not in content

    @pytest.mark.parametrize("fixture_name", ["hr_user", "manager_user"])
    def test_reviewers_get_the_review_button(self, request, client_for, scene, fixture_name):
        user = request.getfixturevalue(fixture_name)
        leave = scene.from_report
        response = client_for(user).get(leave.get_absolute_url())
        assert response.status_code == 200
        assert response.context["can_review"]
        assert reverse("leaves:review", args=[leave.pk]) in response.content.decode()
        assert len(response.context["balances"]) == 4

    def test_requests_outside_your_scope_give_a_404(self, client_for, scene):
        assert client_for(scene.other).get(scene.from_report.get_absolute_url()).status_code == 404
        # a colleague in the manager's department is still out of scope for the manager
        assert client_for(scene.manager).get(scene.from_other.get_absolute_url()).status_code == 404

    @pytest.mark.parametrize(
        "status, snippet",
        [
            (Status.PENDING, b"waiting for review"),
            (Status.APPROVED, b"<strong>Approved</strong>"),
            (Status.REJECTED, b"<strong>Rejected</strong>"),
            (Status.CANCELLED, b"<strong>Cancelled</strong>"),
        ],
    )
    def test_the_banner_shows_where_the_request_stands(
        self, client_for, hr_user, make_employee, cl, status, snippet
    ):
        leave = make_request(make_employee(), cl, WED, WED, status=status)
        response = client_for(hr_user).get(leave.get_absolute_url())
        assert response.status_code == 200
        assert snippet in response.content


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------
class TestApplyView:
    def test_the_page_opens_with_balances(self, client_for, worker_user, leave_types):
        response = client_for(worker_user).get(reverse("leaves:create"))
        assert response.status_code == 200
        assert isinstance(response.context["form"], LeaveRequestForm)
        assert len(response.context["balances"]) == 4

    def test_the_page_explains_when_no_leave_types_exist(self, client_for, worker_user):
        response = client_for(worker_user).get(reverse("leaves:create"))
        assert response.status_code == 200
        assert b"No leave types are available" in response.content

    def test_a_login_without_an_employee_is_sent_back(self, client_for, site_admin, cl, flash):
        client = client_for(site_admin)
        response = client.get(reverse("leaves:create"))
        assert response.status_code == 302
        assert response.url == reverse("leaves:list")
        assert any("No employee record" in message for message in flash(response))

        posted = client.post(reverse("leaves:create"), apply_data(cl, WED, THU))
        assert posted.status_code == 302
        assert not LeaveRequest.objects.exists()

    def test_applying_creates_a_pending_request(self, client_for, worker_user, cl, flash):
        response = client_for(worker_user).post(
            reverse("leaves:create"), apply_data(cl, FRI, NEXT_MON)    # Friday and Monday
        )
        leave = LeaveRequest.objects.get()
        assert response.status_code == 302
        assert response.url == leave.get_absolute_url()
        assert (leave.status, leave.days) == (Status.PENDING, 2)
        assert leave.employee == worker_user.employee
        assert leave.created_by == worker_user
        assert any("submitted for approval" in message for message in flash(response))
        assert LeaveBalance.objects.get(
            employee=leave.employee, leave_type=cl, year=2026
        ).allocated == 12

    def test_the_employee_cannot_be_chosen_in_the_request(
        self, client_for, worker_user, make_employee, cl
    ):
        other = make_employee()
        data = {**apply_data(cl, WED, THU), "employee": other.pk}
        client_for(worker_user).post(reverse("leaves:create"), data)
        assert LeaveRequest.objects.get().employee == worker_user.employee

    def test_unpaid_leave_is_not_limited_by_a_balance(self, client_for, worker_user, lop):
        client_for(worker_user).post(
            reverse("leaves:create"), apply_data(lop, NEXT_MON, date(2026, 12, 31))
        )
        leave = LeaveRequest.objects.get()
        assert leave.days == 9
        assert not LeaveBalance.objects.exists()

    def test_an_overlapping_request_is_shown_as_a_form_error(
        self, client_for, worker_user, cl
    ):
        make_request(worker_user.employee, cl, WED, THU)
        response = client_for(worker_user).post(reverse("leaves:create"), apply_data(cl, THU, FRI))
        assert response.status_code == 200
        assert "start_date" in response.context["form"].errors
        assert LeaveRequest.objects.count() == 1

    def test_asking_for_more_than_the_balance_is_a_form_error(self, client_for, worker_user, cl):
        response = client_for(worker_user).post(
            reverse("leaves:create"), apply_data(cl, TUE, date(2026, 12, 31))   # 13 days, quota 12
        )
        assert response.status_code == 200
        assert "leave_type" in response.context["form"].errors
        assert not LeaveRequest.objects.exists()

    def test_refusals_from_the_service_land_in_the_non_field_errors(
        self, client_for, make_account, cl
    ):
        user, _ = make_account("gone", status="inactive")
        response = client_for(user).post(reverse("leaves:create"), apply_data(cl, WED, THU))
        assert response.status_code == 200
        assert any("not active" in error for error in response.context["form"].non_field_errors())
        assert not LeaveRequest.objects.exists()


# ---------------------------------------------------------------------------
# Approving and rejecting through the review page
# ---------------------------------------------------------------------------
class TestReviewView:
    @staticmethod
    def url(leave):
        return reverse("leaves:review", args=[leave.pk])

    @pytest.mark.parametrize("fixture_name", ["hr_user", "manager_user"])
    def test_reviewers_open_the_page(self, request, client_for, scene, fixture_name):
        user = request.getfixturevalue(fixture_name)
        response = client_for(user).get(self.url(scene.from_report))
        assert response.status_code == 200
        assert response.context["leave_request"] == scene.from_report
        assert len(response.context["balances"]) == 4
        # the two buttons are what LeaveReviewForm.action expects
        assert b'value="approve"' in response.content
        assert b'value="reject"' in response.content

    def test_the_owner_is_turned_away(self, client_for, scene, flash):
        response = client_for(scene.report).get(self.url(scene.from_report))
        assert response.status_code == 302
        assert response.url == scene.from_report.get_absolute_url()
        assert any("your own" in message for message in flash(response))

    def test_hr_cannot_review_their_own_request(self, client_for, hr_user, cl, flash):
        own = make_request(hr_user.employee, cl, WED, WED)
        response = client_for(hr_user).post(self.url(own), {"action": "approve"})
        assert response.url == own.get_absolute_url()
        assert any("your own" in message for message in flash(response))
        own.refresh_from_db()
        assert own.status == Status.PENDING

    def test_people_outside_the_scope_get_a_404(self, client_for, scene):
        assert client_for(scene.other).get(self.url(scene.from_report)).status_code == 404
        assert client_for(scene.manager).get(self.url(scene.from_other)).status_code == 404

    def test_an_already_decided_request_is_redirected(self, client_for, scene, hr_user, flash):
        services.approve_request(scene.from_report, hr_user)
        response = client_for(hr_user).get(self.url(scene.from_report))
        assert response.status_code == 302
        assert response.url == scene.from_report.get_absolute_url()
        assert any("already approved" in message for message in flash(response))

    def test_approving(self, client_for, scene, flash):
        response = client_for(scene.manager).post(
            self.url(scene.from_report), {"action": "approve", "review_note": "Enjoy"}
        )
        assert response.status_code == 302
        assert response.url == f"{reverse('leaves:list')}?scope=review"
        assert any("was approved" in message for message in flash(response))

        leave = LeaveRequest.objects.get(pk=scene.from_report.pk)
        assert leave.status == Status.APPROVED
        assert leave.reviewed_by == scene.manager
        assert leave.review_note == "Enjoy"
        assert leave_dates(scene.report_emp) == {WED, THU}

    def test_rejecting_needs_a_reason(self, client_for, scene, hr_user, flash):
        client = client_for(hr_user)
        empty = client.post(self.url(scene.from_report), {"action": "reject", "review_note": ""})
        assert empty.status_code == 200
        assert "review_note" in empty.context["form"].errors
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.PENDING

        response = client.post(
            self.url(scene.from_report), {"action": "reject", "review_note": "Team is short"}
        )
        assert response.status_code == 302
        assert any("was rejected" in message for message in flash(response))
        leave = LeaveRequest.objects.get(pk=scene.from_report.pk)
        assert (leave.status, leave.review_note) == (Status.REJECTED, "Team is short")
        assert not Attendance.objects.exists()

    def test_not_enough_balance_comes_back_as_a_message(self, client_for, scene, hr_user, cl, flash):
        LeaveBalance.objects.create(employee=scene.report_emp, leave_type=cl, year=2026,
                                    allocated=Decimal("1"))
        response = client_for(hr_user).post(self.url(scene.from_report), {"action": "approve"})
        assert response.status_code == 302
        assert response.url == scene.from_report.get_absolute_url()
        assert any("has only 1 Casual Leave" in message for message in flash(response))
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.PENDING

    def test_a_second_decision_is_refused(self, client_for, scene, hr_user, flash):
        client = client_for(hr_user)
        client.post(self.url(scene.from_report), {"action": "approve"})
        again = client.post(self.url(scene.from_report), {"action": "reject", "review_note": "No"})
        assert again.url == scene.from_report.get_absolute_url()
        assert any("already approved" in message for message in flash(again))
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.APPROVED

    def test_an_unknown_action_is_redisplayed(self, client_for, scene, hr_user):
        response = client_for(hr_user).post(self.url(scene.from_report), {"action": "hack"})
        assert response.status_code == 200
        assert "action" in response.context["form"].errors
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.PENDING

    def test_plain_employees_cannot_approve_their_own_request_by_posting(
        self, client_for, scene, flash
    ):
        response = client_for(scene.report).post(self.url(scene.from_report), {"action": "approve"})
        assert response.status_code == 302
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.PENDING


# ---------------------------------------------------------------------------
# Cancelling through the button
# ---------------------------------------------------------------------------
class TestCancelView:
    @staticmethod
    def url(leave):
        return reverse("leaves:cancel", args=[leave.pk])

    def test_cancelling_is_post_only(self, client_for, scene):
        assert client_for(scene.report).get(self.url(scene.from_report)).status_code == 405

    def test_the_owner_cancels_a_pending_request(self, client_for, scene, flash):
        response = client_for(scene.report).post(self.url(scene.from_report))
        assert response.status_code == 302
        assert response.url == scene.from_report.get_absolute_url()
        assert any("was cancelled" in message for message in flash(response))
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.CANCELLED

    def test_a_manager_cannot_cancel_a_reports_request(self, client_for, scene, flash):
        response = client_for(scene.manager).post(self.url(scene.from_report))
        assert response.status_code == 302
        assert any("cannot cancel" in message for message in flash(response))
        assert LeaveRequest.objects.get(pk=scene.from_report.pk).status == Status.PENDING

    def test_requests_outside_the_scope_give_a_404(self, client_for, scene):
        assert client_for(scene.other).post(self.url(scene.from_report)).status_code == 404

    def test_hr_cancels_running_leave(self, client_for, scene, hr_user, cl):
        leave = make_request(scene.report_emp, cl, TODAY, TUE)
        services.approve_request(leave, hr_user)
        assert leave_dates(scene.report_emp) == {TODAY, TUE}

        response = client_for(hr_user).post(self.url(leave))
        assert response.status_code == 302
        leave.refresh_from_db()
        assert leave.status == Status.CANCELLED
        assert leave_dates(scene.report_emp) == set()

    def test_cancelling_twice_is_reported(self, client_for, scene, flash):
        client = client_for(scene.report)
        client.post(self.url(scene.from_report))
        again = client.post(self.url(scene.from_report))
        assert any("already cancelled" in message for message in flash(again))


# ---------------------------------------------------------------------------
# Admin site
# ---------------------------------------------------------------------------
class TestAdmin:
    @staticmethod
    def run_action(client, action, *leaves):
        return client.post(
            reverse("admin:leaves_leaverequest_changelist"),
            {"action": action, "_selected_action": [leave.pk for leave in leaves], "index": 0},
        )

    def test_the_pages_open(self, client_for, site_admin, scene, cl):
        LeaveBalance.objects.create(employee=scene.report_emp, leave_type=cl, year=2026,
                                    allocated=Decimal("12"))
        client = client_for(site_admin)
        for name in (
            "admin:leaves_leavetype_changelist",
            "admin:leaves_leavebalance_changelist",
            "admin:leaves_leaverequest_changelist",
        ):
            assert client.get(reverse(name)).status_code == 200
        change = reverse("admin:leaves_leaverequest_change", args=[scene.from_report.pk])
        assert client.get(change).status_code == 200

    def test_the_approve_action_uses_the_normal_workflow(self, client_for, site_admin, scene, flash):
        response = self.run_action(client_for(site_admin), "approve_requests", scene.from_report)
        assert response.status_code == 302
        assert any("1 request(s) approved, 0 skipped" in message for message in flash(response))
        leave = LeaveRequest.objects.get(pk=scene.from_report.pk)
        assert leave.status == Status.APPROVED
        assert leave.reviewed_by == site_admin
        assert leave_dates(scene.report_emp) == {WED, THU}

    def test_the_reject_and_cancel_actions(self, client_for, site_admin, scene):
        client = client_for(site_admin)
        self.run_action(client, "reject_requests", scene.from_report)
        rejected = LeaveRequest.objects.get(pk=scene.from_report.pk)
        assert rejected.status == Status.REJECTED
        assert rejected.review_note == "Rejected from the admin site."

        self.run_action(client, "cancel_requests", scene.from_other)
        assert LeaveRequest.objects.get(pk=scene.from_other.pk).status == Status.CANCELLED

    def test_requests_that_cannot_be_decided_are_skipped(
        self, client_for, site_admin, scene, hr_user, flash
    ):
        services.approve_request(scene.from_report, hr_user)
        response = self.run_action(
            client_for(site_admin), "approve_requests", scene.from_report, scene.from_other
        )
        assert any("1 request(s) approved, 1 skipped" in message for message in flash(response))


# ---------------------------------------------------------------------------
# One request from start to finish
# ---------------------------------------------------------------------------
class TestWholeFlow:
    def test_apply_approve_and_cancel(self, client_for, worker_user, hr_user, cl):
        employee = worker_user.employee

        # 1. the employee applies
        response = client_for(worker_user).post(
            reverse("leaves:create"), apply_data(cl, WED, THU), follow=True
        )
        assert response.status_code == 200
        leave = LeaveRequest.objects.get()
        assert response.redirect_chain[-1][0] == leave.get_absolute_url()
        assert row_for(employee, "CL")["available"] == 10         # two days are held back
        assert row_for(employee, "CL")["pending"] == 2

        # 2. HR approves
        response = client_for(hr_user).post(
            reverse("leaves:review", args=[leave.pk]),
            {"action": "approve", "review_note": "Approved"},
        )
        assert response.status_code == 302
        leave.refresh_from_db()
        assert leave.status == Status.APPROVED
        assert leave_dates(employee) == {WED, THU}
        assert row_for(employee, "CL")["used"] == 2
        assert row_for(employee, "CL")["available"] == 10

        # 3. the employee cancels before it starts
        response = client_for(worker_user).post(reverse("leaves:cancel", args=[leave.pk]))
        assert response.status_code == 302
        leave.refresh_from_db()
        assert leave.status == Status.CANCELLED
        assert leave_dates(employee) == set()
        assert row_for(employee, "CL")["used"] == 0
        assert row_for(employee, "CL")["available"] == 12