from django.urls import path

from .views import user

app_name = "integrity"

urlpatterns = [
    path("activity/", user.activity, name="activity"),
]
