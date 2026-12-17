from django.db import models

class Category(models.Model):
    name = models.CharField(max_length=50, unique=True)
    description = models.TextField(blank=True)

    class Meta:
        db_table = 'categories'
        verbose_name_plural = 'categories'
        ordering = ['name']

    def __str__(self):
        return self.name

class Asset(models.Model):
    name = models.CharField(max_length=100, default="Untitled Asset")
    photo = models.ImageField(upload_to="assets/photos/", null=True, blank=True)
    unit_number = models.CharField(max_length=50, null=True, blank=True)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name='assets')
    model = models.CharField(max_length=50, null=True, blank=True)
    serial_number = models.CharField(max_length=50, null=True, blank=True)
    old_tag_number = models.CharField(max_length=50, null=True, blank=True)
    status = models.CharField(max_length=50, null=True, blank=True)
    condition = models.CharField(max_length=50, null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    location = models.CharField(max_length=100, null=True, blank=True)
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    version = models.PositiveBigIntegerField(default=1)     
    last_verified_at = models.DateTimeField(null=True, blank=True)
    warranty_expiry = models.DateField(null=True, blank=True)

    class Meta:
        db_table = 'assets'
        indexes = [
            models.Index(fields=['status'], name='idx_assets_status'),
        ]

    def __str__(self):
        return f'{self.unit_number} ({self.model})'