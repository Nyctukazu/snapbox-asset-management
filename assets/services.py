"""Domain services for asset lookups and OCC-guarded asset writes.

Other apps (custody, operations) should call these functions inside a
``transaction.atomic()`` block instead of mutating Asset rows directly.
"""

from django.utils import timezone

from .label_services import (
    DEFAULT_BRANCH_PREFIX,
    DEFAULT_POOL_CAPACITY,
    LABELS_PER_PAGE,
    MAX_PDF_LABELS,
    LabelValidationError,
    format_label_code,
    list_label_pool,
    parse_label_code,
    render_labels_pdf,
    resolve_labels_for_export,
)
from .models import Asset


class AssetNotFoundError(Exception):
    """Raised when a requested non-archived asset cannot be found."""


class AssetVersionConflictError(Exception):
    """Raised when optimistic concurrency control (OCC) version check fails."""

    def __init__(self, asset, expected_version, current_version):
        self.asset = asset
        self.expected_version = expected_version
        self.current_version = current_version
        super().__init__(
            f"Asset {asset.unit_number} was modified concurrently "
            f"(expected v{expected_version}, current v{current_version})."
        )


def resolve_asset_by_code(code):
    """Find a non-archived asset by unit_number (case-insensitive) or old tag."""
    cleaned = (code or "").strip()
    if not cleaned:
        return None
    qs = Asset.objects.select_related("category").filter(is_archived=False)
    asset = qs.filter(unit_number__iexact=cleaned).first()
    if asset is not None:
        return asset
    return qs.filter(old_tag_number__iexact=cleaned).first()


def lock_asset_for_update(*, asset_id, expected_version=None):
    """Acquire a row lock on a non-archived Asset and verify its OCC version."""
    try:
        locked = (
            Asset.objects.select_for_update()
            .select_related("category")
            .get(pk=asset_id, is_archived=False)
        )
    except Asset.DoesNotExist as exc:
        raise AssetNotFoundError(f"Asset #{asset_id} was not found.") from exc

    if expected_version is not None and locked.version != expected_version:
        raise AssetVersionConflictError(locked, expected_version, locked.version)
    return locked


def verify_asset(*, asset_id, expected_version=None, condition=None, location=None):
    """Record an in-place audit verification on an Asset with OCC check."""
    locked = lock_asset_for_update(asset_id=asset_id, expected_version=expected_version)
    locked.last_verified_at = timezone.now()
    update_fields = ["last_verified_at", "version"]

    if condition:
        locked.condition = condition
        update_fields.append("condition")
    if location is not None and location.strip():
        locked.location = location.strip()
        update_fields.append("location")

    locked.version = locked.version + 1
    locked.save(update_fields=update_fields)
    return locked


def update_asset_state(
    *,
    asset_id,
    expected_version=None,
    status=None,
    condition=None,
    location=None,
):
    """Update status/condition/location on a locked Asset with OCC version bump."""
    locked = lock_asset_for_update(asset_id=asset_id, expected_version=expected_version)
    update_fields = ["version"]

    if status is not None:
        locked.status = status
        update_fields.append("status")
    if condition is not None:
        locked.condition = condition
        update_fields.append("condition")
    if location is not None:
        locked.location = location
        update_fields.append("location")

    locked.version = locked.version + 1
    locked.save(update_fields=update_fields)
    return locked
