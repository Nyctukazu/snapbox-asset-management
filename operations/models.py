from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class LabelBatch(models.Model):
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='label_batches'
    )
    first_code = models.CharField(max_length=15)
    last_code = models.CharField(max_length=15)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'label_batches'
        verbose_name_plural = 'label batches'

    def __str__(self):
        return f'{self.first_code} - {self.last_code}'


class QRLabel(models.Model):
    label_code = models.CharField(max_length=15, primary_key=True)
    batch = models.ForeignKey(LabelBatch, on_delete=models.PROTECT, related_name='labels')
    asset = models.ForeignKey(
        'assets.Asset', on_delete=models.PROTECT, null=True, blank=True, related_name='qr_labels'
    )
    linked_at = models.DateTimeField(null=True, blank=True)  # NULL until stuck on an asset
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'qr_labels'
        constraints = [
            models.CheckConstraint(
                condition=Q(asset__isnull=True, linked_at__isnull=True)
                | Q(asset__isnull=False, linked_at__isnull=False),
                name='ck_label_asset_matches_linked_at',
            ),
            # Only one live (non-revoked) label per asset
            models.UniqueConstraint(
                fields=['asset'],
                condition=Q(asset__isnull=False, revoked_at__isnull=True),
                name='uq_one_active_label',
            ),
        ]

    def __str__(self):
        return self.label_code


class RepairLog(models.Model):
    asset = models.ForeignKey('assets.Asset', on_delete=models.PROTECT, related_name='repair_logs')
    logged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='repairs_logged'
    )
    issue = models.TextField()
    repaired_at = models.DateTimeField(null=True, blank=True)
    reported_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'repair_logs'

    def __str__(self):
        return f'{self.asset}: {self.issue[:40]}'
