from django.urls import path

from .views import admin, user

app_name = "core"

urlpatterns = [
    path("", user.home, name="home"),
    path("menu/", user.menu, name="menu"),
    path("admin-mode/", admin.dashboard, name="admin_dashboard"),
]
