import re
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

UNIT_NUMBER_RE = re.compile(r"^[A-Za-z0-9._-]+$")
RESERVED_UNIT_NUMBERS = frozenset({"add"})
ARCHIVE_UNDO_WINDOW = timedelta(hours=24)


def validate_unit_number(value):
    cleaned = (value or "").strip()
    if not cleaned:
        return
    if not UNIT_NUMBER_RE.fullmatch(cleaned):
        raise ValidationError(
            "Asset ID may only contain letters, numbers, dots, underscores, and hyphens."
        )
    if cleaned.casefold() in RESERVED_UNIT_NUMBERS:
        raise ValidationError(
            f"'{cleaned}' is a reserved Asset ID and cannot be used."
        )


class Category(models.Model):
    name = models.CharField(max_length=50, unique=True)
    description = models.TextField(blank=True)

    class Meta:
        db_table = 'categories'
        verbose_name_plural = 'categories'
        ordering = ['name']

    def __str__(self):
        return self.name


class Location(models.Model):
    location_name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)

    class Meta:
        db_table = 'locations'
        ordering = ['location_name']

    def __str__(self):
        return self.location_name

class Asset(models.Model):
    name = models.CharField(max_length=100, default="Untitled Asset")
    photo = models.ImageField(upload_to="assets/photos/", null=True, blank=True)
    unit_number = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        validators=[validate_unit_number],
    )
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name='assets')
    model = models.CharField(max_length=50, null=True, blank=True)
    serial_number = models.CharField(max_length=50, null=True, blank=True)
    old_tag_number = models.CharField(max_length=50, null=True, blank=True)
    status = models.CharField(max_length=50, null=True, blank=True)
    condition = models.CharField(max_length=50, null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    location = models.CharField(max_length=100, null=True, blank=True)
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    version = models.PositiveBigIntegerField(default=1)     
    last_verified_at = models.DateTimeField(null=True, blank=True)
    warranty_expiry = models.DateField(null=True, blank=True)

    class Meta:
        db_table = 'assets'
        indexes = [
            models.Index(fields=['status'], name='idx_assets_status'),
        ]
        constraints = [
            models.UniqueConstraint(
                Lower("unit_number"),
                condition=Q(is_archived=False) & Q(unit_number__isnull=False) & ~Q(unit_number=""),
                name="uq_active_asset_unit_number_ci",
            ),
        ]

    @property
    def archive_undo_deadline(self):
        if self.is_archived and self.archived_at:
            return self.archived_at + ARCHIVE_UNDO_WINDOW
        return None

    @property
    def can_restore_archive(self):
        deadline = self.archive_undo_deadline
        return bool(deadline and timezone.now() < deadline)

    def __str__(self):
        return f'{self.unit_number} ({self.model})'