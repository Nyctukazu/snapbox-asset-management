from django.contrib.auth.decorators import login_not_required
from django.urls import path
from django.views.generic import TemplateView

from .admin_views import admin_user_detail, admin_users
from .views import (
    SnapBoxLoginView,
    SnapBoxLogoutView,
    SnapBoxRegisterView,
    accept_terms,
    admin_enter,
    admin_exit,
    admin_session_status,
    admin_verify,
    password_reset_confirm,
    password_reset_request,
    password_reset_success,
    password_reset_verify,
    pending_approval_view,
    profile_update,
    profile_view,
    security_view,
    signup_verify,
    signup_verify_resend,
    user_avatar,
)

app_name = "accounts"

urlpatterns = [
    path("login/", SnapBoxLoginView.as_view(), name="login"),
    path("logout/", SnapBoxLogoutView.as_view(), name="logout"),
    path("profile/update/", profile_update, name="profile_update"),
    path("avatar/<int:user_id>/", user_avatar, name="user_avatar"),
    path("admin/enter/", admin_enter, name="admin_enter"),
    path("admin/verify/", admin_verify, name="admin_verify"),
    path("admin/exit/", admin_exit, name="admin_exit"),
    path("admin/session-status/", admin_session_status, name="admin_session_status"),
    path("admin/users/", admin_users, name="admin_users"),
    path("admin/users/<int:user_id>/", admin_user_detail, name="admin_user_detail"),
    path("register/", SnapBoxRegisterView.as_view(), name="register"),
    path("register/verify/", signup_verify, name="signup_verify"),
    path("register/verify/resend/", signup_verify_resend, name="signup_verify_resend"),
    path("pending/", pending_approval_view, name="pending_approval"),
    path(
        "terms/",
        login_not_required(TemplateView.as_view(template_name="accounts/terms.html")),
        name="terms",
    ),
    path("accept-terms/", accept_terms, name="accept_terms"),
    path("verify/", password_reset_verify, name="verify"),
    path("reset-password/", password_reset_request, name="password_reset"),
    path("reset-password/confirm/", password_reset_confirm, name="password_reset_confirm"),
    path("success/", password_reset_success, name="success"),
    path("profile/", profile_view, name="profile"),
    path("security/", security_view, name="security"),
]