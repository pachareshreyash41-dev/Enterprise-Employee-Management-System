"""
Payroll: salary rules, the Draft -> Paid lifecycle, who can see what, forms, views,
the payslip (HTML and PDF), the CSV register, the admin site and the money helpers.

The frozen clock is Monday 14 December 2026 (see conftest.py), so the last month that has
ended is November 2026. Every expected figure below is worked out by hand from the rules
at the top of apps/payroll/services.py, for an employee on a basic salary of 50,000:

    November 2026 has 21 working days (Mon-Fri); it starts on a Sunday.
    HRA 40% of basic            = 20,000     -> fixed gross 70,000
    PF 12% of basic (max 15,000 of basic)    -> 1,800
    Professional tax (gross over 10,000)     -> 200
    Net pay with no loss of pay              -> 68,000
    One day of loss of pay                   -> 70,000 / 21 = 3,333.33
"""
import csv
import io
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.urls import reverse

from apps.attendance.models import Attendance
from apps.core.models import Role
from apps.core.utils import format_inr
from apps.employees.models import Employee
from apps.leaves.models import LeaveRequest
from apps.payroll import pdf_generator, services
from apps.payroll.forms import (
    BulkMarkPaidForm,
    MarkPaidForm,
    PayrollAdjustmentForm,
    PayrollFilterForm,
    PayrollGenerateForm,
)
from apps.payroll.models import Payroll

pytestmark = pytest.mark.django_db

D = Decimal
Status = Payroll.Status
Att = Attendance.Status

TODAY = date(2026, 12, 14)
FIRST_WORKING_DAY = date(2026, 11, 2)   # Mon (1 Nov is a Sunday)
LAST_WORKING_DAY = date(2026, 11, 30)   # Mon
MON_9 = date(2026, 11, 9)
TUE_10 = date(2026, 11, 10)
FRI_20 = date(2026, 11, 20)
SAT_7 = date(2026, 11, 7)


# ---------------------------------------------------------------------------
# Helpers and fixtures
# ---------------------------------------------------------------------------
def weekdays(first, last):
    day = first
    while day <= last:
        if day.weekday() < 5:
            yield day
        day += timedelta(days=1)


def mark(employee, day, status=Att.ABSENT):
    return Attendance.objects.create(employee=employee, date=day, status=status)


def mark_range(employee, first, last, status=Att.PRESENT):
    for day in weekdays(first, last):
        mark(employee, day, status)


def leave(employee, leave_type, start, end, status=LeaveRequest.Status.APPROVED):
    return LeaveRequest.objects.create(
        employee=employee, leave_type=leave_type, start_date=start, end_date=end,
        reason="Personal work", status=status,
    )


def figures(employee, year=2026, month=11, **inputs):
    """Calculation only: nothing is saved."""
    return services.calculate_payroll(employee, year, month, **inputs)


def draft(employee, year=2026, month=11, **inputs):
    return services.generate_payroll(employee, year, month, **inputs)


def paid(employee, year=2026, month=11, **inputs):
    payroll = draft(employee, year, month, **inputs)
    services.mark_paid(payroll, paid_on=TODAY, reference="UTR-1")
    payroll.refresh_from_db()
    return payroll


def pay_data(**overrides):
    data = {"paid_on": "2026-12-14", "payment_reference": "UTR-1001"}
    data.update(overrides)
    return data


def adjust_data(**overrides):
    data = {
        "other_allowances": "0", "bonus": "0", "tds": "0", "other_deductions": "0",
        "notes": "",
    }
    data.update(overrides)
    return data


def generate_data(month="2026-11", employee="", department="", unmarked=False):
    data = {"month": month, "employee": employee, "department": department}
    if unmarked:
        data["count_unmarked_as_absent"] = "on"
    return data


@pytest.fixture
def scene(make_employee, worker_user):
    """The login's own paid October and draft November, plus a colleague's paid November."""
    mine = worker_user.employee
    colleague = make_employee(first_name="Meera", last_name="Colleague")
    return SimpleNamespace(
        user=worker_user,
        mine=mine,
        colleague=colleague,
        my_oct=paid(mine, month=10),
        my_nov=draft(mine),
        their_nov=paid(colleague),
    )


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
class TestPayrollModel:
    def test_labels_numbers_and_urls(self, make_employee):
        employee = make_employee(first_name="Asha", last_name="Rao")
        payroll = draft(employee)
        assert payroll.period_label == "November 2026"
        assert payroll.period_start == date(2026, 11, 1)
        assert payroll.period_end == date(2026, 11, 30)
        assert payroll.payslip_number == f"PS-{employee.employee_id}-202611"
        assert str(payroll) == "Asha Rao - November 2026"
        assert payroll.get_absolute_url() == reverse("payroll:detail", args=[payroll.pk])

    def test_status_helpers(self, make_employee):
        payroll = draft(make_employee())
        assert payroll.is_draft and not payroll.is_paid
        services.mark_paid(payroll)
        payroll.refresh_from_db()
        assert payroll.is_paid and not payroll.is_draft

    def test_a_new_payroll_defaults_to_draft(self, make_employee):
        payroll = Payroll.objects.create(employee=make_employee(), year=2026, month=11)
        assert payroll.status == Status.DRAFT

    def test_earning_lines_hide_empty_extras(self, make_employee):
        plain = draft(make_employee())
        assert [label for label, _ in plain.earning_lines] == [
            "Basic salary", "House rent allowance (HRA)",
        ]
        extra = draft(make_employee(), other_allowances=500, bonus=1000)
        labels = [label for label, _ in extra.earning_lines]
        assert labels == [
            "Basic salary", "House rent allowance (HRA)", "Other allowances", "Bonus / incentive",
        ]

    def test_deduction_lines_hide_empty_extras(self, make_employee):
        employee = make_employee()
        plain = draft(employee)
        assert [label for label, _ in plain.deduction_lines] == [
            "Provident fund (employee)", "Professional tax",
        ]
        mark(employee, MON_9)
        full = services.recalculate_payroll(plain, tds=1000, other_deductions=250)
        labels = [label for label, _ in full.deduction_lines]
        assert labels[0].startswith("Loss of pay")
        assert labels[1:] == [
            "Provident fund (employee)", "Professional tax",
            "Income tax (TDS)", "Other deductions",
        ]

    def test_one_payroll_per_employee_per_month(self, make_employee):
        employee = make_employee()
        draft(employee)
        with pytest.raises(IntegrityError), transaction.atomic():
            Payroll.objects.create(employee=employee, year=2026, month=11)
        # another month is fine
        Payroll.objects.create(employee=employee, year=2026, month=10)

    def test_an_employee_with_payroll_cannot_be_deleted(self, make_employee):
        employee = make_employee()
        draft(employee)
        with pytest.raises(ProtectedError):
            employee.delete()

    def test_newest_month_comes_first(self, make_employee):
        employee = make_employee()
        october = draft(employee, month=10)
        november = draft(employee)
        assert list(Payroll.objects.all()) == [november, october]


