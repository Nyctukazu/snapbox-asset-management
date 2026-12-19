from django.contrib import admin

from config.admin import ReadOnlyAdminMixin

from .models import Asset, Category, Location


@admin.register(Category)
class CategoryAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    search_fields = ('name',)


@admin.register(Location)
class LocationAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('location_name', 'description')
    search_fields = ('location_name', 'description')


@admin.register(Asset)
class AssetAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ('unit_number', 'model', 'category', 'status', 'condition', 'location', 'is_archived')
    list_filter = ('category', 'status', 'is_archived')
    search_fields = ('unit_number', 'serial_number', 'old_tag_number', 'model')