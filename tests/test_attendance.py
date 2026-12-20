"""Attendance model, punch-in/out rules, bulk actions, monthly numbers, forms and views."""
import csv
import io
from datetime import date, time
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.urls import reverse

from apps.attendance import services
from apps.attendance.forms import (
    AttendanceFilterForm,
    AttendanceForm,
    AttendanceReportForm,
)
from apps.attendance.models import Attendance
from apps.core.models import Role
from apps.core.utils import count_working_days, get_month_range
from apps.employees.models import Employee

pytestmark = pytest.mark.django_db

TODAY = date(2026, 12, 14)      # Monday, the frozen clock
LAST_MON = date(2026, 12, 7)
LAST_THU = date(2026, 12, 10)
LAST_FRI = date(2026, 12, 11)
LAST_SAT = date(2026, 12, 12)
TOMORROW = date(2026, 12, 15)


def make_record(employee, day, status=Attendance.Status.PRESENT, check_in=None, check_out=None, **extra):
    return Attendance.objects.create(
        employee=employee, date=day, status=status, check_in=check_in, check_out=check_out, **extra
    )


def entry(employee, **overrides):
    """A complete, valid payload for AttendanceForm and the add / edit views."""
    data = {
        "employee": employee.pk, "date": "2026-12-11", "status": "present",
        "check_in": "09:30", "check_out": "18:00", "notes": "",
    }
    data.update(overrides)
    return data


def csv_rows(response):
    assert response.status_code == 200
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))


# ---------------------------------------------------------------------------
# Helpers from core.utils that attendance, leave and payroll all rely on
# ---------------------------------------------------------------------------
class TestWorkingDayHelpers:
    def test_count_working_days(self):
        assert count_working_days(LAST_MON, date(2026, 12, 13)) == 5   # Mon to Sun
        assert count_working_days(LAST_SAT, date(2026, 12, 13)) == 0   # a weekend
        assert count_working_days(LAST_MON, LAST_MON) == 1
        assert count_working_days(LAST_FRI, LAST_MON) == 0             # reversed range
        assert count_working_days(LAST_MON, LAST_FRI, holidays=[LAST_THU]) == 4

    def test_month_ranges(self):
        assert get_month_range(2026, 2) == (date(2026, 2, 1), date(2026, 2, 28))
        assert get_month_range(2028, 2)[1] == date(2028, 2, 29)
        assert count_working_days(*get_month_range(2026, 11)) == 21
        assert count_working_days(*get_month_range(2026, 12)) == 23


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
class TestAttendanceModel:
    @pytest.mark.parametrize(
        "start, end, expected",
        [
            (time(9, 30), time(18, 0), Decimal("8.50")),
            (time(9, 0), time(9, 20), Decimal("0.33")),
            (time(18, 0), time(9, 0), Decimal("0.00")),
            (None, time(18, 0), Decimal("0.00")),
            (time(9, 0), None, Decimal("0.00")),
        ],
    )
    def test_hours_are_calculated_from_the_times(self, start, end, expected):
        assert Attendance.calculate_hours(start, end) == expected

    def test_save_fills_in_the_hours(self, make_employee):
        record = make_record(make_employee(), LAST_FRI, check_in=time(9, 30), check_out=time(18, 0))
        record.refresh_from_db()
        assert record.work_hours == Decimal("8.50")
        assert record.work_duration == "8h 30m"

    def test_one_record_per_employee_per_day(self, make_employee):
        employee = make_employee()
        make_record(employee, LAST_FRI, check_in=time(9, 30))
        with pytest.raises(IntegrityError), transaction.atomic():
            make_record(employee, LAST_FRI, check_in=time(10, 0))

    def test_an_open_check_in_is_incomplete_only_after_the_day_ends(self, make_employee):
        employee = make_employee()
        assert make_record(employee, LAST_FRI, check_in=time(9, 30)).is_incomplete
        assert not make_record(employee, TODAY, check_in=time(9, 30)).is_incomplete

    def test_attendance_history_protects_the_employee(self, make_employee):
        employee = make_employee()
        make_record(employee, LAST_FRI, check_in=time(9, 30))
        with pytest.raises(ProtectedError):
            employee.delete()

    @pytest.mark.parametrize(
        "kwargs, field",
        [
            ({"status": "absent", "check_in": time(9, 30)}, "status"),
            ({"status": "present"}, "check_in"),
            ({"status": "present", "check_in": time(18, 0), "check_out": time(9, 0)}, "check_out"),
            ({"status": "present", "check_in": time(9, 30), "date": TOMORROW}, "date"),
        ],
    )
    def test_clean_rejects_inconsistent_records(self, make_employee, kwargs, field):
        values = {"date": LAST_FRI, **kwargs}
        record = Attendance(employee=make_employee(), **values)
        with pytest.raises(ValidationError) as error:
            record.clean()
        assert field in error.value.message_dict

    def test_leave_may_be_recorded_ahead_of_time(self, make_employee):
        Attendance(employee=make_employee(), date=TOMORROW, status="on_leave").clean()  # no error

    def test_dates_outside_employment_are_refused(self, make_employee):
        newcomer = make_employee(date_of_joining=date(2026, 12, 10))
        with pytest.raises(ValidationError) as error:
            Attendance(employee=newcomer, date=LAST_MON, status="present", check_in=time(9, 30)).clean()
        assert "date" in error.value.message_dict

        leaver = make_employee(status="inactive", date_of_exit=date(2026, 12, 1))
        with pytest.raises(ValidationError) as error:
            Attendance(employee=leaver, date=LAST_MON, status="present", check_in=time(9, 30)).clean()
        assert "date" in error.value.message_dict


