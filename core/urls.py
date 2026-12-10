from django.urls import path

from .views import user

app_name = "core"

urlpatterns = [
    path("", user.home, name="home"),
    path("menu/", user.menu, name="menu"),
]
