from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, FormView, ListView, UpdateView

from apps.accounts.permissions import can_manage_payroll
from apps.core.mixins import HRRequiredMixin, PageTitleMixin

from . import pdf_generator, services
from .forms import (
    BulkMarkPaidForm,
    MarkPaidForm,
    PayrollAdjustmentForm,
    PayrollFilterForm,
    PayrollGenerateForm,
)
from .models import Payroll


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _form_errors(form):
    return "; ".join(error for errors in form.errors.values() for error in errors)


def filtered_payrolls(request):
    """Used by the list page and the CSV export so both show the same rows."""
    form = PayrollFilterForm(request.GET or None)
    criteria = form.cleaned_data if form.is_valid() else {}
    queryset = services.filter_payrolls(services.payrolls_visible_to(request.user), **criteria)
    return form, queryset


class DraftOnlyMixin:
    """Sends the user back to the detail page when the payroll is no longer a draft."""

    def dispatch(self, request, *args, **kwargs):
        payroll = get_object_or_404(Payroll, pk=kwargs["pk"])
        if not payroll.is_draft:
            messages.info(request, "This payroll is already paid, so it can no longer be changed.")
            return redirect(payroll)
        return super().dispatch(request, *args, **kwargs)


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------
class PayrollListView(LoginRequiredMixin, PageTitleMixin, ListView):
    template_name = "payroll/payroll_list.html"
    context_object_name = "payrolls"
    paginate_by = 20
    page_title = "Payroll"

    def get_queryset(self):
        self.filter_form, queryset = filtered_payrolls(self.request)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        can_manage = can_manage_payroll(self.request.user)

        month = None
        if self.filter_form.is_bound and self.filter_form.is_valid():
            month = self.filter_form.cleaned_data.get("month")

        draft_count, bulk_pay_form = 0, None
        if can_manage and month:
            draft_count = self.object_list.filter(status=Payroll.Status.DRAFT).count()
            if draft_count:
                bulk_pay_form = BulkMarkPaidForm(
                    initial={"year": month.year, "month": month.month}
                )

        context.update(
            filter_form=self.filter_form,
            totals=services.summarize(self.object_list),
            can_manage=can_manage,
            filter_month=month,
            draft_count=draft_count,
            bulk_pay_form=bulk_pay_form,
        )
        return context


class PayrollDetailView(LoginRequiredMixin, PageTitleMixin, DetailView):
    template_name = "payroll/payroll_detail.html"
    context_object_name = "payroll"

    def get_queryset(self):
        # Other people's payroll, and your own drafts, give a 404
        return services.payrolls_visible_to(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        payroll = self.object
        can_manage = can_manage_payroll(self.request.user)
        editable = can_manage and payroll.is_draft
        context.update(
            page_title=f"Payroll - {payroll.employee.full_name} ({payroll.period_label})",
            can_manage=can_manage,
            can_edit=editable,
            can_mark_paid=editable,
            can_delete=editable,
            mark_paid_form=MarkPaidForm() if editable else None,
            masked_account=services.masked_bank_account(payroll.employee),
        )
        return context


class PayslipView(LoginRequiredMixin, PageTitleMixin, DetailView):
    """Printable HTML payslip."""

    template_name = "payroll/payslip.html"
    context_object_name = "payroll"

    def get_queryset(self):
        return services.payrolls_visible_to(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        payroll = self.object
        context.update(
            page_title=f"Payslip {payroll.period_label}",
            employee=payroll.employee,
            company=services.get_company_info(),
            masked_account=services.masked_bank_account(payroll.employee),
        )
        return context


class PayslipPDFView(LoginRequiredMixin, View):
    def get(self, request, pk):
        payroll = get_object_or_404(services.payrolls_visible_to(request.user), pk=pk)
        filename = f"Payslip_{payroll.employee.employee_id}_{payroll.year}-{payroll.month:02d}.pdf"
        response = HttpResponse(
            pdf_generator.build_payslip_pdf(payroll), content_type="application/pdf"
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class PayrollExportView(HRRequiredMixin, View):
    """CSV of whatever the list page is currently showing."""

    def get(self, request):
        _, queryset = filtered_payrolls(request)
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="payroll_{timezone.localdate():%Y%m%d}.csv"'
        )
        response.write("\ufeff")  # BOM so Excel opens it as UTF-8
        services.write_payroll_csv(queryset, response)
        return response


# ---------------------------------------------------------------------------
# Generate / adjust (HR and Admin)
# ---------------------------------------------------------------------------
class PayrollGenerateView(HRRequiredMixin, PageTitleMixin, FormView):
    template_name = "payroll/payroll_form.html"
    form_class = PayrollGenerateForm
    page_title = "Generate Payroll"

    def form_valid(self, form):
        data = form.cleaned_data
        month, employee = data["month"], data["employee"]
        flag, user = data["count_unmarked_as_absent"], self.request.user

        try:
            if employee:
                payroll = services.generate_payroll(
                    employee, month.year, month.month,
                    count_unmarked_as_absent=flag, performed_by=user,
                )
                messages.success(
                    self.request,
                    f"Draft payroll for {employee.full_name} ({payroll.period_label}) was generated.",
                )
                return redirect(payroll)

            result = services.generate_bulk(
                month.year, month.month,
                department=data["department"], count_unmarked_as_absent=flag, performed_by=user,
            )
        except services.PayrollError as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)

        label = f"{month:%B %Y}"
        if result["created"]:
            messages.success(
                self.request, f"{result['created']} draft payroll(s) generated for {label}."
            )
        if result["existing"]:
            messages.info(
                self.request, f"{result['existing']} employee(s) already had payroll for {label}."
            )
        if result["failed"]:
            shown = "; ".join(f"{e.full_name}: {reason}" for e, reason in result["failed"][:5])
            extra = len(result["failed"]) - 5
            messages.warning(
                self.request,
                f"{len(result['failed'])} employee(s) were skipped. {shown}"
                + (f" ... and {extra} more." if extra > 0 else ""),
            )
        if not (result["created"] or result["existing"] or result["failed"]):
            messages.info(self.request, f"There is nobody to generate payroll for in {label}.")
        return redirect(f"{reverse('payroll:list')}?month={month:%Y-%m}")


class PayrollAdjustView(HRRequiredMixin, DraftOnlyMixin, PageTitleMixin, UpdateView):
    template_name = "payroll/payroll_form.html"
    form_class = PayrollAdjustmentForm
    queryset = Payroll.objects.select_related("employee__department")
    context_object_name = "payroll"
    page_title = "Adjust Payroll"

    def form_valid(self, form):
        try:
            payroll = services.recalculate_payroll(
                self.object, performed_by=self.request.user, **form.cleaned_data
            )
        except services.PayrollError as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)
        messages.success(self.request, f"Payroll for {payroll.employee.full_name} was updated.")
        return redirect(payroll)