# ---------------------------------------------------------------------------
# Status rules
# ---------------------------------------------------------------------------
class TestStatusRules:
    @pytest.mark.parametrize(
        "arrival, expected",
        [
            (time(9, 30), "present"),
            (time(9, 45), "present"),   # the 15-minute grace period
            (time(9, 46), "late"),
            (time(11, 0), "late"),
        ],
    )
    def test_arrival_status(self, arrival, expected):
        assert services.arrival_status(arrival) == expected

    @pytest.mark.parametrize(
        "start, end, expected",
        [
            (time(9, 30), time(18, 0), "present"),
            (time(10, 0), time(18, 0), "late"),
            (time(9, 30), time(13, 30), "present"),    # exactly four hours
            (time(9, 30), time(13, 29), "half_day"),
            (time(9, 30), None, "present"),
        ],
    )
    def test_status_after_check_out(self, start, end, expected):
        assert services.determine_status(start, end) == expected


# ---------------------------------------------------------------------------
# Check-in and check-out
# ---------------------------------------------------------------------------
class TestPunching:
    def test_on_time_check_in_and_out(self, make_employee, set_clock):
        employee = make_employee()
        set_clock(2026, 12, 14, 9, 30)
        record = services.check_in(employee)
        assert (record.status, record.check_in) == ("present", time(9, 30))

        set_clock(2026, 12, 14, 18, 0)
        record = services.check_out(employee)
        assert record.check_out == time(18, 0)
        assert record.status == "present"
        assert record.work_hours == Decimal("8.50")

    def test_late_arrival(self, make_employee, set_clock):
        set_clock(2026, 12, 14, 9, 50)
        assert services.check_in(make_employee()).status == "late"

    def test_a_short_day_becomes_a_half_day(self, make_employee, set_clock):
        employee = make_employee()
        set_clock(2026, 12, 14, 9, 30)
        services.check_in(employee)
        set_clock(2026, 12, 14, 12, 0)
        assert services.check_out(employee).status == "half_day"

    def test_checking_in_twice_is_refused(self, make_employee, set_clock):
        employee = make_employee()
        set_clock(2026, 12, 14, 9, 30)
        services.check_in(employee)
        with pytest.raises(services.AttendanceError, match="already checked in"):
            services.check_in(employee)

    def test_check_out_needs_a_check_in_and_works_once(self, make_employee, set_clock):
        employee = make_employee()
        with pytest.raises(services.AttendanceError, match="not checked in"):
            services.check_out(employee)

        set_clock(2026, 12, 14, 9, 30)
        services.check_in(employee)
        set_clock(2026, 12, 14, 18, 0)
        services.check_out(employee)
        with pytest.raises(services.AttendanceError, match="already checked out"):
            services.check_out(employee)

    def test_check_out_must_be_later_than_check_in(self, make_employee, set_clock):
        employee = make_employee()
        set_clock(2026, 12, 14, 9, 30)
        services.check_in(employee)
        with pytest.raises(services.AttendanceError, match="later than check-in"):
            services.check_out(employee)  # the clock has not moved

    def test_an_employee_on_leave_cannot_check_in(self, make_employee):
        employee = make_employee()
        make_record(employee, TODAY, status="on_leave")
        with pytest.raises(services.AttendanceError, match="on leave"):
            services.check_in(employee)

    def test_inactive_employees_cannot_punch(self, make_employee):
        employee = make_employee(status="inactive", date_of_exit=date(2026, 12, 1))
        with pytest.raises(services.AttendanceError, match="not active"):
            services.check_in(employee)

    def test_nobody_punches_before_joining_or_after_leaving(self, make_employee):
        future_joiner = make_employee(date_of_joining=date(2026, 12, 20))
        with pytest.raises(services.AttendanceError, match="joining date"):
            services.check_in(future_joiner)

        past_leaver = make_employee(date_of_exit=date(2026, 12, 1))  # status still active
        with pytest.raises(services.AttendanceError, match="exit date"):
            services.check_in(past_leaver)

    def test_someone_marked_absent_can_still_check_in(self, make_employee, set_clock):
        employee = make_employee()
        make_record(employee, TODAY, status="absent")
        set_clock(2026, 12, 14, 9, 30)
        record = services.check_in(employee)
        assert (record.status, record.check_in) == ("present", time(9, 30))
        assert Attendance.objects.filter(employee=employee).count() == 1

    def test_punch_state_follows_the_day(self, make_employee, set_clock):
        employee = make_employee()

        def state():
            result = services.get_punch_state(employee)
            return result["can_check_in"], result["can_check_out"]

        assert state() == (True, False)
        set_clock(2026, 12, 14, 9, 30)
        services.check_in(employee)
        assert state() == (False, True)
        set_clock(2026, 12, 14, 18, 0)
        services.check_out(employee)
        assert state() == (False, False)

    def test_punch_state_when_on_leave_or_without_an_employee(self, make_employee):
        on_leave = make_employee()
        make_record(on_leave, TODAY, status="on_leave")
        state = services.get_punch_state(on_leave)
        assert (state["can_check_in"], state["can_check_out"]) == (False, False)

        state = services.get_punch_state(None)
        assert state["record"] is None
        assert (state["can_check_in"], state["can_check_out"]) == (False, False)


