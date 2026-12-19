from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.urls import NoReverseMatch, reverse
from django.utils import timezone


class Holder(models.Model):
    """A person/office that receives assets. Holders do NOT have a login."""
    first_name = models.CharField(max_length=50)
    last_name = models.CharField(max_length=50)
    ministry = models.CharField(max_length=50)
    contact_number = models.CharField(max_length=15)
    email = models.EmailField(max_length=50)
    photo = models.ImageField(upload_to="custody/photos/", null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        db_table = 'holders'
        ordering = ['last_name', 'first_name']

    def __str__(self):
        return f'{self.first_name} {self.last_name} ({self.ministry})'

    @property
    def photo_url(self):
        if self.pk and self.photo:
            try:
                version = quote(Path(self.photo.name).name)
                return f"{reverse('custody:custodian_photo', args=[self.pk])}?v={version}"
            except NoReverseMatch:
                return ""
        return ""

    def anonymize(self):
        """Erase personal data in place while preserving assignment history."""
        old_photo_name = self.photo.name if self.photo else ""
        old_photo_storage = self.photo.storage if old_photo_name else None
        self.first_name = "Deleted"
        self.last_name = "Custodian"
        self.email = f"deleted-holder-{self.pk}@erased.invalid"
        self.contact_number = ""
        self.ministry = ""
        self.photo = ""
        self.save(
            update_fields=[
                "first_name",
                "last_name",
                "email",
                "contact_number",
                "ministry",
                "photo",
            ]
        )
        if old_photo_name and old_photo_storage and old_photo_storage.exists(old_photo_name):
            old_photo_storage.delete(old_photo_name)


class Assignment(models.Model):
    asset = models.ForeignKey('assets.Asset', on_delete=models.PROTECT, related_name='assignments')
    holder = models.ForeignKey(Holder, on_delete=models.PROTECT, related_name='assignments')
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='assignments_made'
    )
    assignment_type = models.CharField(max_length=25)
    assigned_at = models.DateTimeField(default=timezone.now)
    returned_at = models.DateTimeField(null=True, blank=True)
    return_condition = models.CharField(max_length=100, null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        db_table = 'assignments'
        constraints = [
            models.CheckConstraint(
                condition=Q(returned_at__isnull=True) | Q(returned_at__gte=F('assigned_at')),
                name='ck_assignment_return_after_assign',
            ),
            # An asset can only be with one holder at a time
            models.UniqueConstraint(
                fields=['asset'],
                condition=Q(returned_at__isnull=True),
                name='uq_one_active_assignment',
            ),
        ]

    def __str__(self):
        return f'{self.asset} -> {self.holder}'
