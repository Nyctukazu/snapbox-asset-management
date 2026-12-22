from django.urls import path
from . import views

app_name = "operations"

urlpatterns = [
    path("field/lookup/", views.field_lookup, name="field_lookup"),
    path("field/custody/", views.field_custody, name="field_custody"),
    path("scanner/resolve/", views.scanner_resolve, name="scanner_resolve"),
    path("scanner/action/", views.scanner_action, name="scanner_action"),
    path("scanner/batch/", views.scanner_batch, name="scanner_batch"),
    path("scanner/holders/", views.scanner_holders, name="scanner_holders"),
    path("scanner/encode-options/", views.scanner_encode_options, name="scanner_encode_options"),
    path("asset/<str:code>/checkout/", views.asset_checkout, name="asset_checkout"),
    path("asset/<str:code>/checkin/", views.asset_checkin, name="asset_checkin"),
    path("asset/<str:code>/verify/", views.asset_verify, name="asset_verify"),
    path("asset/<str:code>/label/remove/", views.asset_label_remove, name="asset_label_remove"),
    path("asset/<str:code>/label/replace/", views.asset_label_replace, name="asset_label_replace"),
    path("asset/<str:code>/report-problem/", views.asset_report_problem, name="asset_report_problem"),
]
