from django.utils import timezone

from .models import UserSession
from .signals import track_user_session

PRESENCE_TOUCH_INTERVAL_SECONDS = 60
_PRESENCE_TOUCH_KEY = "_user_presence_seen_at"


class TrackUserPresenceMiddleware:
    """Record live session activity on UserSession without excessive DB writes."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user is not None
            and getattr(user, "is_authenticated", False)
            and getattr(user, "is_active", False)
            and hasattr(request, "session")
        ):
            self._touch_presence(request, user)
        return self.get_response(request)

    def _touch_presence(self, request, user):
        now_dt = timezone.now()
        now_ts = now_dt.timestamp()
        last_touch = request.session.get(_PRESENCE_TOUCH_KEY)
        if last_touch is not None:
            try:
                if (now_ts - float(last_touch)) < PRESENCE_TOUCH_INTERVAL_SECONDS:
                    return
            except (TypeError, ValueError):
                pass

        if not request.session.session_key:
            request.session.save()
        session_key = request.session.session_key
        if not session_key:
            return

        updated = UserSession.objects.filter(
            session_key=session_key,
            user=user,
            session_version=user.session_version,
        ).update(
            last_seen_at=now_dt,
            expires_at=request.session.get_expiry_date(),
        )
        if updated == 0:
            track_user_session(request, user)

        request.session[_PRESENCE_TOUCH_KEY] = now_ts