# ---------------------------------------------------------------------------
# Bulk actions
# ---------------------------------------------------------------------------
class TestBulkActions:
    def test_mark_absentees(self, make_employee):
        worked = make_employee()
        make_record(worked, LAST_MON, check_in=time(9, 30))
        missing = make_employee()
        on_leave = make_employee(status="on_leave")
        newcomer = make_employee(date_of_joining=date(2026, 12, 10))
        leaver = make_employee(status="inactive", date_of_exit=date(2026, 12, 1))

        assert services.mark_absentees(LAST_MON) == 2
        assert Attendance.objects.get(employee=missing, date=LAST_MON).status == "absent"
        assert Attendance.objects.get(employee=on_leave, date=LAST_MON).status == "on_leave"
        assert Attendance.objects.get(employee=worked, date=LAST_MON).status == "present"
        assert not Attendance.objects.filter(employee__in=[newcomer, leaver]).exists()
        assert services.mark_absentees(LAST_MON) == 0   # running it again changes nothing

    def test_weekends_and_future_days_are_refused(self, make_employee):
        make_employee()
        with pytest.raises(services.AttendanceError, match="weekend"):
            services.mark_absentees(LAST_SAT)
        with pytest.raises(services.AttendanceError, match="future"):
            services.mark_absentees(TOMORROW)

    def test_mark_on_leave_skips_weekends_and_days_already_worked(self, make_employee):
        employee = make_employee()
        make_record(employee, LAST_THU, status="absent")
        make_record(employee, LAST_FRI, check_in=time(9, 30))

        marked = services.mark_on_leave(employee, LAST_THU, TODAY)  # Thu to Mon
        assert marked == 2   # Thursday (was absent) and Monday (new)
        statuses = dict(Attendance.objects.filter(employee=employee).values_list("date", "status"))
        assert statuses == {LAST_THU: "on_leave", LAST_FRI: "present", TODAY: "on_leave"}

    def test_mark_on_leave_rejects_a_reversed_range(self, make_employee):
        with pytest.raises(services.AttendanceError):
            services.mark_on_leave(make_employee(), TODAY, LAST_MON)

    def test_clear_on_leave_removes_only_leave_rows(self, make_employee):
        employee = make_employee()
        make_record(employee, LAST_THU, status="on_leave")
        make_record(employee, LAST_FRI, check_in=time(9, 30))
        assert services.clear_on_leave(employee, LAST_THU, LAST_FRI) == 1
        remaining = list(Attendance.objects.filter(employee=employee).values_list("date", flat=True))
        assert remaining == [LAST_FRI]


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------
class TestSummaries:
    def test_monthly_summary(self, make_employee):
        employee = make_employee()
        make_record(employee, date(2026, 11, 2), check_in=time(9, 30), check_out=time(18, 0))
        make_record(employee, date(2026, 11, 3), status="late", check_in=time(10, 0), check_out=time(18, 0))
        make_record(employee, date(2026, 11, 4), status="half_day", check_in=time(9, 30), check_out=time(12, 0))
        make_record(employee, date(2026, 11, 5), status="absent")
        make_record(employee, date(2026, 11, 6), status="on_leave")

        summary = services.get_monthly_summary(employee, 2026, 11)
        assert (summary["present"], summary["late"], summary["half_day"]) == (1, 1, 1)
        assert (summary["absent"], summary["on_leave"]) == (1, 1)
        assert summary["working_days"] == 21
        assert summary["worked_days"] == Decimal("2.5")        # a half day counts 0.5
        assert summary["attendance_percent"] == Decimal("11.9")
        assert summary["total_hours"] == Decimal("19.0")

    def test_working_days_start_at_joining_and_stop_at_exit(self, make_employee):
        joiner = make_employee(date_of_joining=date(2026, 11, 16))
        assert services.get_monthly_summary(joiner, 2026, 11)["working_days"] == 11

        leaver = make_employee(status="inactive", date_of_exit=date(2026, 11, 20))
        assert services.get_monthly_summary(leaver, 2026, 11)["working_days"] == 15

    def test_the_current_month_counts_only_up_to_today(self, make_employee):
        summary = services.get_monthly_summary(make_employee(), 2026, 12)
        assert summary["working_days"] == 10   # Tue 1 Dec to Mon 14 Dec

    def test_the_percentage_never_exceeds_100(self, make_employee):
        employee = make_employee(date_of_joining=date(2026, 11, 30))  # one working day in November
        make_record(employee, date(2026, 11, 29), check_in=time(9, 30))  # a Sunday
        make_record(employee, date(2026, 11, 30), check_in=time(9, 30))
        summary = services.get_monthly_summary(employee, 2026, 11)
        assert summary["worked_days"] == 2
        assert summary["working_days"] == 1
        assert summary["attendance_percent"] == Decimal("100.0")

    def test_no_working_days_means_zero_percent(self, make_employee):
        employee = make_employee(date_of_joining=date(2026, 12, 20))
        summary = services.get_monthly_summary(employee, 2026, 12)
        assert summary["working_days"] == 0
        assert summary["attendance_percent"] == 0

    def test_summarize_records(self, make_employee):
        employee = make_employee()
        make_record(employee, LAST_MON, check_in=time(9, 30), check_out=time(18, 0))
        make_record(employee, LAST_THU, status="half_day", check_in=time(9, 30), check_out=time(12, 0))
        make_record(employee, LAST_FRI, status="on_leave")
        summary = services.summarize_records(Attendance.objects.all())
        assert (summary["present"], summary["half_day"], summary["on_leave"], summary["absent"]) == (1, 1, 1, 0)
        assert summary["total_hours"] == Decimal("11.0")

    def test_an_empty_table_summarises_to_zeros(self):
        summary = services.summarize_records(Attendance.objects.all())
        for key in services.STATUS_KEYS:
            assert summary[key] == 0
        assert summary["total_hours"] == 0

    def test_daily_summary(self, make_employee):
        present, late, absent, _unmarked = (make_employee() for _ in range(4))
        make_employee(status="inactive", date_of_exit=date(2026, 12, 1))   # not expected
        make_employee(date_of_joining=date(2026, 12, 20))                   # has not joined yet
        make_record(present, TODAY, check_in=time(9, 30))
        make_record(late, TODAY, status="late", check_in=time(10, 0))
        make_record(absent, TODAY, status="absent")

        summary = services.get_daily_summary(Employee.objects.all())
        assert summary["date"] == TODAY
        assert summary["total_employees"] == 4
        assert (summary["present"], summary["late"], summary["absent"]) == (1, 1, 1)
        assert summary["not_marked"] == 1

    def test_monthly_report(self, make_employee, make_department):
        sales = make_department(name="Sales", code="SAL")
        asha = make_employee(first_name="Asha")
        ravi = make_employee(first_name="Ravi", department=sales, date_of_joining=date(2026, 11, 16))
        make_employee(first_name="Gone", status="inactive", date_of_exit=date(2026, 10, 31))
        make_record(asha, date(2026, 11, 2), check_in=time(9, 30), check_out=time(18, 0))
        make_record(asha, date(2026, 11, 3), status="absent")
        make_record(ravi, date(2026, 11, 17), status="late", check_in=time(10, 0), check_out=time(18, 0))

        report = services.get_monthly_report(Employee.objects.all(), 2026, 11)
        rows = {row["employee"].first_name: row for row in report["rows"]}
        assert set(rows) == {"Asha", "Ravi"}   # Gone left before the month began
        assert (rows["Asha"]["present"], rows["Asha"]["absent"]) == (1, 1)
        assert rows["Asha"]["working_days"] == 21
        assert rows["Asha"]["attendance_percent"] == Decimal("4.8")
        assert (rows["Ravi"]["late"], rows["Ravi"]["working_days"]) == (1, 11)
        assert rows["Ravi"]["attendance_percent"] == Decimal("9.1")

        totals = report["totals"]
        assert (totals["present"], totals["late"], totals["absent"]) == (1, 1, 1)
        assert totals["total_hours"] == Decimal("16.5")

        sales_only = services.get_monthly_report(Employee.objects.all(), 2026, 11, department=sales)
        assert [row["employee"].first_name for row in sales_only["rows"]] == ["Ravi"]