# ---------------------------------------------------------------------------
# The calculation
# ---------------------------------------------------------------------------
class TestCalculation:
    def test_full_month_on_50000(self, make_employee):
        result = figures(make_employee())
        assert result["working_days"] == 21
        assert result["paid_days"] == 21
        assert result["lop_days"] == 0
        assert result["basic_salary"] == D("50000.00")
        assert result["hra"] == D("20000.00")
        assert result["gross_earnings"] == D("70000.00")
        assert result["lop_deduction"] == D("0.00")
        assert result["provident_fund"] == D("1800.00")
        assert result["professional_tax"] == D("200.00")
        assert result["total_deductions"] == D("2000.00")
        assert result["net_salary"] == D("68000.00")

    def test_calculating_saves_nothing(self, make_employee):
        figures(make_employee())
        assert Payroll.objects.count() == 0

    @pytest.mark.parametrize(
        "basic, allowances, provident_fund, tax, net",
        [
            ("50000", "0", "1800.00", "200", "68000.00"),
            ("100000", "0", "1800.00", "200", "138000.00"),    # PF stops at 15,000 of basic
            ("15001", "0", "1800.00", "200", "19001.40"),      # just over the PF ceiling
            ("15000", "0", "1800.00", "200", "19000.00"),      # exactly on it
            ("10000", "0", "1200.00", "200", "12600.00"),
            ("5000", "0", "600.00", "0", "6400.00"),           # gross 7,000: no professional tax
            ("5000", "3000", "600.00", "0", "9400.00"),        # gross exactly 10,000: still none
            ("5000", "3001", "600.00", "200", "9201.00"),      # one rupee over: tax applies
        ],
    )
    def test_pf_and_professional_tax_rules(
        self, make_employee, basic, allowances, provident_fund, tax, net
    ):
        result = figures(make_employee(basic_salary=D(basic)), other_allowances=D(allowances))
        assert result["provident_fund"] == D(provident_fund)
        assert result["professional_tax"] == D(tax)
        assert result["net_salary"] == D(net)

    @pytest.mark.parametrize(
        "marks, absent, half, lop_days, lop_deduction, net",
        [
            ([(MON_9, Att.ABSENT)], 1, 0, "1", "3333.33", "64666.67"),
            ([(MON_9, Att.HALF_DAY)], 0, 1, "0.5", "1666.67", "66333.33"),
            ([(MON_9, Att.HALF_DAY), (TUE_10, Att.HALF_DAY)], 0, 2, "1", "3333.33", "64666.67"),
            ([(MON_9, Att.LATE), (TUE_10, Att.PRESENT)], 0, 0, "0", "0.00", "68000.00"),
            ([(MON_9, Att.ON_LEAVE)], 0, 0, "0", "0.00", "68000.00"),   # paid leave
            ([(SAT_7, Att.ABSENT)], 0, 0, "0", "0.00", "68000.00"),     # weekends are ignored
        ],
    )
    def test_attendance_decides_the_loss_of_pay(
        self, make_employee, marks, absent, half, lop_days, lop_deduction, net
    ):
        employee = make_employee()
        for day, status in marks:
            mark(employee, day, status)
        result = figures(employee)
        assert result["absent_days"] == absent
        assert result["half_days"] == half
        assert result["lop_days"] == D(lop_days)
        assert result["paid_days"] == 21 - D(lop_days)
        assert result["lop_deduction"] == D(lop_deduction)
        assert result["net_salary"] == D(net)

    def test_unmarked_days_are_not_deducted_unless_asked(self, make_employee):
        employee = make_employee()
        mark_range(employee, FIRST_WORKING_DAY, FRI_20)           # 15 days present
        default = figures(employee)
        assert default["unmarked_days"] == 6
        assert default["lop_days"] == 0
        assert default["net_salary"] == D("68000.00")

        strict = figures(employee, count_unmarked_as_absent=True)
        assert strict["unmarked_days"] == 6
        assert strict["count_unmarked_as_absent"] is True
        assert strict["lop_days"] == 6
        assert strict["lop_deduction"] == D("20000.00")
        assert strict["net_salary"] == D("48000.00")

    def test_a_late_joiner_is_paid_from_the_joining_date(self, make_employee):
        result = figures(make_employee(date_of_joining=date(2026, 11, 16)))
        assert result["paid_days"] == 11                          # 16th to 30th
        assert result["lop_days"] == 10                           # the days before joining
        assert result["lop_deduction"] == D("33333.33")
        assert result["provident_fund"] == D("1800.00")
        assert result["net_salary"] == D("34666.67")

    def test_a_leaver_is_paid_until_the_exit_date(self, make_employee):
        employee = make_employee(date_of_exit=FRI_20, status=Employee.Status.TERMINATED)
        result = figures(employee)
        assert result["paid_days"] == 15
        assert result["lop_days"] == 6
        assert result["lop_deduction"] == D("20000.00")
        assert result["net_salary"] == D("48000.00")

    def test_provident_fund_follows_the_earned_basic(self, make_employee):
        employee = make_employee(date_of_exit=MON_9, status=Employee.Status.TERMINATED)
        result = figures(employee)                                # only 6 of 21 days are paid
        assert result["paid_days"] == 6
        assert result["lop_deduction"] == D("50000.00")
        assert result["provident_fund"] == D("1714.29")           # 12% of 50,000 x 6/21
        assert result["professional_tax"] == D("200.00")          # earned gross is still 20,000
        assert result["net_salary"] == D("18085.71")

    def test_professional_tax_looks_at_what_was_earned(self, make_employee):
        employee = make_employee(basic_salary=D("5000"), date_of_exit=MON_9,
                                 status=Employee.Status.TERMINATED)
        result = figures(employee, other_allowances=D("3000"))    # gross 10,000, earned far less
        assert result["professional_tax"] == D("0.00")

    def test_unpaid_leave_is_deducted_once_even_with_attendance_rows(self, make_employee, leave_types):
        employee = make_employee()
        leave(employee, leave_types["LOP"], MON_9, TUE_10)
        mark(employee, MON_9, Att.ABSENT)                         # would be counted twice
        mark(employee, TUE_10, Att.ON_LEAVE)
        result = figures(employee)
        assert result["unpaid_leave_days"] == 2
        assert result["absent_days"] == 0
        assert result["lop_days"] == 2
        assert result["lop_deduction"] == D("6666.67")
        assert result["net_salary"] == D("61333.33")

    def test_unpaid_leave_counts_without_any_attendance_rows(self, make_employee, leave_types):
        employee = make_employee()
        leave(employee, leave_types["LOP"], MON_9, TUE_10)
        assert figures(employee)["unpaid_leave_days"] == 2

    def test_only_approved_unpaid_leave_counts(self, make_employee, leave_types):
        employee = make_employee()
        for status in (LeaveRequest.Status.PENDING, LeaveRequest.Status.REJECTED,
                       LeaveRequest.Status.CANCELLED):
            leave(employee, leave_types["LOP"], MON_9, TUE_10, status=status)
        assert figures(employee)["unpaid_leave_days"] == 0

    def test_paid_leave_is_never_deducted(self, make_employee, leave_types):
        employee = make_employee()
        leave(employee, leave_types["CL"], MON_9, TUE_10)
        mark(employee, MON_9, Att.ON_LEAVE)
        mark(employee, TUE_10, Att.ON_LEAVE)
        result = figures(employee)
        assert result["unpaid_leave_days"] == 0
        assert result["lop_days"] == 0
        assert result["net_salary"] == D("68000.00")

    def test_leave_that_started_last_month_counts_only_this_months_days(
        self, make_employee, leave_types
    ):
        employee = make_employee()
        leave(employee, leave_types["LOP"], date(2026, 10, 30), date(2026, 11, 3))
        assert figures(employee)["unpaid_leave_days"] == 2        # 2 and 3 November

    def test_a_half_day_inside_unpaid_leave_is_only_half_deducted_once(
        self, make_employee, leave_types
    ):
        employee = make_employee()
        leave(employee, leave_types["LOP"], MON_9, TUE_10)
        mark(employee, MON_9, Att.HALF_DAY)
        result = figures(employee)
        assert result["half_days"] == 1
        assert result["unpaid_leave_days"] == 1
        assert result["lop_days"] == D("1.5")
        assert result["lop_deduction"] == D("5000.00")
        assert result["net_salary"] == D("63000.00")

    def test_allowances_bonus_and_deductions_flow_through(self, make_employee):
        employee = make_employee()
        mark(employee, MON_9)
        result = figures(
            employee, other_allowances=5000, bonus=3000, tds=2000, other_deductions=500
        )
        assert result["gross_earnings"] == D("78000.00")          # 70,000 + 5,000 + 3,000
        assert result["lop_deduction"] == D("3571.43")            # bonus is not prorated
        assert result["total_deductions"] == D("8071.43")
        assert result["net_salary"] == D("69928.57")

    def test_money_is_rounded_to_paise(self, make_employee):
        result = figures(make_employee(basic_salary=D("33333.33")))
        for name in ("hra", "gross_earnings", "provident_fund", "net_salary"):
            assert result[name] == result[name].quantize(D("0.01"))

    @pytest.mark.parametrize("field", ["other_allowances", "bonus", "tds", "other_deductions"])
    def test_negative_inputs_are_refused(self, make_employee, field):
        with pytest.raises(services.PayrollError, match="cannot be negative"):
            figures(make_employee(), **{field: -1})

    def test_deductions_larger_than_the_earnings_are_refused(self, make_employee):
        employee = make_employee(basic_salary=D("5000"))          # gross 7,000
        with pytest.raises(services.PayrollError, match="Deductions are more than the earnings"):
            figures(employee, tds=7000)

    def test_no_basic_salary_is_refused(self, make_employee):
        with pytest.raises(services.PayrollError, match="has no basic salary set"):
            figures(make_employee(basic_salary=D("0")))

    def test_employee_who_joined_later_is_refused(self, make_employee):
        employee = make_employee(date_of_joining=date(2026, 12, 1))
        with pytest.raises(services.PayrollError, match="was not employed during November 2026"):
            figures(employee)

    def test_employee_who_left_earlier_is_refused(self, make_employee):
        employee = make_employee(date_of_exit=date(2026, 10, 31),
                                 status=Employee.Status.TERMINATED)
        with pytest.raises(services.PayrollError, match="was not employed during November 2026"):
            figures(employee)

    def test_employed_only_over_a_weekend_is_refused(self, make_employee):
        employee = make_employee(date_of_joining=date(2026, 11, 28),
                                 date_of_exit=date(2026, 11, 29),
                                 status=Employee.Status.TERMINATED)
        with pytest.raises(services.PayrollError, match="has no working days in November 2026"):
            figures(employee)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
