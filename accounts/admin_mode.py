from datetime import datetime, timedelta, timezone as dt_timezone

from django.utils import timezone

ADMIN_CODE_HASH = "admin_mode_code_hash"
ADMIN_CODE_EXPIRES = "admin_mode_code_expires"
ADMIN_CODE_ATTEMPTS = "admin_mode_code_attempts"
ADMIN_CODE_LAST_SENT = "admin_mode_code_last_sent"
ADMIN_PASSWORD_VERIFIED_EXPIRES = "admin_mode_password_verified_expires"
ADMIN_PASSWORD_ATTEMPTS = "admin_mode_password_attempts"
ADMIN_MODE_EXPIRES = "admin_mode_expires_at"
ADMIN_LAST_ACTIVITY = "admin_last_activity"
ADMIN_TRUSTED_BROWSER_COOKIE = "admin_mode_trusted_browser"
ADMIN_TRUSTED_BROWSER_SALT = "accounts.admin-mode.trusted-browser"

ADMIN_CODE_TTL = timedelta(minutes=10)
ADMIN_CODE_RESEND_DELAY = timedelta(seconds=60)
ADMIN_PASSWORD_VERIFICATION_TTL = timedelta(minutes=10)
ADMIN_MODE_TTL = timedelta(minutes=15)
ADMIN_TRUSTED_BROWSER_TTL = timedelta(days=7)
ADMIN_CODE_MAX_ATTEMPTS = 5
ADMIN_PASSWORD_MAX_ATTEMPTS = 5
ADMIN_PASSWORD_LOCKOUT_TTL = timedelta(minutes=15)
ADMIN_PASSWORD_IP_MAX_ATTEMPTS = 15


def _ensure_session_key(request):
    if not request.session.session_key:
        request.session.save()
    return request.session.session_key


def start_admin_session(request, user):
    """Create or reset a fixed 15-minute backend AdminSession record."""
    from .models import AdminSession
    from .signals import track_user_session

    now_dt = timezone.now()
    expires_dt = now_dt + ADMIN_MODE_TTL
    now_ts = now_dt.timestamp()
    expires_ts = expires_dt.timestamp()

    request.session[ADMIN_LAST_ACTIVITY] = now_ts
    request.session[ADMIN_MODE_EXPIRES] = expires_ts
    session_key = _ensure_session_key(request)

    track_user_session(request, user, admin_mode_expires_at=expires_dt)

    if session_key:
        admin_session, _ = AdminSession.objects.update_or_create(
            session_key=session_key,
            defaults={
                "user": user,
                "session_version": user.session_version,
                "started_at": now_dt,
                "expires_at": expires_dt,
                "last_activity_at": now_dt,
                "ended_at": None,
                "is_active": True,
            },
        )
        return admin_session
    return None


def end_admin_session(request=None, *, user=None):
    """Deactivate the backend AdminSession and clear session/cookie timer metadata."""
    from .models import AdminSession, UserSession

    now_dt = timezone.now()
    if request is not None:
        request.session.pop(ADMIN_MODE_EXPIRES, None)
        request.session.pop(ADMIN_LAST_ACTIVITY, None)
        session_key = getattr(request.session, "session_key", None)
        if session_key:
            AdminSession.objects.filter(session_key=session_key, is_active=True).update(
                is_active=False,
                ended_at=now_dt,
            )
            UserSession.objects.filter(session_key=session_key).update(
                admin_mode_expires_at=None
            )
    if user is not None:
        AdminSession.objects.filter(user=user, is_active=True).update(
            is_active=False,
            ended_at=now_dt,
        )
        UserSession.objects.filter(user=user).update(admin_mode_expires_at=None)


def get_active_admin_session(request, *, hydrate_from_session=True):
    """Return the active, unexpired backend AdminSession without extending expires_at."""
    from .models import AdminSession, UserSession

    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False) or not user.can_enter_admin_mode:
        return None

    now_dt = timezone.now()
    now_ts = now_dt.timestamp()
    session_key = getattr(request.session, "session_key", None)

    if session_key:
        admin_session = AdminSession.objects.filter(
            session_key=session_key,
            user=user,
        ).first()
        if admin_session is not None:
            if (
                not admin_session.is_active
                or admin_session.ended_at is not None
                or admin_session.session_version != user.session_version
                or admin_session.is_expired(now_dt)
            ):
                end_admin_session(request)
                return None
            return admin_session

    if not hydrate_from_session:
        return None

    expires_ts = request.session.get(ADMIN_MODE_EXPIRES)
    if not expires_ts:
        return None

    last_activity = request.session.get(ADMIN_LAST_ACTIVITY)
    is_expired = now_ts >= float(expires_ts)
    if not is_expired and last_activity is not None:
        is_expired = (now_ts - float(last_activity)) >= ADMIN_MODE_TTL.total_seconds()

    if is_expired:
        end_admin_session(request)
        return None

    session_key = _ensure_session_key(request)
    if not session_key or user.session_version is None:
        return None

    expires_dt = datetime.fromtimestamp(float(expires_ts), tz=dt_timezone.utc)
    last_dt = (
        datetime.fromtimestamp(float(last_activity), tz=dt_timezone.utc)
        if last_activity is not None
        else now_dt
    )
    UserSession.objects.update_or_create(
        session_key=session_key,
        defaults={
            "user": user,
            "session_version": user.session_version,
            "expires_at": request.session.get_expiry_date(),
            "admin_mode_expires_at": expires_dt,
        },
    )
    admin_session, _ = AdminSession.objects.update_or_create(
        session_key=session_key,
        defaults={
            "user": user,
            "session_version": user.session_version,
            "started_at": last_dt,
            "expires_at": expires_dt,
            "last_activity_at": last_dt,
            "ended_at": None,
            "is_active": True,
        },
    )
    return admin_session