# ---------------------------------------------------------------------------
# Who sees which records, and the list filters
# ---------------------------------------------------------------------------
class TestVisibilityAndFilters:
    def test_scope_follows_the_employee_rules(
        self, make_account, make_employee, make_department, site_admin
    ):
        sales = make_department(name="Sales", code="SAL")
        manager, manager_emp = make_account("boss", Role.MANAGER)
        worker, worker_emp = make_account("asha", manager=manager_emp)
        outsider = make_employee(department=sales)
        for employee in (manager_emp, worker_emp, outsider):
            make_record(employee, LAST_MON, check_in=time(9, 30))

        def owners(user):
            return set(services.attendance_visible_to(user).values_list("employee_id", flat=True))

        assert owners(site_admin) == {manager_emp.pk, worker_emp.pk, outsider.pk}
        assert owners(manager) == {manager_emp.pk, worker_emp.pk}
        assert owners(worker) == {worker_emp.pk}

    def test_filters(self, make_employee, make_department):
        sales = make_department(name="Sales", code="SAL")
        asha = make_employee(first_name="Asha", last_name="Patil")
        ravi = make_employee(first_name="Ravi", last_name="Kumar", department=sales)
        make_record(asha, LAST_MON, check_in=time(9, 30))
        make_record(asha, LAST_THU, status="absent")
        make_record(ravi, LAST_THU, status="late", check_in=time(10, 0))

        def keys(**criteria):
            queryset = services.filter_attendance(Attendance.objects.all(), **criteria)
            return {(r.employee.first_name, r.date) for r in queryset.select_related("employee")}

        assert keys(q="asha") == {("Asha", LAST_MON), ("Asha", LAST_THU)}
        assert keys(q="patil asha") == {("Asha", LAST_MON), ("Asha", LAST_THU)}   # every word must match
        assert keys(q=ravi.employee_id) == {("Ravi", LAST_THU)}
        assert keys(q="nobody") == set()
        assert keys(department=sales) == {("Ravi", LAST_THU)}
        assert keys(status="absent") == {("Asha", LAST_THU)}
        assert keys(date_from=LAST_THU) == {("Asha", LAST_THU), ("Ravi", LAST_THU)}
        assert keys(date_to=LAST_MON) == {("Asha", LAST_MON)}


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------
class TestForms:
    def test_only_active_employees_can_be_chosen(self, make_employee):
        active = make_employee()
        gone = make_employee(status="inactive", date_of_exit=date(2026, 12, 1))
        choices = set(AttendanceForm().fields["employee"].queryset)
        assert active in choices
        assert gone not in choices

    def test_employee_and_date_are_locked_when_editing(self, make_employee):
        record = make_record(make_employee(), LAST_FRI, check_in=time(9, 30))
        editing = AttendanceForm(instance=record)
        assert editing.fields["employee"].disabled and editing.fields["date"].disabled
        adding = AttendanceForm()
        assert not adding.fields["employee"].disabled

    def test_absent_days_drop_typed_times(self, make_employee):
        form = AttendanceForm(data=entry(make_employee(), status="absent"))
        assert form.is_valid(), form.errors
        assert form.cleaned_data["check_in"] is None
        assert form.cleaned_data["check_out"] is None

    def test_filter_form_rejects_a_reversed_range_and_unknown_status(self):
        reversed_range = AttendanceFilterForm(data={"date_from": "2026-12-10", "date_to": "2026-12-01"})
        assert not reversed_range.is_valid()
        assert "date_to" in reversed_range.errors

        assert AttendanceFilterForm(data={"status": "absent"}).is_valid()
        assert not AttendanceFilterForm(data={"status": "bogus"}).is_valid()

    def test_report_form_month_rules(self):
        blank = AttendanceReportForm(data={})
        assert blank.is_valid(), blank.errors
        assert blank.cleaned_data["month"] == date(2026, 12, 1)   # falls back to this month

        november = AttendanceReportForm(data={"month": "2026-11"})
        assert november.is_valid()
        assert november.cleaned_data["month"] == date(2026, 11, 1)

        future = AttendanceReportForm(data={"month": "2027-01"})
        assert not future.is_valid()
        assert "month" in future.errors


