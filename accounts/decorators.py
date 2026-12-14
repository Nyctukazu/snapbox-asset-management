from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.utils import timezone

from .admin_mode import ADMIN_LAST_ACTIVITY, ADMIN_MODE_EXPIRES, ADMIN_MODE_TTL


def admin_mode_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not request.user.can_enter_admin_mode:
            return redirect("core:home")

        now = timezone.now().timestamp()
        last_activity = request.session.get(ADMIN_LAST_ACTIVITY)
        expires_at = request.session.get(ADMIN_MODE_EXPIRES, 0)
        if last_activity is None:
            is_expired = now >= expires_at
        else:
            is_expired = now - last_activity >= ADMIN_MODE_TTL.total_seconds()

        if is_expired:
            request.session.pop(ADMIN_MODE_EXPIRES, None)
            request.session.pop(ADMIN_LAST_ACTIVITY, None)
            return redirect("accounts:admin_enter")

        request.session[ADMIN_LAST_ACTIVITY] = now
        request.session[ADMIN_MODE_EXPIRES] = now + ADMIN_MODE_TTL.total_seconds()
        return view(request, *args, **kwargs)

    return wrapped
