from django.utils import timezone

from .admin_mode import get_active_admin_session


def admin_session_context(request):
    """Expose authoritative backend AdminSession countdown to every admin template."""
    admin_session = getattr(request, "admin_session", None)
    if admin_session is None:
        user = getattr(request, "user", None)
        session = getattr(request, "session", None)
        if (
            user is not None
            and getattr(user, "is_authenticated", False)
            and user.can_enter_admin_mode
            and session is not None
            and getattr(session, "session_key", None)
        ):
            admin_session = get_active_admin_session(request, hydrate_from_session=False)

    if admin_session is None:
        return {
            "admin_session": None,
            "admin_expires_at": "",
            "admin_server_now": "",
            "admin_remaining_seconds": 0,
            "admin_remaining_formatted": "",
        }

    now_dt = timezone.now()
    if admin_session.is_expired(now_dt):
        return {
            "admin_session": None,
            "admin_expires_at": "",
            "admin_server_now": "",
            "admin_remaining_seconds": 0,
            "admin_remaining_formatted": "",
        }

    return {
        "admin_session": admin_session,
        "admin_expires_at": timezone.localtime(admin_session.expires_at).isoformat(),
        "admin_server_now": timezone.localtime(now_dt).isoformat(),
        "admin_remaining_seconds": admin_session.remaining_seconds(now_dt),
        "admin_remaining_formatted": admin_session.format_remaining(now_dt),
    }
