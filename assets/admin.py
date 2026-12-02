from django.contrib import admin

from .models import Asset, Category

@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    search_fields = ('name',)

@admin.register(Asset)
class AssetAdmin(admin.ModelAdmin):
    list_display = ('unit_number', 'model', 'category', 'status', 'condition', 'location', 'is_archived')
    list_filter = ('category', 'status', 'is_archived')
    search_fields = ('unit_number', 'serial_number', 'old_tag_number', 'model')