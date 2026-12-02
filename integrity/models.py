from django.conf import settings
from django.db import models


class IdempotencyKey(models.Model):
    """Client-supplied key; a repeated key means a duplicate request."""
    uuid = models.UUIDField(primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='idempotency_keys'
    )
    action = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'idempotency_keys'

    def __str__(self):
        return f'{self.uuid} ({self.action})'