class TestHelpers:
    @pytest.mark.parametrize(
        "value, expected",
        [(None, "0.00"), ("", "0.00"), (1, "1.00"), ("2.345", "2.35"), (D("2.344"), "2.34"),
         (D("1666.666666"), "1666.67")],
    )
    def test_money(self, value, expected):
        assert services.money(value) == D(expected)

    def test_previous_month(self):
        assert services.previous_month() == (2026, 11)            # frozen clock: 14 Dec 2026
        assert services.previous_month(date(2027, 1, 5)) == (2026, 12)
        assert services.previous_month(date(2026, 3, 31)) == (2026, 2)

    def test_a_month_has_ended_only_after_its_last_day(self, set_clock):
        assert services.period_has_ended(2026, 11)
        assert not services.period_has_ended(2026, 12)
        set_clock(2026, 12, 31, 23, 59)
        assert not services.period_has_ended(2026, 12)
        set_clock(2027, 1, 1, 0, 1)
        assert services.period_has_ended(2026, 12)

    @pytest.mark.parametrize(
        "number, expected",
        [
            ("", ""), ("1234", "1234"), ("123456789012", "XXXXXXXX9012"),
            ("12345678901234567", "XXXXXXXXXXXXX4567"),
        ],
    )
    def test_masked_bank_account(self, make_employee, number, expected):
        employee = make_employee(bank_account_number=number)
        assert services.masked_bank_account(employee) == expected

    def test_company_info_has_a_default_and_can_be_set(self, settings):
        info = services.get_company_info()
        assert info["name"]
        settings.COMPANY_NAME = "Acme Pvt Ltd"
        settings.COMPANY_ADDRESS = "12 MG Road, Bengaluru"
        assert services.get_company_info() == {
            "name": "Acme Pvt Ltd", "address": "12 MG Road, Bengaluru",
        }

    @pytest.mark.parametrize(
        "amount, expected",
        [
            (0, "₹0.00"), (None, "₹0.00"), (999, "₹999.00"), (1000, "₹1,000.00"),
            (68000, "₹68,000.00"), (100000, "₹1,00,000.00"), (1234567.5, "₹12,34,567.50"),
            (D("12345678.9"), "₹1,23,45,678.90"), (-1500, "-₹1,500.00"),
        ],
    )
    def test_format_inr_uses_indian_grouping(self, amount, expected):
        assert format_inr(amount) == expected


# ---------------------------------------------------------------------------
# Generating payroll
# ---------------------------------------------------------------------------
class TestGenerate:
    def test_creates_a_draft_with_every_figure_stored(self, make_employee, site_admin):
        employee = make_employee()
        payroll = draft(employee, bonus=1000, performed_by=site_admin)
        payroll.refresh_from_db()
        assert payroll.status == Status.DRAFT
        assert (payroll.year, payroll.month) == (2026, 11)
        assert payroll.working_days == 21
        assert payroll.basic_salary == D("50000.00")
        assert payroll.bonus == D("1000.00")
        assert payroll.gross_earnings == D("71000.00")
        assert payroll.net_salary == D("69000.00")
        assert payroll.paid_on is None
        assert payroll.created_by == site_admin
        assert payroll.updated_by == site_admin

    def test_later_salary_changes_never_rewrite_an_old_payslip(self, make_employee):
        employee = make_employee()
        payroll = draft(employee)
        employee.basic_salary = D("90000")
        employee.save()
        payroll.refresh_from_db()
        assert payroll.basic_salary == D("50000.00")
        assert payroll.net_salary == D("68000.00")

    def test_only_one_payroll_per_employee_per_month(self, make_employee):
        employee = make_employee()
        draft(employee)
        with pytest.raises(services.PayrollError, match="already exists for 11/2026"):
            draft(employee)
        assert Payroll.objects.count() == 1

    @pytest.mark.parametrize("year, month", [(2026, 12), (2027, 1)])
    def test_a_month_that_has_not_ended_is_refused(self, make_employee, year, month):
        with pytest.raises(services.PayrollError, match="already ended"):
            draft(make_employee(), year, month)
        assert Payroll.objects.count() == 0

    @pytest.mark.parametrize("month", [0, 13])
    def test_an_impossible_month_is_refused(self, make_employee, month):
        with pytest.raises(services.PayrollError, match="between 1 and 12"):
            draft(make_employee(), 2026, month)

    def test_a_month_can_be_generated_once_it_has_ended(self, make_employee, set_clock):
        employee = make_employee()
        set_clock(2027, 1, 4)
        payroll = draft(employee, 2026, 12)
        assert payroll.working_days == 23
        assert payroll.net_salary == D("68000.00")

    def test_a_failed_calculation_leaves_nothing_behind(self, make_employee):
        with pytest.raises(services.PayrollError):
            draft(make_employee(basic_salary=D("0")))
        assert Payroll.objects.count() == 0


class TestBulkGenerate:
    def test_one_draft_per_eligible_employee(self, make_employee, site_admin):
        make_employee()
        make_employee()
        make_employee(date_of_joining=date(2026, 12, 1))          # not yet employed in November
        make_employee(date_of_exit=date(2026, 10, 31),            # left before November
                      status=Employee.Status.TERMINATED)
        make_employee(status=Employee.Status.INACTIVE)            # inactive, no exit date
        late = make_employee(date_of_joining=date(2026, 11, 30))  # joined on the last day
        result = services.generate_bulk(2026, 11, performed_by=site_admin)
        assert result == {"created": 3, "existing": 0, "failed": []}
        assert Payroll.objects.filter(employee=late).exists()
        assert set(Payroll.objects.values_list("status", flat=True)) == {Status.DRAFT}
        assert set(Payroll.objects.values_list("created_by", flat=True)) == {site_admin.pk}

    def test_running_it_again_creates_nothing_new(self, make_employee):
        make_employee()
        make_employee()
        services.generate_bulk(2026, 11)
        assert services.generate_bulk(2026, 11) == {"created": 0, "existing": 2, "failed": []}
        assert Payroll.objects.count() == 2

    def test_one_failure_does_not_block_the_others(self, make_employee):
        make_employee()
        broken = make_employee(basic_salary=D("0"))
        result = services.generate_bulk(2026, 11)
        assert result["created"] == 1
        assert [(employee, reason) for employee, reason in result["failed"]] == [
            (broken, f"{broken.full_name} has no basic salary set.")
        ]

    def test_a_department_can_be_picked(self, make_employee, make_department, department):
        sales = make_department(name="Sales", code="SAL")
        make_employee(department=sales)
        make_employee(department=department)
        result = services.generate_bulk(2026, 11, department=sales)
        assert result["created"] == 1
        assert Payroll.objects.get().employee.department == sales

    def test_the_unmarked_days_option_is_passed_on(self, make_employee):
        make_employee()
        services.generate_bulk(2026, 11, count_unmarked_as_absent=True)
        payroll = Payroll.objects.get()
        assert payroll.count_unmarked_as_absent is True
        assert payroll.lop_days == 21                             # nothing was marked at all

    def test_a_month_that_has_not_ended_is_refused(self, make_employee):
        make_employee()
        with pytest.raises(services.PayrollError, match="already ended"):
            services.generate_bulk(2026, 12)

    def test_payable_employees_for_a_month(self, make_employee):
        current = make_employee()
        leaver = make_employee(date_of_exit=date(2026, 11, 1), status=Employee.Status.TERMINATED)
        make_employee(date_of_joining=date(2026, 12, 1))
        make_employee(date_of_exit=date(2026, 10, 31), status=Employee.Status.TERMINATED)
        assert list(services.payable_employees(2026, 11)) == [current, leaver]


# ---------------------------------------------------------------------------
# Adjust, pay, reopen, delete
# ---------------------------------------------------------------------------
class TestRecalculate:
    def test_picks_up_a_salary_change(self, make_employee):
        employee = make_employee()
        payroll = draft(employee)
        employee.basic_salary = D("60000")
        employee.save()
        result = services.recalculate_payroll(payroll)
        assert result.basic_salary == D("60000.00")
        assert result.hra == D("24000.00")
        assert result.gross_earnings == D("84000.00")
        assert result.net_salary == D("82000.00")

    def test_picks_up_new_attendance(self, make_employee):
        employee = make_employee()
        payroll = draft(employee)
        mark(employee, MON_9)
        result = services.recalculate_payroll(payroll)
        assert result.absent_days == 1
        assert result.net_salary == D("64666.67")
        assert Payroll.objects.get(pk=payroll.pk).net_salary == D("64666.67")

    def test_stored_inputs_stay_unless_changed(self, make_employee, site_admin):
        payroll = draft(make_employee(), bonus=5000, tds=1000)
        same = services.recalculate_payroll(payroll, performed_by=site_admin)
        assert (same.bonus, same.tds) == (D("5000.00"), D("1000.00"))
        assert same.updated_by == site_admin

        changed = services.recalculate_payroll(payroll, tds=0)
        assert (changed.bonus, changed.tds) == (D("5000.00"), D("0.00"))
        assert changed.net_salary == D("73000.00")                # 68,000 + 5,000 bonus

    def test_a_bonus_adds_to_gross_and_net(self, make_employee):
        result = services.recalculate_payroll(draft(make_employee()), bonus=5000)
        assert result.gross_earnings == D("75000.00")
        assert result.net_salary == D("73000.00")

    def test_notes_are_trimmed_and_kept_when_not_given(self, make_employee):
        payroll = draft(make_employee())
        noted = services.recalculate_payroll(payroll, notes="  Diwali bonus  ")
        assert noted.notes == "Diwali bonus"
        assert services.recalculate_payroll(payroll, bonus=1).notes == "Diwali bonus"

    def test_the_unmarked_days_option_can_be_switched(self, make_employee):
        employee = make_employee()
        payroll = draft(employee)
        assert payroll.lop_days == 0
        strict = services.recalculate_payroll(payroll, count_unmarked_as_absent=True)
        assert strict.count_unmarked_as_absent is True
        assert strict.lop_days == 21

    def test_paid_payroll_cannot_be_changed(self, make_employee):
        payroll = paid(make_employee())
        with pytest.raises(services.PayrollError, match="Only draft payroll can be changed"):
            services.recalculate_payroll(payroll, bonus=100)
        payroll.refresh_from_db()
        assert payroll.bonus == 0

    def test_a_refused_change_leaves_the_stored_payroll_alone(self, make_employee):
        payroll = draft(make_employee(basic_salary=D("5000")))
        with pytest.raises(services.PayrollError):
            services.recalculate_payroll(payroll, tds=7000)
        payroll.refresh_from_db()
        assert payroll.tds == 0
        assert payroll.net_salary == D("6400.00")


