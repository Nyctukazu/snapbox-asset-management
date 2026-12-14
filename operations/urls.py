from django.urls import path
from . import views

app_name = "operations"

urlpatterns = [
    path("asset/<str:code>/checkout/", views.asset_checkout, name="asset_checkout"),
    path("asset/<str:code>/checkin/", views.asset_checkin, name="asset_checkin"),
    path("asset/<str:code>/verify/", views.asset_verify, name="asset_verify"),
    path("asset/<str:code>/report-problem/", views.asset_report_problem, name="asset_report_problem"),
]
