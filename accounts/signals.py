import uuid

from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.dispatch import receiver
from django.utils import timezone

from .models import AdminSession, UserSession


def track_user_session(request, user, *, admin_mode_expires_at=None, clear_admin_mode=False):
    """Upsert indexed session metadata for the current authenticated session."""
    if request is None or user is None or not getattr(user, "is_authenticated", False):
        return None
    if user.session_version is None:
        user.session_version = uuid.uuid4()
        user.save(update_fields=["session_version"])
        update_session_auth_hash(request, user)
    if not request.session.session_key:
        request.session.save()
    session_key = request.session.session_key
    if not session_key:
        return None

    defaults = {
        "user": user,
        "session_version": user.session_version,
        "expires_at": request.session.get_expiry_date(),
    }
    if clear_admin_mode:
        defaults["admin_mode_expires_at"] = None
    elif admin_mode_expires_at is not None:
        defaults["admin_mode_expires_at"] = admin_mode_expires_at

    record, _ = UserSession.objects.update_or_create(
        session_key=session_key,
        defaults=defaults,
    )
    request.session["_user_presence_seen_at"] = timezone.now().timestamp()
    return record


@receiver(user_logged_in)
def _on_user_logged_in(sender, request, user, **kwargs):
    track_user_session(request, user)
    UserSession.objects.filter(user=user, expires_at__lte=timezone.now()).delete()


@receiver(user_logged_out)
def _on_user_logged_out(sender, request, user, **kwargs):
    if request is not None and getattr(request, "session", None) and request.session.session_key:
        session_key = request.session.session_key
        AdminSession.objects.filter(session_key=session_key, is_active=True).update(
            is_active=False,
            ended_at=timezone.now(),
        )
        UserSession.objects.filter(session_key=session_key).delete()
