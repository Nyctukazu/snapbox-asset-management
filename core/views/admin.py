from datetime import datetime
from functools import wraps
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone

from accounts.admin_mode import ADMIN_MODE_EXPIRES


def admin_mode_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not request.user.can_enter_admin_mode:
            return redirect("core:home")
        expires_at = request.session.get(ADMIN_MODE_EXPIRES, 0)
        if timezone.now().timestamp() >= expires_at:
            request.session.pop(ADMIN_MODE_EXPIRES, None)
            return redirect("accounts:admin_enter")
        return view(request, *args, **kwargs)

    return wrapped


@admin_mode_required
def dashboard(request):
    return render(
        request,
        "core/admin/dashboard.html",
        {
            "active_nav": "admin_dashboard",
            "admin_expires_at": datetime.fromtimestamp(
                request.session[ADMIN_MODE_EXPIRES],
                tz=timezone.get_current_timezone(),
            ).isoformat(),
        },
    )