class TestMarkPaid:
    def test_marks_paid_with_date_and_reference(self, make_employee, site_admin):
        payroll = draft(make_employee())
        result = services.mark_paid(
            payroll, paid_on=date(2026, 12, 10), reference="  UTR-77  ", performed_by=site_admin
        )
        assert result.status == Status.PAID
        stored = Payroll.objects.get(pk=payroll.pk)
        assert stored.is_paid
        assert stored.paid_on == date(2026, 12, 10)
        assert stored.payment_reference == "UTR-77"
        assert stored.updated_by == site_admin
        assert stored.net_salary == D("68000.00")                 # figures untouched

    def test_the_payment_date_defaults_to_today(self, make_employee):
        payroll = draft(make_employee())
        services.mark_paid(payroll)
        assert Payroll.objects.get(pk=payroll.pk).paid_on == TODAY

    def test_today_is_allowed_but_tomorrow_is_not(self, make_employee):
        first, second = draft(make_employee()), draft(make_employee())
        services.mark_paid(first, paid_on=TODAY)
        with pytest.raises(services.PayrollError, match="cannot be in the future"):
            services.mark_paid(second, paid_on=TODAY + timedelta(days=1))
        assert Payroll.objects.get(pk=second.pk).is_draft

    def test_it_can_only_be_paid_once(self, make_employee):
        payroll = draft(make_employee())
        services.mark_paid(payroll)
        with pytest.raises(services.PayrollError, match="already marked as paid"):
            services.mark_paid(payroll)

    def test_a_whole_month_can_be_paid_at_once(self, make_employee, site_admin):
        employees = [make_employee() for _ in range(3)]
        for employee in employees:
            draft(employee)
        october = draft(employees[0], month=10)
        already = paid(make_employee())

        count = services.mark_month_paid(
            2026, 11, paid_on=date(2026, 12, 12), reference=" BATCH-9 ", performed_by=site_admin
        )
        assert count == 3                                          # the already-paid one is skipped
        november = Payroll.objects.filter(year=2026, month=11)
        assert set(november.values_list("status", flat=True)) == {Status.PAID}
        assert Payroll.objects.get(pk=already.pk).payment_reference == "UTR-1"
        batch = november.exclude(pk=already.pk)
        assert set(batch.values_list("paid_on", flat=True)) == {date(2026, 12, 12)}
        assert set(batch.values_list("payment_reference", flat=True)) == {"BATCH-9"}
        assert Payroll.objects.get(pk=october.pk).is_draft         # another month is untouched
        assert services.mark_month_paid(2026, 11) == 0

    def test_a_whole_month_cannot_be_paid_in_the_future(self, make_employee):
        draft(make_employee())
        with pytest.raises(services.PayrollError, match="cannot be in the future"):
            services.mark_month_paid(2026, 11, paid_on=TODAY + timedelta(days=1))
        assert Payroll.objects.get().is_draft


class TestReopenAndDelete:
    def test_reopen_returns_a_paid_payroll_to_draft(self, make_employee, site_admin):
        payroll = paid(make_employee())
        result = services.reopen_payroll(payroll, performed_by=site_admin)
        assert result.is_draft
        stored = Payroll.objects.get(pk=payroll.pk)
        assert stored.is_draft
        assert stored.paid_on is None
        assert stored.payment_reference == ""
        assert stored.updated_by == site_admin

    def test_only_paid_payroll_can_be_reopened(self, make_employee):
        with pytest.raises(services.PayrollError, match="Only paid payroll can be reopened"):
            services.reopen_payroll(draft(make_employee()))

    def test_a_draft_can_be_deleted(self, make_employee):
        payroll = draft(make_employee())
        services.delete_draft(payroll)
        assert Payroll.objects.count() == 0

    def test_a_paid_payroll_can_never_be_deleted(self, make_employee):
        payroll = paid(make_employee())
        with pytest.raises(services.PayrollError, match="Paid payroll cannot be deleted"):
            services.delete_draft(payroll)
        assert Payroll.objects.filter(pk=payroll.pk).exists()

    def test_a_deleted_draft_can_be_generated_again(self, make_employee):
        employee = make_employee()
        services.delete_draft(draft(employee))
        assert draft(employee).net_salary == D("68000.00")


# ---------------------------------------------------------------------------
# Who can see what
# ---------------------------------------------------------------------------
class TestVisibility:
    @staticmethod
    def seen(user):
        return set(services.payrolls_visible_to(user).values_list("pk", flat=True))

    def test_admin_and_hr_see_everything_including_drafts(self, scene, hr_user, site_admin):
        everything = set(Payroll.objects.values_list("pk", flat=True))
        assert len(everything) == 3
        assert self.seen(hr_user) == everything
        assert self.seen(site_admin) == everything

    def test_an_employee_sees_only_their_own_paid_payroll(self, scene):
        assert self.seen(scene.user) == {scene.my_oct.pk}

    def test_a_manager_is_treated_like_any_other_employee(self, manager_user, scene):
        mine = paid(manager_user.employee)
        assert self.seen(manager_user) == {mine.pk}

    def test_a_draft_appears_once_it_is_paid(self, scene):
        services.mark_paid(scene.my_nov)
        assert self.seen(scene.user) == {scene.my_oct.pk, scene.my_nov.pk}

    def test_a_login_without_an_employee_sees_nothing(self, make_user, scene):
        assert self.seen(make_user("nobody", role=Role.EMPLOYEE)) == set()

    def test_anonymous_visitors_see_nothing(self, scene):
        assert self.seen(AnonymousUser()) == set()


class TestFilter:
    @pytest.fixture
    def rows(self, make_employee, make_department):
        sales = make_department(name="Sales", code="SAL")
        asha = make_employee(first_name="Asha", last_name="Rao")
        ravi = make_employee(first_name="Ravi", last_name="Iyer", department=sales)
        return SimpleNamespace(
            sales=sales, asha=asha, ravi=ravi,
            asha_nov=draft(asha), ravi_nov=paid(ravi), ravi_oct=paid(ravi, month=10),
        )

    @staticmethod
    def pks(queryset):
        return set(queryset.values_list("pk", flat=True))

    def test_without_criteria_everything_is_returned(self, rows):
        assert len(self.pks(services.filter_payrolls(Payroll.objects.all()))) == 3

    def test_search_by_name_or_employee_id_matches_every_word(self, rows):
        everything = Payroll.objects.all()
        assert self.pks(services.filter_payrolls(everything, q="asha")) == {rows.asha_nov.pk}
        assert self.pks(services.filter_payrolls(everything, q="iyer")) == {
            rows.ravi_nov.pk, rows.ravi_oct.pk,
        }
        assert self.pks(services.filter_payrolls(everything, q="ravi iyer")) == {
            rows.ravi_nov.pk, rows.ravi_oct.pk,
        }
        assert self.pks(services.filter_payrolls(everything, q="asha iyer")) == set()
        by_id = services.filter_payrolls(everything, q=rows.asha.employee_id.lower())
        assert self.pks(by_id) == {rows.asha_nov.pk}

    def test_month_department_and_status(self, rows):
        everything = Payroll.objects.all()
        assert self.pks(services.filter_payrolls(everything, month=date(2026, 10, 1))) == {
            rows.ravi_oct.pk,
        }
        assert self.pks(services.filter_payrolls(everything, department=rows.sales)) == {
            rows.ravi_nov.pk, rows.ravi_oct.pk,
        }
        assert self.pks(services.filter_payrolls(everything, status=Status.DRAFT)) == {
            rows.asha_nov.pk,
        }

    def test_criteria_combine(self, rows):
        result = services.filter_payrolls(
            Payroll.objects.all(), q="ravi", month=date(2026, 11, 1), status=Status.PAID
        )
        assert self.pks(result) == {rows.ravi_nov.pk}


