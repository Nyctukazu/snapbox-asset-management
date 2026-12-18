from django.contrib import admin

from config.admin import ReadOnlyAdminMixin

from .models import Assignment, Holder


@admin.register(Holder)
class HolderAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('last_name', 'first_name', 'ministry', 'contact_number', 'email')
    list_filter = ('ministry',)
    search_fields = ('first_name', 'last_name', 'email')


@admin.register(Assignment)
class AssignmentAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('asset', 'holder', 'assignment_type', 'assigned_at', 'returned_at')
    list_filter = ('assignment_type',)
    raw_id_fields = ('asset', 'holder')
