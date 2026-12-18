from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.utils import timezone

from .admin_mode import ADMIN_LAST_ACTIVITY, ADMIN_MODE_EXPIRES, ADMIN_MODE_TTL
from .models import UserSession
from .signals import track_user_session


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
            if request.session.session_key:
                UserSession.objects.filter(session_key=request.session.session_key).update(
                    admin_mode_expires_at=None
                )
            return redirect("accounts:admin_enter")

        now_dt = timezone.now()
        request.session[ADMIN_LAST_ACTIVITY] = now
        request.session[ADMIN_MODE_EXPIRES] = now + ADMIN_MODE_TTL.total_seconds()
        track_user_session(
            request,
            request.user,
            admin_mode_expires_at=now_dt + ADMIN_MODE_TTL,
        )
        return view(request, *args, **kwargs)

    return wrapped
