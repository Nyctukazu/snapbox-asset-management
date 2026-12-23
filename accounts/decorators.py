from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from .admin_mode import ADMIN_LAST_ACTIVITY, get_active_admin_session


def _ensure_no_store(response):
    if "no-store" not in (response.get("Cache-Control") or "").lower():
        add_never_cache_headers(response)
    return response


def _redirect_or_hx(request, url_name: str):
    target_url = reverse(url_name)
    if request.headers.get("HX-Request") == "true":
        resp = HttpResponse(status=204)
        resp["HX-Redirect"] = target_url
        resp["Location"] = target_url
        return _ensure_no_store(resp)
    return _ensure_no_store(redirect(target_url))


def admin_mode_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not request.user.can_enter_admin_mode:
            return _redirect_or_hx(request, "core:home")

        admin_session = get_active_admin_session(request)
        if admin_session is None:
            return _redirect_or_hx(request, "accounts:admin_enter")

        now_dt = timezone.now()
        request.session[ADMIN_LAST_ACTIVITY] = now_dt.timestamp()
        admin_session.last_activity_at = now_dt
        admin_session.save(update_fields=["last_activity_at"])
        request.admin_session = admin_session
        return _ensure_no_store(view(request, *args, **kwargs))

    return wrapped
