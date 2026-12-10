from django.urls import path

from .views import user

app_name = "integrity"

urlpatterns = [
    path("activity/", user.activity, name="activity"),
    path("activity/review/<str:event_id>/", user.activity_review, name="activity_review"),
]