# ---------------------------------------------------------------------------
# The attendance list
# ---------------------------------------------------------------------------
class TestAttendanceList:
    def test_the_list_defaults_to_the_current_month(self, client_for, hr_user, make_employee):
        employee = make_employee()
        november = make_record(employee, date(2026, 11, 30), check_in=time(9, 30))
        december = make_record(employee, LAST_FRI, check_in=time(9, 30))
        client = client_for(hr_user)
        url = reverse("attendance:list")

        assert {r.pk for r in client.get(url).context["records"]} == {december.pk}
        everything = client.get(url, {"date_from": "", "date_to": ""})
        assert {r.pk for r in everything.context["records"]} == {november.pk, december.pk}

    def test_paging_keeps_the_month_default(self, client_for, hr_user, make_employee):
        for _ in range(21):
            make_record(make_employee(), LAST_FRI, check_in=time(9, 30))
        make_record(make_employee(), date(2026, 11, 20), check_in=time(9, 30))  # not in the default

        response = client_for(hr_user).get(reverse("attendance:list"), {"page": 2})
        assert response.status_code == 200
        assert response.context["page_obj"].paginator.count == 21
        assert len(response.context["records"]) == 1

    def test_employees_see_only_their_own_records(self, client_for, worker_user, make_employee):
        mine = make_record(worker_user.employee, LAST_FRI, check_in=time(9, 30))
        make_record(make_employee(), LAST_FRI, check_in=time(9, 30))
        response = client_for(worker_user).get(reverse("attendance:list"))
        assert {r.pk for r in response.context["records"]} == {mine.pk}
        assert response.context["can_manage"] is False

    def test_totals_cover_every_filtered_record(self, client_for, hr_user, make_employee):
        employee = make_employee()
        make_record(employee, LAST_MON, check_in=time(9, 30), check_out=time(18, 0))
        make_record(employee, date(2026, 12, 8), status="absent")
        make_record(employee, date(2026, 12, 9), status="late", check_in=time(10, 0), check_out=time(18, 0))

        response = client_for(hr_user).get(reverse("attendance:list"))
        summary = response.context["summary"]
        assert (summary["present"], summary["late"], summary["absent"]) == (1, 1, 1)
        assert summary["half_day"] == 0 and summary["on_leave"] == 0
        assert summary["total_hours"] == Decimal("16.5")
        assert response.context["can_manage"] is True

    def test_an_invalid_filter_lists_everything_and_shows_the_error(
        self, client_for, hr_user, make_employee
    ):
        employee = make_employee()
        make_record(employee, date(2026, 11, 30), check_in=time(9, 30))
        make_record(employee, LAST_FRI, check_in=time(9, 30))
        response = client_for(hr_user).get(
            reverse("attendance:list"), {"date_from": "2026-12-10", "date_to": "2026-12-01"}
        )
        assert response.status_code == 200
        assert "date_to" in response.context["filter_form"].errors
        assert len(response.context["records"]) == 2

    def test_the_today_card_follows_the_punches(self, client_for, worker_user, set_clock):
        set_clock(2026, 12, 14, 9, 30)
        client = client_for(worker_user)
        url = reverse("attendance:list")

        response = client.get(url)
        assert response.context["my_employee"] == worker_user.employee
        assert response.context["today"] == TODAY
        assert response.context["can_check_in"] is True
        assert response.context["can_check_out"] is False

        client.post(reverse("attendance:check_in"))
        response = client.get(url)
        assert response.context["can_check_in"] is False
        assert response.context["can_check_out"] is True
        assert response.context["today_record"].check_in == time(9, 30)

    def test_a_login_without_an_employee_cannot_punch(self, client_for, site_admin):
        response = client_for(site_admin).get(reverse("attendance:list"))
        assert response.status_code == 200
        assert response.context["my_employee"] is None
        assert response.context["can_check_in"] is False


