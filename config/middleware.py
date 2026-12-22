from django.conf import settings
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.http import HttpResponse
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


def _htmx_redirect_if_needed(request, response):
    """For HTMX requests, convert auth/pending 302s into 204 + HX-Redirect so
    HTMX performs a full browser redirect instead of swapping login HTML into a slot."""
    if response is None:
        return None
    if request.headers.get("HX-Request") == "true" and response.status_code in (301, 302, 303, 307, 308):
        location = response.get("Location")
        if location:
            htmx_resp = HttpResponse(status=204)
            htmx_resp["HX-Redirect"] = location
            htmx_resp["Location"] = location
            return htmx_resp
    return response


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
            return _htmx_redirect_if_needed(request, response)

        user = getattr(request, "user", None)
        if (
            user is not None
            and getattr(user, "is_authenticated", False)
            and getattr(user, "account_status", None) == User.STATUS_PENDING
        ):
            resolver_match = getattr(request, "resolver_match", None)
            view_name = getattr(resolver_match, "view_name", None)
            if view_name not in PENDING_ALLOWED_VIEW_NAMES:
                return _htmx_redirect_if_needed(
                    request, redirect(reverse("accounts:pending_approval"))
                )
        return None