# ---------------------------------------------------------------------------
# Numbers for lists, the dashboard and the CSV register
# ---------------------------------------------------------------------------
class TestSummaries:
    def test_summarize(self, make_employee):
        draft(make_employee())
        draft(make_employee())
        assert services.summarize(Payroll.objects.all()) == {
            "count": 2, "gross": D("140000.00"), "deductions": D("4000.00"), "net": D("136000.00"),
        }

    def test_summarize_with_nothing_returns_zeros(self):
        result = services.summarize(Payroll.objects.none())
        assert result["count"] == 0
        assert result["gross"] == result["deductions"] == result["net"] == 0

    def test_dashboard_stats_cover_the_last_finished_month(self, make_employee):
        first, second, third = make_employee(), make_employee(), make_employee()
        draft(first)
        paid(second)
        draft(third, month=10)                                    # another month: not counted
        stats = services.get_payroll_stats()
        assert (stats["year"], stats["month"]) == (2026, 11)
        assert stats["count"] == 2
        assert stats["drafts"] == 1
        assert stats["paid"] == 1
        assert stats["missing"] == 1                              # `third` has no November payroll
        assert stats["net"] == D("136000.00")

    def test_csv_register(self, make_employee):
        make_employee(first_name="Asha", last_name="Rao")
        services.generate_bulk(2026, 11)
        paid_one = Payroll.objects.get()
        services.mark_paid(paid_one, paid_on=date(2026, 12, 10), reference="UTR-5")

        buffer = io.StringIO()
        services.write_payroll_csv(Payroll.objects.all(), buffer)
        rows = list(csv.reader(io.StringIO(buffer.getvalue())))
        header = rows[0]
        assert header[:3] == ["Payslip no.", "Employee ID", "Employee"]
        assert len(rows) == 2
        assert len(header) == len(rows[1])
        row = dict(zip(header, rows[1]))
        assert row["Payslip no."] == paid_one.payslip_number
        assert row["Employee"] == "Asha Rao"
        assert row["Department"] == "Engineering"
        assert row["Period"] == "November 2026"
        assert row["Working days"] == "21"
        assert row["Net salary"] == "68000.00"
        assert row["Status"] == "Paid"
        assert row["Paid on"] == "2026-12-10"
        assert row["Payment reference"] == "UTR-5"

    def test_csv_stops_spreadsheet_formulas_running(self, make_employee):
        make_employee(first_name="=SUM(1)", last_name="Evil")
        services.generate_bulk(2026, 11)
        buffer = io.StringIO()
        services.write_payroll_csv(Payroll.objects.all(), buffer)
        rows = list(csv.DictReader(io.StringIO(buffer.getvalue())))
        assert rows[0]["Employee"] == "'=SUM(1) Evil"


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------
class TestGenerateForm:
    def test_a_finished_month_is_accepted(self):
        form = PayrollGenerateForm(generate_data())
        assert form.is_valid(), form.errors
        assert form.cleaned_data["month"] == date(2026, 11, 1)
        assert form.cleaned_data["employee"] is None
        assert form.cleaned_data["count_unmarked_as_absent"] is False

    def test_it_starts_on_the_previous_month(self):
        assert PayrollGenerateForm().fields["month"].initial == date(2026, 11, 1)

    @pytest.mark.parametrize("month", ["2026-12", "2027-01", "2030-06"])
    def test_a_month_that_has_not_ended_is_rejected(self, month):
        form = PayrollGenerateForm(generate_data(month=month))
        assert not form.is_valid()
        assert "already ended" in form.errors["month"][0]

    @pytest.mark.parametrize("month", ["", "November", "2026-13", "11/2026"])
    def test_a_bad_month_is_rejected(self, month):
        assert "month" in PayrollGenerateForm(generate_data(month=month)).errors

    def test_the_department_is_ignored_when_an_employee_is_chosen(
        self, make_employee, make_department
    ):
        employee, sales = make_employee(), make_department(name="Sales", code="SAL")
        form = PayrollGenerateForm(generate_data(employee=employee.pk, department=sales.pk))
        assert form.is_valid(), form.errors
        assert form.cleaned_data["employee"] == employee
        assert form.cleaned_data["department"] is None

    def test_the_department_is_kept_for_everyone(self, make_department):
        sales = make_department(name="Sales", code="SAL")
        form = PayrollGenerateForm(generate_data(department=sales.pk, unmarked=True))
        assert form.is_valid(), form.errors
        assert form.cleaned_data["department"] == sales
        assert form.cleaned_data["count_unmarked_as_absent"] is True


class TestAdjustmentForm:
    def test_valid_amounts(self, make_employee):
        form = PayrollAdjustmentForm(
            adjust_data(bonus="2500.50", notes="Festival bonus"), instance=draft(make_employee())
        )
        assert form.is_valid(), form.errors
        assert form.cleaned_data["bonus"] == D("2500.50")

    @pytest.mark.parametrize("field", ["other_allowances", "bonus", "tds", "other_deductions"])
    def test_negative_amounts_are_rejected(self, make_employee, field):
        form = PayrollAdjustmentForm(adjust_data(**{field: "-1"}), instance=draft(make_employee()))
        assert field in form.errors

    @pytest.mark.parametrize("field", ["other_allowances", "bonus", "tds", "other_deductions"])
    def test_amounts_are_required(self, make_employee, field):
        data = adjust_data()
        del data[field]
        assert field in PayrollAdjustmentForm(data, instance=draft(make_employee())).errors

    def test_calculated_fields_cannot_be_edited(self):
        assert set(PayrollAdjustmentForm.base_fields) == {
            "other_allowances", "bonus", "tds", "other_deductions",
            "count_unmarked_as_absent", "notes",
        }


class TestPaymentForms:
    def test_valid(self):
        form = MarkPaidForm(pay_data())
        assert form.is_valid(), form.errors
        assert form.cleaned_data["paid_on"] == TODAY

    def test_the_date_starts_on_today(self):
        assert MarkPaidForm().fields["paid_on"].initial == TODAY

    def test_a_future_date_is_rejected(self):
        form = MarkPaidForm(pay_data(paid_on="2026-12-15"))
        assert "cannot be in the future" in form.errors["paid_on"][0]

    def test_the_date_is_required_but_the_reference_is_not(self):
        form = MarkPaidForm({"paid_on": "", "payment_reference": ""})
        assert "paid_on" in form.errors
        assert "payment_reference" not in form.errors

    def test_the_bulk_form_needs_a_real_month(self):
        assert BulkMarkPaidForm(pay_data(year="2026", month="11")).is_valid()
        for year, month in (("2026", "0"), ("2026", "13"), ("1999", "11"), ("2101", "11"),
                            ("", "11"), ("2026", "")):
            form = BulkMarkPaidForm(pay_data(year=year, month=month))
            assert not form.is_valid(), (year, month)


class TestFilterForm:
    def test_everything_is_optional(self):
        assert PayrollFilterForm({}).is_valid()

    def test_valid_filters(self, department):
        form = PayrollFilterForm(
            {"q": "asha", "month": "2026-11", "department": department.pk, "status": "paid"}
        )
        assert form.is_valid(), form.errors
        assert form.cleaned_data["month"] == date(2026, 11, 1)

    def test_bad_values_are_rejected(self):
        form = PayrollFilterForm({"month": "2026-13", "status": "unknown"})
        assert not form.is_valid()
        assert {"month", "status"} <= set(form.errors)


# ---------------------------------------------------------------------------
# Views: access
# ---------------------------------------------------------------------------
READ_VIEWS = ["payroll:list", "payroll:detail", "payroll:payslip", "payroll:payslip_pdf"]
HR_VIEWS = [
    ("payroll:generate", False, "get"),
    ("payroll:export", False, "get"),
    ("payroll:bulk_mark_paid", False, "post"),
    ("payroll:adjust", True, "get"),
    ("payroll:recalculate", True, "post"),
    ("payroll:mark_paid", True, "post"),
    ("payroll:delete", True, "post"),
]


def url_for(name, payroll=None):
    return reverse(name, args=[payroll.pk] if payroll else [])


class TestAccess:
    @pytest.mark.parametrize("name", READ_VIEWS)
    def test_anonymous_visitors_are_sent_to_the_login_page(self, client, scene, name):
        needs_pk = name != "payroll:list"
        response = client.get(url_for(name, scene.my_oct if needs_pk else None))
        assert response.status_code == 302
        assert response.url.startswith(reverse("login"))

    @pytest.mark.parametrize("name, needs_pk, method", HR_VIEWS)
    def test_anonymous_visitors_cannot_use_hr_pages(self, client, scene, name, needs_pk, method):
        url = url_for(name, scene.my_nov if needs_pk else None)
        response = getattr(client, method)(url)
        assert response.status_code == 302
        assert response.url.startswith(reverse("login"))

    @pytest.mark.parametrize("name, needs_pk, method", HR_VIEWS)
    def test_employees_and_managers_get_403_on_hr_pages(
        self, client_for, scene, manager_user, name, needs_pk, method
    ):
        url = url_for(name, scene.my_nov if needs_pk else None)
        for user in (scene.user, manager_user):
            assert getattr(client_for(user), method)(url).status_code == 403
        assert Payroll.objects.get(pk=scene.my_nov.pk).is_draft   # nothing happened

    def test_post_only_pages_refuse_get(self, client_for, site_admin, scene):
        client = client_for(site_admin)
        for name in ("payroll:recalculate", "payroll:mark_paid", "payroll:delete"):
            assert client.get(url_for(name, scene.my_nov)).status_code == 405
        assert client.get(reverse("payroll:bulk_mark_paid")).status_code == 405


