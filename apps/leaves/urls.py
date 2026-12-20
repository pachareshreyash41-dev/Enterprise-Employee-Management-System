from django.urls import path

from . import views

app_name = "leaves"

urlpatterns = [
    path("", views.LeaveListView.as_view(), name="list"),
    path("apply/", views.LeaveCreateView.as_view(), name="create"),
    path("<int:pk>/", views.LeaveDetailView.as_view(), name="detail"),
    path("<int:pk>/review/", views.LeaveReviewView.as_view(), name="review"),
    path("<int:pk>/cancel/", views.LeaveCancelView.as_view(), name="cancel"),
]