# ---------------------------------------------------------------------------
# Check-in and check-out buttons
# ---------------------------------------------------------------------------
class TestPunchViews:
    def test_check_in_and_out_through_the_buttons(self, client_for, worker_user, set_clock, flash):
        client = client_for(worker_user)

        set_clock(2026, 12, 14, 9, 30)
        response = client.post(reverse("attendance:check_in"))
        assert response.status_code == 302
        assert response.url == reverse("attendance:list")
        assert any("Checked in at 09:30" in message for message in flash(response))
        assert Attendance.objects.get(employee=worker_user.employee).created_by == worker_user

        set_clock(2026, 12, 14, 18, 0)
        response = client.post(reverse("attendance:check_out"))
        assert any("Checked out at 18:00. Time worked: 8h 30m." in m for m in flash(response))

    def test_a_late_arrival_and_a_half_day_are_announced(self, client_for, worker_user, set_clock, flash):
        client = client_for(worker_user)
        response = client.post(reverse("attendance:check_in"))  # the frozen clock says 10:00
        assert any("marked late" in message for message in flash(response))

        set_clock(2026, 12, 14, 12, 0)
        response = client.post(reverse("attendance:check_out"))
        assert any("half day" in message for message in flash(response))

    def test_refusals_come_back_as_messages(self, client_for, worker_user, flash):
        client = client_for(worker_user)
        response = client.post(reverse("attendance:check_out"))   # no check-in yet
        assert response.status_code == 302
        assert any("not checked in" in message for message in flash(response))
        assert not Attendance.objects.exists()

    def test_a_login_without_an_employee_gets_a_clear_message(self, client_for, site_admin, flash):
        response = client_for(site_admin).post(reverse("attendance:check_in"))
        assert any("No employee record" in message for message in flash(response))

    def test_next_is_followed_only_when_it_stays_on_this_site(self, client_for, worker_user):
        client = client_for(worker_user)
        safe = client.post(reverse("attendance:check_in"), {"next": reverse("dashboard")})
        assert safe.url == reverse("dashboard")

        evil = client.post(reverse("attendance:check_out"), {"next": "https://evil.example.com/steal"})
        assert evil.url == reverse("attendance:list")

    def test_punching_is_post_only_and_needs_a_login(self, client, client_for, worker_user):
        assert client_for(worker_user).get(reverse("attendance:check_in")).status_code == 405

        response = client.post(reverse("attendance:check_in"))
        assert response.status_code == 302
        assert response.url.startswith(reverse("login"))