# ---------------------------------------------------------------------------
# Views: list, detail, payslip, PDF, export
# ---------------------------------------------------------------------------
class TestListView:
    @staticmethod
    def shown(response):
        return {payroll.pk for payroll in response.context["payrolls"]}

    def test_hr_sees_every_payroll(self, client_for, hr_user, scene):
        response = client_for(hr_user).get(reverse("payroll:list"))
        assert response.status_code == 200
        assert self.shown(response) == {scene.my_oct.pk, scene.my_nov.pk, scene.their_nov.pk}
        assert response.context["can_manage"] is True
        assert response.context["totals"]["count"] == 3

    def test_an_employee_sees_only_their_own_paid_payroll(self, client_for, scene):
        response = client_for(scene.user).get(reverse("payroll:list"))
        assert response.status_code == 200
        assert self.shown(response) == {scene.my_oct.pk}
        assert response.context["can_manage"] is False
        assert response.context["totals"]["count"] == 1
        assert scene.colleague.full_name not in response.content.decode()

    def test_filters(self, client_for, site_admin, scene):
        client, url = client_for(site_admin), reverse("payroll:list")
        assert self.shown(client.get(url, {"status": "draft"})) == {scene.my_nov.pk}
        assert self.shown(client.get(url, {"month": "2026-10"})) == {scene.my_oct.pk}
        assert self.shown(client.get(url, {"q": "meera"})) == {scene.their_nov.pk}
        assert self.shown(client.get(url, {"department": scene.mine.department_id})) == {
            scene.my_oct.pk, scene.my_nov.pk, scene.their_nov.pk,
        }
        assert self.shown(client.get(url, {"q": "nobody-by-this-name"})) == set()

    def test_totals_follow_the_filter(self, client_for, site_admin, scene):
        response = client_for(site_admin).get(reverse("payroll:list"), {"month": "2026-11"})
        assert response.context["totals"]["count"] == 2
        assert response.context["totals"]["net"] == D("136000.00")

    def test_the_bulk_pay_form_needs_a_month_with_drafts(self, client_for, site_admin, scene):
        client, url = client_for(site_admin), reverse("payroll:list")

        november = client.get(url, {"month": "2026-11"})
        assert november.context["filter_month"] == date(2026, 11, 1)
        assert november.context["draft_count"] == 1
        assert november.context["bulk_pay_form"].initial == {"year": 2026, "month": 11}

        october = client.get(url, {"month": "2026-10"})               # nothing left to pay
        assert october.context["draft_count"] == 0
        assert october.context["bulk_pay_form"] is None

        assert client.get(url).context["bulk_pay_form"] is None       # no month picked

    def test_employees_never_get_the_bulk_pay_form(self, client_for, scene):
        response = client_for(scene.user).get(reverse("payroll:list"), {"month": "2026-10"})
        assert response.context["draft_count"] == 0
        assert response.context["bulk_pay_form"] is None

    def test_it_is_paginated(self, client_for, site_admin, make_employee):
        for _ in range(21):
            draft(make_employee())
        client, url = client_for(site_admin), reverse("payroll:list")
        first = client.get(url)
        assert first.context["page_obj"].paginator.count == 21
        assert first.context["page_obj"].paginator.num_pages == 2
        assert len(first.context["payrolls"]) == 20
        assert len(client.get(url, {"page": 2}).context["payrolls"]) == 1

    def test_an_empty_list_still_opens(self, client_for, site_admin):
        response = client_for(site_admin).get(reverse("payroll:list"))
        assert response.status_code == 200
        assert "No payroll has been generated yet" in response.content.decode()


class TestDetailAndPayslip:
    def test_hr_sees_a_draft_with_the_actions(self, client_for, hr_user, scene):
        response = client_for(hr_user).get(scene.my_nov.get_absolute_url())
        assert response.status_code == 200
        assert response.context["can_manage"] is True
        assert response.context["can_edit"] is True
        assert response.context["can_mark_paid"] is True
        assert response.context["can_delete"] is True
        assert response.context["mark_paid_form"] is not None
        page = response.content.decode()
        assert scene.mine.full_name in page
        assert scene.my_nov.payslip_number in page
        assert format_inr(scene.my_nov.net_salary) in page

    def test_a_paid_payroll_has_no_actions(self, client_for, hr_user, scene):
        response = client_for(hr_user).get(scene.my_oct.get_absolute_url())
        assert response.status_code == 200
        assert response.context["can_edit"] is False
        assert response.context["can_mark_paid"] is False
        assert response.context["can_delete"] is False
        assert response.context["mark_paid_form"] is None

    def test_an_employee_opens_their_own_paid_payroll(self, client_for, scene):
        response = client_for(scene.user).get(scene.my_oct.get_absolute_url())
        assert response.status_code == 200
        assert response.context["can_manage"] is False
        assert response.context["can_edit"] is False

    def test_an_employee_cannot_open_a_draft_or_someone_elses_payroll(self, client_for, scene):
        client = client_for(scene.user)
        assert client.get(scene.my_nov.get_absolute_url()).status_code == 404
        assert client.get(scene.their_nov.get_absolute_url()).status_code == 404

    def test_the_bank_account_is_masked(self, client_for, site_admin, make_employee):
        employee = make_employee(bank_account_number="123456789012")
        payroll = draft(employee)
        response = client_for(site_admin).get(payroll.get_absolute_url())
        assert response.context["masked_account"] == "XXXXXXXX9012"
        assert "123456789012" not in response.content.decode()

    def test_the_html_payslip(self, client_for, scene, settings):
        settings.COMPANY_NAME = "Acme Pvt Ltd"
        response = client_for(scene.user).get(url_for("payroll:payslip", scene.my_oct))
        assert response.status_code == 200
        assert response.context["employee"] == scene.mine
        assert response.context["company"]["name"] == "Acme Pvt Ltd"
        page = response.content.decode()
        assert "Acme Pvt Ltd" in page
        assert scene.my_oct.payslip_number in page
        assert format_inr(scene.my_oct.net_salary) in page

    def test_payslip_visibility_matches_the_detail_page(self, client_for, hr_user, scene):
        employee_client = client_for(scene.user)
        assert employee_client.get(url_for("payroll:payslip", scene.my_nov)).status_code == 404
        assert employee_client.get(url_for("payroll:payslip", scene.their_nov)).status_code == 404
        assert client_for(hr_user).get(url_for("payroll:payslip", scene.my_nov)).status_code == 200


class TestPayslipPDF:
    def test_the_pdf_builder_returns_a_pdf(self, make_employee):
        pytest.importorskip("reportlab")
        payroll = draft(make_employee(first_name="Asha", bank_account_number="123456789012"),
                        bonus=2500)
        data = pdf_generator.build_payslip_pdf(payroll)
        assert isinstance(data, bytes)
        assert data.startswith(b"%PDF")
        assert len(data) > 1000

    def test_names_with_markup_characters_do_not_break_it(self, make_employee):
        pytest.importorskip("reportlab")
        payroll = draft(make_employee(first_name="R&D <b>", last_name="O'Neil & Sons"))
        assert pdf_generator.build_payslip_pdf(payroll).startswith(b"%PDF")

    def test_amounts_print_with_rs_not_the_rupee_symbol(self):
        assert pdf_generator._inr(1234567.5) == "Rs. 12,34,567.50"
        assert pdf_generator._inr(0) == "Rs. 0.00"

    def test_the_download(self, client_for, scene):
        pytest.importorskip("reportlab")
        response = client_for(scene.user).get(url_for("payroll:payslip_pdf", scene.my_oct))
        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        expected = f"Payslip_{scene.mine.employee_id}_2026-10.pdf"
        assert response["Content-Disposition"] == f'attachment; filename="{expected}"'
        assert response.content.startswith(b"%PDF")

    def test_nobody_gets_a_pdf_they_may_not_see(self, client_for, scene):
        client = client_for(scene.user)
        assert client.get(url_for("payroll:payslip_pdf", scene.my_nov)).status_code == 404
        assert client.get(url_for("payroll:payslip_pdf", scene.their_nov)).status_code == 404


