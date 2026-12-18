import json
from datetime import timezone as dt_timezone

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, models, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

GENESIS_HASH = "0" * 64
_CHAIN_LOCK_KEY = 874201  # any fixed integer, used only for this table's lock
AUDIT_LOG_HMAC_SALT = "snapbox.integrity.activity_log.v1"


def _audit_hmac_secret():
    secret = getattr(settings, "AUDIT_LOG_HMAC_SECRET", "") or ""
    if secret:
        return secret
    if settings.DEBUG or getattr(settings, "RUNNING_TESTS", False):
        return settings.SECRET_KEY
    raise ImproperlyConfigured(
        "AUDIT_LOG_HMAC_SECRET must be set when DEBUG is False."
    )


class IdempotencyKey(models.Model):
    """Client-supplied key; a repeated key from the same actor means a duplicate request.

    The actor is either a registered user or a holder (no account), never both.
    Store the response after the action succeeds so a retry can replay it.
    """

    key = models.UUIDField()
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.CASCADE, related_name='idempotency_keys',
    )
    # Plain integer, not a FK, so integrity does not depend on custody.
    holder_id = models.BigIntegerField(null=True, blank=True)
    action = models.CharField(max_length=200)
    request_hash = models.CharField(max_length=64, blank=True, default="")
    response_status = models.PositiveSmallIntegerField(null=True, blank=True)
    response_body = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'idempotency_keys'
        constraints = [
            # NULLs are distinct in PostgreSQL, so each actor type needs its own rule.
            models.UniqueConstraint(
                fields=['user', 'key'], condition=Q(user__isnull=False),
                name='uniq_idem_user_key',
            ),
            models.UniqueConstraint(
                fields=['holder_id', 'key'], condition=Q(holder_id__isnull=False),
                name='uniq_idem_holder_key',
            ),
            # Django 5.1+: use condition=. On older Django, use check= instead.
            models.CheckConstraint(
                condition=(
                    (Q(user__isnull=False) & Q(holder_id__isnull=True))
                    | (Q(user__isnull=True) & Q(holder_id__isnull=False))
                ),
                name='idem_exactly_one_actor',
            ),
        ]

    def __str__(self):
        return f'{self.key} ({self.action})'


class ActivityLog(models.Model):
    """Append-only, hash-chained audit trail. UPDATE/DELETE/TRUNCATE are blocked by a DB trigger."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name='activity_logs',
    )
    # Role that authorised the action. Null for holder actions.
    role = models.ForeignKey(
        'accounts.Role', null=True, blank=True,
        on_delete=models.PROTECT, related_name='activity_logs',
    )
    # Holder actions (e.g. a condition report from an emailed link). Plain integer, not a FK.
    holder_id = models.BigIntegerField(null=True, blank=True)
    action = models.CharField(max_length=50)
    entity = models.CharField(max_length=50)
    entity_id = models.BigIntegerField()
    logged_at = models.DateTimeField(default=timezone.now)
    prev_hash = models.CharField(max_length=64)
    entry_hash = models.CharField(max_length=64, unique=True)
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'activity_logs'
        ordering = ['id']
        indexes = [
            models.Index(fields=['entity', 'entity_id'], name='idx_activity_entity'),
            models.Index(fields=['logged_at'], name='idx_activity_logged_at'),
        ]
        constraints = [
            # Django 5.1+: use condition=. On older Django, use check= instead.
            models.CheckConstraint(
                condition=(
                    (Q(user__isnull=False) & Q(holder_id__isnull=True))
                    | (Q(user__isnull=True) & Q(holder_id__isnull=False))
                ),
                name='activity_exactly_one_actor',
            ),
        ]

    def __str__(self):
        return f'#{self.pk} {self.action} {self.entity}:{self.entity_id}'

    # Python-level guards. The DB trigger is the real protection (queryset
    # update()/delete() would bypass these).
    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError('ActivityLog entries are append-only.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError('ActivityLog entries cannot be deleted.')

    @staticmethod
    def compute_hash(prev_hash, user_id, role_id, holder_id, action, entity,
                     entity_id, logged_at, details):
        payload = json.dumps(
            {
                'prev': prev_hash,
                'user': user_id,
                'role': role_id,
                'holder': holder_id,
                'action': action,
                'entity': entity,
                'entity_id': entity_id,
                'at': logged_at.astimezone(dt_timezone.utc).isoformat(),
                'details': details,
            },
            sort_keys=True,
            separators=(',', ':'),
            default=str,
        )
        return salted_hmac(
            AUDIT_LOG_HMAC_SALT,
            payload,
            secret=_audit_hmac_secret(),
            algorithm="sha256",
        ).hexdigest()

    @classmethod
    def record(cls, *, action, entity, entity_id, user=None, role=None,
               holder_id=None, details=None):
        """Append one entry. Call integrity.services.log_activity(), not this directly."""
        if (user is None) == (holder_id is None):
            raise ValueError('Provide exactly one of user or holder_id.')
        # Make what we hash identical to what PostgreSQL stores (JSON-safe values only).
        details = json.loads(json.dumps(details or {}, default=str))

        with transaction.atomic():
            # Serialise writers so two requests can't fork the chain.
            # The lock is released when the surrounding transaction ends.
            with connection.cursor() as cur:
                cur.execute('SELECT pg_advisory_xact_lock(%s)', [_CHAIN_LOCK_KEY])
            last = cls.objects.order_by('-id').first()
            prev_hash = last.entry_hash if last else GENESIS_HASH
            logged_at = timezone.now()
            user_id = user.pk if user else None
            role_id = role.pk if role else None
            entry_hash = cls.compute_hash(
                prev_hash, user_id, role_id, holder_id, action, entity,
                entity_id, logged_at, details,
            )
            return cls.objects.create(
                user_id=user_id, role_id=role_id, holder_id=holder_id,
                action=action, entity=entity, entity_id=entity_id,
                logged_at=logged_at, prev_hash=prev_hash,
                entry_hash=entry_hash, details=details,
            )

    @classmethod
    def verify_chain(cls):
        """Return the id of the first tampered/broken entry, or None if the chain is intact."""
        expected_prev = GENESIS_HASH
        for row in cls.objects.order_by('id').iterator(chunk_size=2000):
            recomputed = cls.compute_hash(
                row.prev_hash, row.user_id, row.role_id, row.holder_id,
                row.action, row.entity, row.entity_id, row.logged_at, row.details,
            )
            if (
                not constant_time_compare(row.prev_hash, expected_prev)
                or not constant_time_compare(row.entry_hash, recomputed)
            ):
                return row.id
            expected_prev = row.entry_hash
        return None


class ActivityReview(models.Model):
    """Persistent review marker for critical ActivityLog events."""

    activity_log = models.OneToOneField(
        ActivityLog,
        on_delete=models.PROTECT,
        related_name="review",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="activity_reviews",
    )
    reviewed_at = models.DateTimeField(default=timezone.now)
    note = models.TextField(blank=True, default="")

    class Meta:
        db_table = "activity_reviews"

    def __str__(self):
        return f"Review for ActivityLog #{self.activity_log_id}"