# ---------------------------------------------------------------------------
# Manual entry (HR and Admin)
# ---------------------------------------------------------------------------
class TestManualEntry:
    def test_hr_records_attendance(self, client_for, hr_user, make_employee):
        employee = make_employee()
        response = client_for(hr_user).post(reverse("attendance:create"), entry(employee))
        assert response.status_code == 302
        assert response.url == f"{reverse('attendance:list')}?date_from=2026-12-11&date_to=2026-12-11"

        record = Attendance.objects.get(employee=employee)
        assert record.work_hours == Decimal("8.50")
        assert record.created_by == hr_user

    def test_absent_days_are_saved_without_times(self, client_for, hr_user, make_employee):
        employee = make_employee()
        client_for(hr_user).post(reverse("attendance:create"), entry(employee, status="absent"))
        record = Attendance.objects.get(employee=employee)
        assert (record.status, record.check_in, record.check_out) == ("absent", None, None)
        assert record.work_hours == 0

    def test_future_dates_are_refused_except_for_leave(self, client_for, hr_user, make_employee):
        employee = make_employee()
        client = client_for(hr_user)

        refused = client.post(reverse("attendance:create"), entry(employee, date="2026-12-15"))
        assert refused.status_code == 200
        assert "date" in refused.context["form"].errors
        assert not Attendance.objects.exists()

        allowed = client.post(
            reverse("attendance:create"),
            entry(employee, date="2026-12-15", status="on_leave", check_in="", check_out=""),
        )
        assert allowed.status_code == 302
        assert Attendance.objects.get(employee=employee).status == "on_leave"

    def test_dates_before_joining_are_refused(self, client_for, hr_user, make_employee):
        newcomer = make_employee(date_of_joining=date(2026, 12, 10))
        response = client_for(hr_user).post(
            reverse("attendance:create"), entry(newcomer, date="2026-12-07")
        )
        assert response.status_code == 200
        assert "date" in response.context["form"].errors

    def test_a_second_record_for_the_same_day_is_refused(self, client_for, hr_user, make_employee):
        employee = make_employee()
        make_record(employee, LAST_FRI, check_in=time(9, 30))
        response = client_for(hr_user).post(reverse("attendance:create"), entry(employee))
        assert response.status_code == 200
        assert response.context["form"].errors
        assert Attendance.objects.filter(employee=employee).count() == 1

    def test_the_form_can_be_prefilled_from_the_url(self, client_for, hr_user, make_employee):
        employee = make_employee()
        client = client_for(hr_user)
        response = client.get(
            reverse("attendance:create"), {"employee": employee.pk, "date": "2026-12-10"}
        )
        assert response.status_code == 200
        initial = response.context["form"].initial
        assert initial["employee"] == employee.pk
        assert initial["date"] == LAST_THU

        # a date that looks right but is not one is simply ignored
        assert client.get(reverse("attendance:create"), {"date": "2026-13-45"}).status_code == 200

    def test_hr_corrects_a_record_but_cannot_move_it(self, client_for, hr_user, make_employee):
        employee = make_employee()
        record = make_record(employee, LAST_FRI, check_in=time(9, 30))
        response = client_for(hr_user).post(
            reverse("attendance:update", args=[record.pk]),
            entry(employee, date="2026-12-01", check_out="18:00"),   # the date field is locked
        )
        assert response.status_code == 302
        record.refresh_from_db()
        assert record.date == LAST_FRI
        assert record.check_out == time(18, 0)
        assert record.work_hours == Decimal("8.50")
        assert record.updated_by == hr_user

    @pytest.mark.parametrize("fixture_name", ["worker_user", "manager_user"])
    def test_only_hr_may_add_or_edit(self, request, client_for, make_employee, fixture_name):
        user = request.getfixturevalue(fixture_name)
        employee = make_employee()
        record = make_record(employee, LAST_FRI, check_in=time(9, 30))
        client = client_for(user)
        assert client.post(reverse("attendance:create"), entry(employee)).status_code == 403
        assert client.post(
            reverse("attendance:update", args=[record.pk]), entry(employee, status="absent")
        ).status_code == 403
        record.refresh_from_db()
        assert record.status == "present"


