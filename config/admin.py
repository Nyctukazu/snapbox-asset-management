from functools import wraps

from django.contrib import admin
from django.core.exceptions import PermissionDenied

from accounts.decorators import admin_mode_required


class ReadOnlyAdminMixin:
    """Prevent Django Admin mutations that would bypass OCC and ActivityLog."""

    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


def _superadmin_admin_mode_required(view):
    @admin_mode_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_superadmin:
            raise PermissionDenied("Super Admin access is required.")
        return view(request, *args, **kwargs)

    return wrapped


def protect_admin_site(site=admin.site):
    """Require verified Admin Mode + Super Admin for every Django Admin route."""
    if getattr(site, "_snapbox_protected", False):
        return site

    original_admin_view = site.admin_view

    def guarded_admin_view(view, cacheable=False):
        return _superadmin_admin_mode_required(
            original_admin_view(view, cacheable=cacheable)
        )

    site.admin_view = guarded_admin_view
    site.login = _superadmin_admin_mode_required(site.login)
    site._snapbox_protected = True
    return site
