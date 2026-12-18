from django.conf import settings
from django.contrib.auth.middleware import LoginRequiredMiddleware


class SnapBoxLoginRequiredMiddleware(LoginRequiredMiddleware):
    """Require authentication by default while honoring @login_not_required and EXEMPT_URLS."""

    def get_login_url(self, view_func):
        if getattr(view_func, "admin_site", None) is not None:
            return str(settings.LOGIN_URL)
        return super().get_login_url(view_func)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.path in getattr(settings, "EXEMPT_URLS", ()):
            return None
        return super().process_view(request, view_func, view_args, view_kwargs)