class PayrollRecalculateView(HRRequiredMixin, View):
    """POST only. Re-reads attendance, leave and salary with the same inputs."""

    http_method_names = ["post"]

    def post(self, request, pk):
        payroll = get_object_or_404(Payroll, pk=pk)
        try:
            services.recalculate_payroll(payroll, performed_by=request.user)
        except services.PayrollError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Payroll was recalculated from the latest attendance and salary.")
        return redirect(payroll)


# ---------------------------------------------------------------------------
# Pay / delete (POST only)
# ---------------------------------------------------------------------------
class PayrollMarkPaidView(HRRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        payroll = get_object_or_404(Payroll, pk=pk)
        form = MarkPaidForm(request.POST)
        if not form.is_valid():
            messages.error(request, f"Could not mark as paid: {_form_errors(form)}")
        else:
            try:
                services.mark_paid(
                    payroll,
                    paid_on=form.cleaned_data["paid_on"],
                    reference=form.cleaned_data["payment_reference"],
                    performed_by=request.user,
                )
            except services.PayrollError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"Payroll for {payroll.employee.full_name} was marked as paid.")
        return redirect(payroll)


class PayrollBulkMarkPaidView(HRRequiredMixin, View):
    """Marks every draft of one month as paid."""

    http_method_names = ["post"]

    def post(self, request):
        form = BulkMarkPaidForm(request.POST)
        if not form.is_valid():
            messages.error(request, f"Could not mark as paid: {_form_errors(form)}")
            return redirect("payroll:list")

        data = form.cleaned_data
        try:
            count = services.mark_month_paid(
                data["year"], data["month"],
                paid_on=data["paid_on"],
                reference=data["payment_reference"],
                performed_by=request.user,
            )
        except services.PayrollError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"{count} payroll(s) were marked as paid.")
        return redirect(f"{reverse('payroll:list')}?month={data['year']}-{data['month']:02d}")


class PayrollDeleteView(HRRequiredMixin, View):
    """Drafts only. Paid payroll can never be deleted."""

    http_method_names = ["post"]

    def post(self, request, pk):
        payroll = get_object_or_404(Payroll.objects.select_related("employee"), pk=pk)
        try:
            services.delete_draft(payroll)
        except services.PayrollError as exc:
            messages.error(request, str(exc))
            return redirect(payroll)
        messages.success(
            request,
            f"Draft payroll for {payroll.employee.full_name} ({payroll.period_label}) was deleted.",
        )
        return redirect("payroll:list")