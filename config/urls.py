"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from . import views
from .admin import protect_admin_site

urlpatterns = [
    path("manifest.json", views.manifest_json, name="manifest"),
    path("serviceworker.js", views.service_worker_js, name="serviceworker"),
    path("", include("core.urls")),
    path("", include("pwa.urls")),
    path("assets/", include("assets.urls")),
    path("custody/", include("custody.urls")),
    path("integrity/", include("integrity.urls")),
    path("operations/", include("operations.urls")),
    path("accounts/", include("accounts.urls")),
    path("offline/", views.offline, name="offline"),
]

if settings.DJANGO_ADMIN_URL:
    protect_admin_site(admin.site)
    urlpatterns.insert(0, path(settings.DJANGO_ADMIN_URL, admin.site.urls))
