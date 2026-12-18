from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.utils import timezone

from .admin_mode import ADMIN_LAST_ACTIVITY, get_active_admin_session


def admin_mode_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not request.user.can_enter_admin_mode:
            return redirect("core:home")

        admin_session = get_active_admin_session(request)
        if admin_session is None:
            return redirect("accounts:admin_enter")

        now_dt = timezone.now()
        request.session[ADMIN_LAST_ACTIVITY] = now_dt.timestamp()
        admin_session.last_activity_at = now_dt
        admin_session.save(update_fields=["last_activity_at"])
        request.admin_session = admin_session
        return view(request, *args, **kwargs)

    return wrapped
