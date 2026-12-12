from django.urls import path

from . import views

app_name = "assets"

urlpatterns = [
    path("asset/add/", views.asset_create, name="asset_create"),
    path("asset/<str:code>/edit/", views.asset_edit, name="asset_edit"),
    path("inventory/", views.inventory, name="inventory"),
    path("asset/<str:code>/", views.asset_detail, name="asset_detail"),
]
