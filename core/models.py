from django.conf import settings
from django.db import models
from django.utils import timezone


class NavSeenCursor(models.Model):
    """Per-user timestamp tracking when a user last opened a seen-dismissible nav page."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="nav_seen_cursors",
    )
    nav_key = models.CharField(max_length=32)
    seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "nav_seen_cursors"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "nav_key"],
                name="uniq_nav_seen_user_key",
            ),
        ]

    def __str__(self):
        return f"{self.user_id}:{self.nav_key} @ {self.seen_at.isoformat()}"