# ---------------------------------------------------------------------------
# Delete and mark absentees (HR and Admin, POST only)
# ---------------------------------------------------------------------------
class TestDeleteAndAbsentees:
    def test_hr_deletes_a_record(self, client_for, hr_user, make_employee, flash):
        record = make_record(make_employee(), LAST_FRI, check_in=time(9, 30))
        response = client_for(hr_user).post(reverse("attendance:delete", args=[record.pk]))
        assert response.status_code == 302
        assert response.url == reverse("attendance:list")
        assert not Attendance.objects.filter(pk=record.pk).exists()
        assert any("was deleted" in message for message in flash(response))

    def test_delete_is_post_only_and_hr_only(self, client_for, hr_user, worker_user, make_employee):
        record = make_record(make_employee(), LAST_FRI, check_in=time(9, 30))
        url = reverse("attendance:delete", args=[record.pk])
        assert client_for(hr_user).get(url).status_code == 405
        assert client_for(worker_user).post(url).status_code == 403
        assert Attendance.objects.filter(pk=record.pk).exists()

    def test_hr_marks_absentees(self, client_for, site_admin, make_employee, flash):
        make_employee()
        make_employee()
        client = client_for(site_admin)

        response = client.post(reverse("attendance:mark_absentees"), {"date": "2026-12-11"})
        assert response.status_code == 302
        assert response.url == f"{reverse('attendance:list')}?date_from=2026-12-11&date_to=2026-12-11"
        assert Attendance.objects.filter(date=LAST_FRI, status="absent").count() == 2
        assert any("2 employee(s)" in message for message in flash(response))

        again = client.post(reverse("attendance:mark_absentees"), {"date": "2026-12-11"})
        assert Attendance.objects.count() == 2
        assert any("already has a record" in message for message in flash(again))

    def test_weekends_and_future_days_come_back_as_messages(
        self, client_for, site_admin, make_employee, flash
    ):
        make_employee()
        client = client_for(site_admin)

        weekend = client.post(reverse("attendance:mark_absentees"), {"date": "2026-12-12"})
        assert weekend.url == reverse("attendance:list")
        assert any("weekend" in message for message in flash(weekend))

        future = client.post(reverse("attendance:mark_absentees"), {"date": "2026-12-15"})
        assert any("future" in message for message in flash(future))
        assert not Attendance.objects.exists()

    def test_mark_absentees_is_post_only_and_hr_only(self, client_for, site_admin, manager_user):
        assert client_for(site_admin).get(reverse("attendance:mark_absentees")).status_code == 405
        assert client_for(manager_user).post(reverse("attendance:mark_absentees")).status_code == 403


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------
class TestExport:
    def test_employees_are_forbidden(self, client_for, worker_user):
        assert client_for(worker_user).get(reverse("attendance:export")).status_code == 403

    def test_default_export_is_this_month_and_formula_safe(self, client_for, hr_user, make_employee):
        asha = make_employee(first_name="Asha", last_name="Patil")
        ravi = make_employee(first_name="Ravi", last_name="Kumar")
        make_record(asha, LAST_FRI, check_in=time(9, 30), check_out=time(18, 0), notes="=1+1")
        make_record(ravi, LAST_FRI, status="absent")
        make_record(asha, date(2026, 11, 30), check_in=time(9, 30))   # last month: left out

        response = client_for(hr_user).get(reverse("attendance:export"))
        assert response["Content-Type"].startswith("text/csv")
        assert "attendance_20261214.csv" in response["Content-Disposition"]

        rows = csv_rows(response)
        assert rows[0] == [
            "Date", "Employee ID", "Employee", "Department", "Status",
            "Check-in", "Check-out", "Work hours", "Notes",
        ]
        by_name = {row[2]: row for row in rows[1:]}
        assert set(by_name) == {"Asha Patil", "Ravi Kumar"}
        asha_row = by_name["Asha Patil"]
        assert asha_row[4:8] == ["Present", "09:30", "18:00", "8.50"]
        assert asha_row[8] == "'=1+1"   # a leading = would run as a formula in Excel

    def test_export_follows_the_filters(self, client_for, hr_user, make_employee):
        asha = make_employee(first_name="Asha", last_name="Patil")
        ravi = make_employee(first_name="Ravi", last_name="Kumar")
        make_record(asha, LAST_FRI, check_in=time(9, 30))
        make_record(ravi, LAST_FRI, check_in=time(9, 30))

        # any filter in the URL switches the month default off, so give the dates explicitly
        response = client_for(hr_user).get(
            reverse("attendance:export"), {"q": "ravi", "date_from": "2026-12-01"}
        )
        assert [row[2] for row in csv_rows(response)[1:]] == ["Ravi Kumar"]


# ---------------------------------------------------------------------------
# Monthly report
# ---------------------------------------------------------------------------
class TestReport:
    def test_employees_are_forbidden(self, client_for, worker_user):
        assert client_for(worker_user).get(reverse("attendance:report")).status_code == 403

    def test_monthly_numbers(self, client_for, site_admin, make_employee):
        asha = make_employee(first_name="Asha")
        make_record(asha, date(2026, 11, 2), check_in=time(9, 30), check_out=time(18, 0))
        make_record(asha, date(2026, 11, 3), status="absent")

        response = client_for(site_admin).get(reverse("attendance:report"), {"month": "2026-11"})
        assert response.status_code == 200
        assert response.context["month_start"] == date(2026, 11, 1)
        (row,) = response.context["rows"]
        assert (row["present"], row["absent"], row["working_days"]) == (1, 1, 21)
        assert row["attendance_percent"] == Decimal("4.8")
        assert response.context["totals"]["total_hours"] == Decimal("8.5")

    def test_the_report_defaults_to_this_month(self, client_for, site_admin):
        response = client_for(site_admin).get(reverse("attendance:report"))
        assert response.context["month_start"] == date(2026, 12, 1)

    @pytest.mark.parametrize("month", ["2027-01", "not-a-month"])
    def test_a_bad_or_future_month_falls_back_to_this_month(self, client_for, site_admin, month):
        response = client_for(site_admin).get(reverse("attendance:report"), {"month": month})
        assert response.status_code == 200
        assert response.context["month_start"] == date(2026, 12, 1)
        assert "month" in response.context["form"].errors

    def test_the_department_filter(self, client_for, site_admin, make_employee, make_department):
        sales = make_department(name="Sales", code="SAL")
        make_employee(first_name="Asha")
        make_employee(first_name="Ravi", department=sales)
        response = client_for(site_admin).get(
            reverse("attendance:report"), {"month": "2026-12", "department": sales.pk}
        )
        assert [r["employee"].first_name for r in response.context["rows"]] == ["Ravi"]

    def test_a_manager_sees_only_their_own_scope(
        self, client_for, make_account, make_employee, make_department
    ):
        sales = make_department(name="Sales", code="SAL")
        manager, manager_emp = make_account("boss", Role.MANAGER)
        _worker, worker_emp = make_account("asha", manager=manager_emp)
        make_employee(department=sales)   # outside the manager's scope

        response = client_for(manager).get(reverse("attendance:report"))
        shown = {row["employee"].pk for row in response.context["rows"]}
        assert shown == {manager_emp.pk, worker_emp.pk}