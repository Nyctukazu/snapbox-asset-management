from django.urls import path

from . import label_views, views

app_name = "assets"

urlpatterns = [
    path("labels/data/", label_views.labels_data, name="labels_data"),
    path("labels/pdf/", label_views.labels_pdf, name="labels_pdf"),
    path("labels/", label_views.labels_page, name="labels"),
    path("reports/export/", views.export_report, name="export_report"),
    path("categories/", views.categories_api, name="categories_api"),
    path("categories/<int:category_id>/", views.category_detail_api, name="category_detail_api"),
    path("locations/", views.locations_api, name="locations_api"),
    path("locations/<int:location_id>/", views.location_detail_api, name="location_detail_api"),
    path("asset/add/", views.asset_create, name="asset_create"),
    path("asset/<str:code>/photo/", views.asset_photo, name="asset_photo"),
    path("asset/<str:code>/edit/", views.asset_edit, name="asset_edit"),
    path("asset/<str:code>/archive/", views.asset_archive, name="asset_archive"),
    path("asset/<str:code>/restore/", views.asset_restore, name="asset_restore"),
    path("asset/<str:code>/delete/", views.asset_delete, name="asset_delete"),
    path("inventory/", views.inventory, name="inventory"),
    path("asset/<str:code>/", views.asset_detail, name="asset_detail"),
]
