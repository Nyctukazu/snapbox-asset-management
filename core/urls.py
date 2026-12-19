from django.urls import path

from .views import admin, user

app_name = "core"

urlpatterns = [
    path("", user.home, name="home"),
    path("menu/", user.menu, name="menu"),
    path("notifications/seen/", user.mark_notifications_seen, name="notifications_seen"),
    path("notifications/clear/", user.clear_notifications, name="notifications_clear"),
    path("admin-mode/", admin.dashboard, name="admin_dashboard"),
]
