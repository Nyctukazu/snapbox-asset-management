from django.urls import path

from . import views

app_name = "custody"

urlpatterns = [
    path("custodian/", views.custodian, name="custodian"),
]
