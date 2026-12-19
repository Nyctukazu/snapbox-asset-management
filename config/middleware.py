from django.conf import settings
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.shortcuts import redirect
from django.urls import reverse

from accounts.models import User

PENDING_ALLOWED_VIEW_NAMES = frozenset(
    {
        "accounts:pending_approval",
        "accounts:logout",
        "accounts:signup_verify",
        "accounts:signup_verify_resend",
        "accounts:terms",
        "offline",
    }
)


class SnapBoxLoginRequiredMiddleware(LoginRequiredMiddleware):
    """Require authentication by default while honoring @login_not_required and EXEMPT_URLS."""

    def get_login_url(self, view_func):
        if getattr(view_func, "admin_site", None) is not None:
            return str(settings.LOGIN_URL)
        return super().get_login_url(view_func)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.path in getattr(settings, "EXEMPT_URLS", ()):
            return None
        response = super().process_view(request, view_func, view_args, view_kwargs)
        if response is not None:
            return response

        user = getattr(request, "user", None)
        if (
            user is not None
            and getattr(user, "is_authenticated", False)
            and getattr(user, "account_status", None) == User.STATUS_PENDING
        ):
            resolver_match = getattr(request, "resolver_match", None)
            view_name = getattr(resolver_match, "view_name", None)
            if view_name not in PENDING_ALLOWED_VIEW_NAMES:
                return redirect(reverse("accounts:pending_approval"))
        return None
