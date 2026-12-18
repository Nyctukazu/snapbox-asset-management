from django.contrib.auth.views import LogoutView
from django.urls import path
from django.views.generic import TemplateView

from .admin_views import admin_user_detail, admin_users
from .views import (
    SnapBoxLoginView,
    SnapBoxRegisterView,
    accept_terms,
    admin_enter,
    admin_exit,
    admin_verify,
    profile_update,
)

app_name = "accounts"

urlpatterns = [
    path("login/", SnapBoxLoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("profile/update/", profile_update, name="profile_update"),
    path("admin/enter/", admin_enter, name="admin_enter"),
    path("admin/verify/", admin_verify, name="admin_verify"),
    path("admin/exit/", admin_exit, name="admin_exit"),
    path("admin/users/", admin_users, name="admin_users"),
    path("admin/users/<int:user_id>/", admin_user_detail, name="admin_user_detail"),
    path("register/", SnapBoxRegisterView.as_view(), name="register"),
    path("terms/", TemplateView.as_view(template_name="accounts/terms.html"), name="terms"),
    path("accept-terms/", accept_terms, name="accept_terms"),
    path("verify/", TemplateView.as_view(template_name="accounts/verify_code.html"), name="verify"),
    path("reset-password/", TemplateView.as_view(template_name="accounts/reset_password.html"), name="password_reset"),
    path("success/", TemplateView.as_view(template_name="accounts/success.html"), name="success"),
]