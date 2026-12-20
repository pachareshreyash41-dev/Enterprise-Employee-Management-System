from django.urls import path

from . import views

app_name = "employees"

urlpatterns = [
    path("", views.EmployeeListView.as_view(), name="list"),
    path("add/", views.EmployeeCreateView.as_view(), name="create"),
    path("export/", views.EmployeeExportView.as_view(), name="export"),
    path("me/", views.MyProfileView.as_view(), name="me"),
    path("<int:pk>/", views.EmployeeDetailView.as_view(), name="detail"),
    path("<int:pk>/edit/", views.EmployeeUpdateView.as_view(), name="update"),
    path("<int:pk>/deactivate/", views.EmployeeDeactivateView.as_view(), name="deactivate"),
    path("<int:pk>/delete/", views.EmployeeDeleteView.as_view(), name="delete"),
]