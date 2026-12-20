from django.urls import path

from . import views

app_name = "payroll"

urlpatterns = [
    path("", views.PayrollListView.as_view(), name="list"),
    path("generate/", views.PayrollGenerateView.as_view(), name="generate"),
    path("export/", views.PayrollExportView.as_view(), name="export"),
    path("mark-paid/", views.PayrollBulkMarkPaidView.as_view(), name="bulk_mark_paid"),
    path("<int:pk>/", views.PayrollDetailView.as_view(), name="detail"),
    path("<int:pk>/adjust/", views.PayrollAdjustView.as_view(), name="adjust"),
    path("<int:pk>/recalculate/", views.PayrollRecalculateView.as_view(), name="recalculate"),
    path("<int:pk>/mark-paid/", views.PayrollMarkPaidView.as_view(), name="mark_paid"),
    path("<int:pk>/delete/", views.PayrollDeleteView.as_view(), name="delete"),
    path("<int:pk>/payslip/", views.PayslipView.as_view(), name="payslip"),
    path("<int:pk>/payslip/pdf/", views.PayslipPDFView.as_view(), name="payslip_pdf"),
]