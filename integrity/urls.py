from django.urls import path

from .views import admin, user

app_name = "integrity"

urlpatterns = [
    path("activity/", user.activity, name="activity"),
    path("activity/review/<str:event_id>/", user.activity_review, name="activity_review"),
    path("admin/system-activity/", admin.system_activity, name="admin_system_activity"),
    path(
        "admin/system-activity/anomaly/<int:log_id>/",
        admin.anomaly_detail,
        name="admin_anomaly_detail",
    ),
]
