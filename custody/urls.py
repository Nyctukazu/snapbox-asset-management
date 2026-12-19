
from django.urls import path

from . import views


app_name = "custody"


urlpatterns = [

    path(
        "custodian/add/",
        views.custodian_add,
        name="custodian_add",
    ),

    path(
        "custodian/",
        views.custodian,
        name="custodian",
    ),

    path(
        "custodian/<int:pk>/",
        views.custodian_detail,
        name="custodian_detail",
    ),

    path("custodian/<int:pk>/photo/", views.custodian_photo, name="custodian_photo"),
    path("custodian/<int:pk>/edit/", views.custodian_edit, name="custodian_edit"),
]