class TestExport:
    def test_hr_downloads_the_register(self, client_for, site_admin, scene):
        response = client_for(site_admin).get(reverse("payroll:export"))
        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/csv")
        assert response["Content-Disposition"] == 'attachment; filename="payroll_20261214.csv"'
        text = response.content.decode("utf-8")
        assert text.startswith("\ufeff")                          # so Excel reads it as UTF-8
        rows = list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))
        assert {row["Payslip no."] for row in rows} == {
            scene.my_oct.payslip_number, scene.my_nov.payslip_number,
            scene.their_nov.payslip_number,
        }

    def test_it_exports_what_the_list_is_showing(self, client_for, site_admin, scene):
        response = client_for(site_admin).get(reverse("payroll:export"), {"status": "draft"})
        rows = list(csv.DictReader(io.StringIO(response.content.decode().lstrip("\ufeff"))))
        assert [row["Payslip no."] for row in rows] == [scene.my_nov.payslip_number]


# ---------------------------------------------------------------------------
# Views: generate
# ---------------------------------------------------------------------------
class TestGenerateView:
    url = reverse("payroll:generate")

    def test_the_form_opens(self, client_for, hr_user):
        response = client_for(hr_user).get(self.url)
        assert response.status_code == 200
        assert isinstance(response.context["form"], PayrollGenerateForm)

    def test_everyone_at_once(self, client_for, site_admin, make_employee, flash):
        make_employee()
        make_employee()
        response = client_for(site_admin).post(self.url, generate_data())
        assert response.status_code == 302
        assert response.url == f"{reverse('payroll:list')}?month=2026-11"
        assert "2 draft payroll(s) generated for November 2026." in flash(response)
        assert Payroll.objects.filter(status=Status.DRAFT).count() == 2

    def test_running_it_twice_reports_who_already_had_payroll(
        self, client_for, site_admin, make_employee, flash
    ):
        make_employee()
        client = client_for(site_admin)
        client.post(self.url, generate_data())
        response = client.post(self.url, generate_data())
        assert "1 employee(s) already had payroll for November 2026." in flash(response)
        assert Payroll.objects.count() == 1

    def test_people_who_cannot_be_calculated_are_reported_not_fatal(
        self, client_for, site_admin, make_employee, flash
    ):
        make_employee()
        broken = make_employee(first_name="Zero", last_name="Salary", basic_salary=D("0"))
        response = client_for(site_admin).post(self.url, generate_data())
        messages = flash(response)
        assert "1 draft payroll(s) generated for November 2026." in messages
        skipped = [m for m in messages if "were skipped" in m]
        assert skipped and broken.full_name in skipped[0] and "no basic salary" in skipped[0]
        assert Payroll.objects.count() == 1

    def test_nobody_to_pay(self, client_for, site_admin, flash):
        response = client_for(site_admin).post(self.url, generate_data())
        assert "There is nobody to generate payroll for in November 2026." in flash(response)

    def test_one_employee(self, client_for, site_admin, make_employee, flash):
        employee, other = make_employee(), make_employee()
        response = client_for(site_admin).post(self.url, generate_data(employee=employee.pk))
        payroll = Payroll.objects.get()
        assert payroll.employee == employee                       # not the other one
        assert response.url == payroll.get_absolute_url()
        assert any("was generated" in message for message in flash(response))
        assert other.payrolls.count() == 0

    def test_one_department(self, client_for, site_admin, make_employee, make_department):
        sales = make_department(name="Sales", code="SAL")
        make_employee()
        in_sales = make_employee(department=sales)
        client_for(site_admin).post(self.url, generate_data(department=sales.pk))
        assert list(Payroll.objects.values_list("employee", flat=True)) == [in_sales.pk]

    def test_the_unmarked_days_option(self, client_for, site_admin, make_employee):
        make_employee()
        client_for(site_admin).post(self.url, generate_data(unmarked=True))
        payroll = Payroll.objects.get()
        assert payroll.count_unmarked_as_absent is True
        assert payroll.lop_days == 21

    def test_a_single_duplicate_shows_an_error_on_the_form(
        self, client_for, site_admin, make_employee
    ):
        employee = make_employee()
        draft(employee)
        response = client_for(site_admin).post(self.url, generate_data(employee=employee.pk))
        assert response.status_code == 200
        assert "already exists" in response.context["form"].non_field_errors()[0]
        assert Payroll.objects.count() == 1

    def test_someone_who_was_not_employed_shows_an_error_on_the_form(
        self, client_for, site_admin, make_employee
    ):
        employee = make_employee(date_of_joining=date(2026, 12, 1))
        response = client_for(site_admin).post(self.url, generate_data(employee=employee.pk))
        assert response.status_code == 200
        assert "was not employed" in response.context["form"].non_field_errors()[0]

    def test_a_month_that_has_not_ended_is_refused(self, client_for, site_admin, make_employee):
        make_employee()
        response = client_for(site_admin).post(self.url, generate_data(month="2026-12"))
        assert response.status_code == 200
        assert "month" in response.context["form"].errors
        assert Payroll.objects.count() == 0


# ---------------------------------------------------------------------------
# Views: adjust, recalculate, pay, delete
# ---------------------------------------------------------------------------
class TestAdjustView:
    def test_the_form_opens_for_a_draft(self, client_for, hr_user, scene):
        response = client_for(hr_user).get(url_for("payroll:adjust", scene.my_nov))
        assert response.status_code == 200
        assert isinstance(response.context["form"], PayrollAdjustmentForm)

    def test_saving_recalculates_everything(self, client_for, site_admin, scene, flash):
        response = client_for(site_admin).post(
            url_for("payroll:adjust", scene.my_nov),
            adjust_data(bonus="5000", tds="1000", notes="Project bonus"),
        )
        assert response.status_code == 302
        assert response.url == scene.my_nov.get_absolute_url()
        assert f"Payroll for {scene.mine.full_name} was updated." in flash(response)
        payroll = Payroll.objects.get(pk=scene.my_nov.pk)
        assert payroll.bonus == D("5000.00")
        assert payroll.gross_earnings == D("75000.00")
        assert payroll.net_salary == D("72000.00")                # 68,000 + 5,000 - 1,000 TDS
        assert payroll.notes == "Project bonus"
        assert payroll.updated_by == site_admin

    def test_it_picks_up_attendance_marked_since_generation(self, client_for, site_admin, scene):
        mark(scene.mine, MON_9)
        client_for(site_admin).post(url_for("payroll:adjust", scene.my_nov), adjust_data())
        payroll = Payroll.objects.get(pk=scene.my_nov.pk)
        assert payroll.absent_days == 1
        assert payroll.net_salary == D("64666.67")

    def test_a_bad_amount_shows_the_form_again(self, client_for, site_admin, scene):
        response = client_for(site_admin).post(
            url_for("payroll:adjust", scene.my_nov), adjust_data(bonus="-5")
        )
        assert response.status_code == 200
        assert "bonus" in response.context["form"].errors
        assert Payroll.objects.get(pk=scene.my_nov.pk).bonus == 0

    def test_deductions_larger_than_the_pay_show_the_form_again(
        self, client_for, site_admin, make_employee
    ):
        payroll = draft(make_employee(basic_salary=D("5000")))
        response = client_for(site_admin).post(
            url_for("payroll:adjust", payroll), adjust_data(tds="7000")
        )
        assert response.status_code == 200
        assert "Deductions are more than the earnings" in response.context["form"].non_field_errors()[0]
        assert Payroll.objects.get(pk=payroll.pk).tds == 0

    def test_a_paid_payroll_is_sent_back_to_the_detail_page(
        self, client_for, site_admin, scene, flash
    ):
        client, url = client_for(site_admin), url_for("payroll:adjust", scene.my_oct)
        for response in (client.get(url), client.post(url, adjust_data(bonus="100"))):
            assert response.status_code == 302
            assert response.url == scene.my_oct.get_absolute_url()
            assert any("already paid" in message for message in flash(response))
        assert Payroll.objects.get(pk=scene.my_oct.pk).bonus == 0


class TestRecalculateView:
    def test_recalculates_a_draft(self, client_for, site_admin, scene, flash):
        mark(scene.mine, MON_9)
        response = client_for(site_admin).post(url_for("payroll:recalculate", scene.my_nov))
        assert response.status_code == 302
        assert response.url == scene.my_nov.get_absolute_url()
        assert any("was recalculated" in message for message in flash(response))
        assert Payroll.objects.get(pk=scene.my_nov.pk).net_salary == D("64666.67")

    def test_refuses_a_paid_payroll(self, client_for, site_admin, scene, flash):
        mark(scene.mine, MON_9)
        response = client_for(site_admin).post(url_for("payroll:recalculate", scene.my_oct))
        assert any("Only draft payroll can be changed" in message for message in flash(response))
        assert Payroll.objects.get(pk=scene.my_oct.pk).absent_days == 0

    def test_an_unknown_payroll_is_a_404(self, client_for, site_admin):
        assert client_for(site_admin).post(reverse("payroll:recalculate", args=[999])).status_code == 404


