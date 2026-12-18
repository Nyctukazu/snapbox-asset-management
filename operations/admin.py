from django.contrib import admin

from config.admin import ReadOnlyAdminMixin

from .models import LabelBatch, QRLabel, RepairLog


@admin.register(LabelBatch)
class LabelBatchAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'first_code', 'last_code', 'created_by', 'created_at')


@admin.register(QRLabel)
class QRLabelAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('label_code', 'batch', 'asset', 'linked_at', 'revoked_at')
    search_fields = ('label_code',)
    raw_id_fields = ('asset',)


@admin.register(RepairLog)
class RepairLogAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('asset', 'issue', 'reported_at', 'repaired_at', 'logged_by')
    raw_id_fields = ('asset',)
