from django.contrib.auth.backends import ModelBackend

from .models import User


class SnapBoxAuthBackend(ModelBackend):
    """Authenticate by normalized email hash check without rejecting legacy passwords."""

    def user_can_authenticate(self, user):
        status = getattr(user, "account_status", None)
        if status == User.STATUS_PENDING:
            return True
        return bool(
            getattr(user, "is_active", False)
            and status == User.STATUS_ACTIVE
        )

    def authenticate(self, request, username=None, password=None, **kwargs):
        email = (username or kwargs.get(User.USERNAME_FIELD) or "").strip().lower()
        if not email or password is None:
            return None
        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            # Run default password hasher once to reduce timing differences.
            User().set_password(password)
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