class TestMarkPaidView:
    def test_marks_a_draft_as_paid(self, client_for, hr_user, scene, flash):
        response = client_for(hr_user).post(url_for("payroll:mark_paid", scene.my_nov), pay_data())
        assert response.status_code == 302
        assert response.url == scene.my_nov.get_absolute_url()
        assert f"Payroll for {scene.mine.full_name} was marked as paid." in flash(response)
        payroll = Payroll.objects.get(pk=scene.my_nov.pk)
        assert payroll.is_paid
        assert payroll.paid_on == TODAY
        assert payroll.payment_reference == "UTR-1001"
        assert payroll.updated_by == hr_user

    def test_a_future_date_is_refused(self, client_for, site_admin, scene, flash):
        response = client_for(site_admin).post(
            url_for("payroll:mark_paid", scene.my_nov), pay_data(paid_on="2026-12-15")
        )
        assert any(
            m.startswith("Could not mark as paid") and "future" in m for m in flash(response)
        )
        assert Payroll.objects.get(pk=scene.my_nov.pk).is_draft

    def test_a_missing_date_is_refused(self, client_for, site_admin, scene, flash):
        response = client_for(site_admin).post(
            url_for("payroll:mark_paid", scene.my_nov), pay_data(paid_on="")
        )
        assert any(m.startswith("Could not mark as paid") for m in flash(response))
        assert Payroll.objects.get(pk=scene.my_nov.pk).is_draft

    def test_it_cannot_be_paid_twice(self, client_for, site_admin, scene, flash):
        response = client_for(site_admin).post(
            url_for("payroll:mark_paid", scene.my_oct), pay_data(payment_reference="OTHER")
        )
        assert any("already marked as paid" in message for message in flash(response))
        assert Payroll.objects.get(pk=scene.my_oct.pk).payment_reference == "UTR-1"


class TestBulkMarkPaidView:
    url = reverse("payroll:bulk_mark_paid")

    def test_pays_every_draft_of_the_month(self, client_for, site_admin, make_employee, flash):
        for _ in range(3):
            draft(make_employee())
        response = client_for(site_admin).post(self.url, pay_data(year="2026", month="11"))
        assert response.status_code == 302
        assert response.url == f"{reverse('payroll:list')}?month=2026-11"
        assert "3 payroll(s) were marked as paid." in flash(response)
        assert set(Payroll.objects.values_list("status", flat=True)) == {Status.PAID}
        assert set(Payroll.objects.values_list("payment_reference", flat=True)) == {"UTR-1001"}

    def test_other_months_are_left_alone(self, client_for, site_admin, make_employee):
        employee = make_employee()
        october = draft(employee, month=10)
        draft(employee)
        client_for(site_admin).post(self.url, pay_data(year="2026", month="11"))
        assert Payroll.objects.get(pk=october.pk).is_draft

    def test_a_bad_form_changes_nothing(self, client_for, site_admin, make_employee, flash):
        draft(make_employee())
        response = client_for(site_admin).post(self.url, pay_data(year="2026", month="13"))
        assert response.url == reverse("payroll:list")
        assert any(m.startswith("Could not mark as paid") for m in flash(response))
        assert Payroll.objects.get().is_draft

    def test_a_future_date_is_refused(self, client_for, site_admin, make_employee, flash):
        draft(make_employee())
        response = client_for(site_admin).post(
            self.url, pay_data(year="2026", month="11", paid_on="2026-12-20")
        )
        assert any("future" in message for message in flash(response))
        assert Payroll.objects.get().is_draft


class TestDeleteView:
    def test_a_draft_is_deleted(self, client_for, hr_user, scene, flash):
        response = client_for(hr_user).post(url_for("payroll:delete", scene.my_nov))
        assert response.status_code == 302
        assert response.url == reverse("payroll:list")
        expected = f"Draft payroll for {scene.mine.full_name} (November 2026) was deleted."
        assert expected in flash(response)
        assert not Payroll.objects.filter(pk=scene.my_nov.pk).exists()

    def test_a_paid_payroll_stays(self, client_for, site_admin, scene, flash):
        response = client_for(site_admin).post(url_for("payroll:delete", scene.my_oct))
        assert response.url == scene.my_oct.get_absolute_url()
        assert any("Paid payroll cannot be deleted" in message for message in flash(response))
        assert Payroll.objects.filter(pk=scene.my_oct.pk).exists()


# ---------------------------------------------------------------------------
# Admin site
# ---------------------------------------------------------------------------
class TestAdmin:
    changelist = reverse("admin:payroll_payroll_changelist")

    def run_action(self, client, action, *payrolls):
        return client.post(
            self.changelist,
            {"action": action, "_selected_action": [p.pk for p in payrolls], "index": 0},
        )

    def test_the_pages_open(self, client_for, site_admin, scene):
        client = client_for(site_admin)
        assert client.get(self.changelist).status_code == 200
        for payroll in (scene.my_nov, scene.my_oct):
            change = reverse("admin:payroll_payroll_change", args=[payroll.pk])
            assert client.get(change).status_code == 200

    def test_payroll_cannot_be_added_by_hand(self, client_for, site_admin):
        assert client_for(site_admin).get(reverse("admin:payroll_payroll_add")).status_code == 403

    def test_only_drafts_can_be_deleted(self, client_for, site_admin, scene):
        client = client_for(site_admin)
        paid_url = reverse("admin:payroll_payroll_delete", args=[scene.my_oct.pk])
        draft_url = reverse("admin:payroll_payroll_delete", args=[scene.my_nov.pk])
        assert client.get(paid_url).status_code == 403
        assert client.get(draft_url).status_code == 200

    def test_the_bulk_delete_action_is_not_offered(self, client_for, site_admin, scene):
        response = client_for(site_admin).get(self.changelist)
        assert "delete_selected" not in response.content.decode()
        assert "mark_selected_paid" in response.content.decode()

    def test_every_figure_is_read_only_except_the_note(self, client_for, site_admin, scene):
        response = client_for(site_admin).get(
            reverse("admin:payroll_payroll_change", args=[scene.my_nov.pk])
        )
        assert response.status_code == 200
        assert list(response.context["adminform"].form.fields) == ["notes"]

    def test_mark_paid_action(self, client_for, site_admin, scene, flash):
        response = self.run_action(client_for(site_admin), "mark_selected_paid", scene.my_nov)
        assert response.status_code == 302
        assert "1 payroll(s) marked as paid, 0 skipped." in flash(response)
        payroll = Payroll.objects.get(pk=scene.my_nov.pk)
        assert payroll.is_paid
        assert payroll.paid_on == TODAY
        assert payroll.updated_by == site_admin

    def test_already_paid_payroll_is_skipped(self, client_for, site_admin, scene, flash):
        response = self.run_action(
            client_for(site_admin), "mark_selected_paid", scene.my_nov, scene.my_oct
        )
        assert "1 payroll(s) marked as paid, 1 skipped." in flash(response)

    def test_reopen_action(self, client_for, site_admin, scene, flash):
        response = self.run_action(
            client_for(site_admin), "reopen_selected", scene.my_oct, scene.my_nov
        )
        assert "1 payroll(s) reopened, 1 skipped." in flash(response)
        reopened = Payroll.objects.get(pk=scene.my_oct.pk)
        assert reopened.is_draft
        assert reopened.paid_on is None


# ---------------------------------------------------------------------------
# One month from start to finish
# ---------------------------------------------------------------------------
class TestWholeFlow:
    def test_generate_adjust_pay_and_the_employee_reads_the_payslip(
        self, client_for, site_admin, worker_user, flash
    ):
        employee = worker_user.employee
        mark(employee, MON_9)                                     # one day of loss of pay
        hr = client_for(site_admin)

        # 1. HR generates the draft for this employee
        response = hr.post(
            reverse("payroll:generate"), generate_data(employee=employee.pk), follow=True
        )
        assert response.status_code == 200
        payroll = Payroll.objects.get(employee=employee)
        assert response.redirect_chain[-1][0] == payroll.get_absolute_url()
        assert payroll.is_draft
        assert payroll.net_salary == D("64666.67")

        # 2. the employee cannot see it yet
        employee_client = client_for(worker_user)
        assert employee_client.get(payroll.get_absolute_url()).status_code == 404

        # 3. HR adds a bonus
        hr.post(url_for("payroll:adjust", payroll), adjust_data(bonus="2000"))
        payroll.refresh_from_db()
        assert payroll.gross_earnings == D("72000.00")
        assert payroll.net_salary == D("66666.67")

        # 4. HR pays the month
        hr.post(reverse("payroll:bulk_mark_paid"), pay_data(year="2026", month="11"))
        payroll.refresh_from_db()
        assert payroll.is_paid

        # 5. the employee now sees the payslip, and it can no longer be changed or deleted
        assert employee_client.get(payroll.get_absolute_url()).status_code == 200
        assert employee_client.get(url_for("payroll:payslip", payroll)).status_code == 200
        hr.post(url_for("payroll:adjust", payroll), adjust_data(bonus="9999"))
        hr.post(url_for("payroll:delete", payroll))
        payroll.refresh_from_db()
        assert payroll.bonus == D("2000.00")
        assert Payroll.objects.filter(pk=payroll.pk).exists()