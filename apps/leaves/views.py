from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import CreateView, DetailView, ListView
from django.views.generic.edit import FormMixin

from apps.core.mixins import PageTitleMixin
from apps.employees import services as employee_services

from . import services
from .forms import LeaveFilterForm, LeaveRequestForm, LeaveReviewForm
from .models import LeaveRequest

Status = LeaveRequest.Status


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------
class LeaveListView(LoginRequiredMixin, PageTitleMixin, ListView):
    template_name = "leaves/leave_list.html"
    context_object_name = "leave_requests"
    paginate_by = 15
    page_title = "Leave Requests"

    def get_queryset(self):
        # Unbound form (no query string) means no filters
        self.filter_form = LeaveFilterForm(self.request.GET or None)
        criteria = self.filter_form.cleaned_data if self.filter_form.is_valid() else {}
        return services.filter_requests(
            services.leaves_visible_to(self.request.user), self.request.user, **criteria
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        employee = employee_services.get_employee_for_user(user)

        # Flags the template can use per row, e.g. {% if leave.can_review %}
        rows = list(context["leave_requests"])
        for row in rows:
            row.can_review = services.can_review(user, row)
            row.can_cancel = services.can_cancel(user, row)
        context["leave_requests"] = rows

        context.update(
            filter_form=self.filter_form,
            my_employee=employee,
            balances=services.get_balances(employee) if employee else [],
            pending_review_count=services.reviewable_by(user).count(),
            status_counts=self.object_list.aggregate(
                pending=Count("pk", filter=Q(status=Status.PENDING)),
                approved=Count("pk", filter=Q(status=Status.APPROVED)),
                rejected=Count("pk", filter=Q(status=Status.REJECTED)),
                cancelled=Count("pk", filter=Q(status=Status.CANCELLED)),
            ),
        )
        return context


class LeaveDetailView(LoginRequiredMixin, PageTitleMixin, DetailView):
    template_name = "leaves/leave_detail.html"
    context_object_name = "leave_request"

    def get_queryset(self):
        # Requests outside the user's scope give a 404, so existence is not leaked
        return services.leaves_visible_to(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        leave_request, user = self.object, self.request.user
        me = employee_services.get_employee_for_user(user)
        context.update(
            page_title="Leave Request",
            is_own_request=me is not None and leave_request.employee_id == me.pk,
            can_review=services.can_review(user, leave_request),
            can_cancel=services.can_cancel(user, leave_request),
            balances=services.get_balances(leave_request.employee, leave_request.start_date.year),
        )
        return context


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------
class LeaveCreateView(LoginRequiredMixin, PageTitleMixin, CreateView):
    model = LeaveRequest
    form_class = LeaveRequestForm
    template_name = "leaves/leave_form.html"
    page_title = "Apply for Leave"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.employee = employee_services.get_employee_for_user(request.user)
            if self.employee is None:
                messages.error(
                    request,
                    "No employee record is linked to your account yet. Please contact HR.",
                )
                return redirect("leaves:list")
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["employee"] = self.employee
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["balances"] = services.get_balances(self.employee)
        return context

    def form_valid(self, form):
        try:
            self.object = services.submit_request(form.instance, performed_by=self.request.user)
        except services.LeaveError as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Your {self.object.leave_type.name} request for {self.object.days_label} "
            "was submitted for approval.",
        )
        return redirect(self.object)


# ---------------------------------------------------------------------------
# Approve / reject
# ---------------------------------------------------------------------------
class LeaveReviewView(LoginRequiredMixin, PageTitleMixin, FormMixin, DetailView):
    """Managers, HR and Admin. The two buttons send action=approve / action=reject."""

    template_name = "leaves/leave_approval.html"
    context_object_name = "leave_request"
    form_class = LeaveReviewForm
    page_title = "Review Leave Request"

    def get_queryset(self):
        return services.leaves_visible_to(self.request.user)

    def _blocked(self):
        """A redirect when this user cannot review this request right now, else None."""
        leave_request, user = self.object, self.request.user
        if leave_request.status != Status.PENDING:
            messages.info(
                self.request,
                f"This request was already {leave_request.get_status_display().lower()}.",
            )
            return redirect(leave_request)
        if not services.can_review(user, leave_request):
            me = employee_services.get_employee_for_user(user)
            own = me is not None and leave_request.employee_id == me.pk
            messages.error(
                self.request,
                "You cannot approve or reject your own leave request."
                if own
                else "You are not allowed to review this request.",
            )
            return redirect(leave_request)
        return None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        leave_request = self.object
        context["balances"] = services.get_balances(
            leave_request.employee, leave_request.start_date.year
        )
        return context

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return self._blocked() or self.render_to_response(self.get_context_data())

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        blocked = self._blocked()
        if blocked:
            return blocked
        form = self.get_form()
        return self.form_valid(form) if form.is_valid() else self.form_invalid(form)

    def form_valid(self, form):
        action, note = form.cleaned_data["action"], form.cleaned_data["review_note"]
        name = self.object.employee.full_name
        try:
            if action == "approve":
                services.approve_request(self.object, self.request.user, note)
                messages.success(self.request, f"Leave for {name} was approved.")
            else:
                services.reject_request(self.object, self.request.user, note)
                messages.success(self.request, f"Leave for {name} was rejected.")
        except services.LeaveError as exc:
            messages.error(self.request, str(exc))
            return redirect(self.object)
        return redirect(f"{reverse('leaves:list')}?scope=review")


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------
class LeaveCancelView(LoginRequiredMixin, View):
    """POST only."""

    http_method_names = ["post"]

    def post(self, request, pk):
        leave_request = get_object_or_404(services.leaves_visible_to(request.user), pk=pk)
        try:
            services.cancel_request(leave_request, request.user)
        except services.LeaveError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "The leave request was cancelled.")
        return redirect(leave_request)