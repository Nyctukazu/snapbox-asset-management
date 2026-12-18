"""Domain services for asset lookups and OCC-guarded asset writes.

Other apps (custody, operations) should call these functions inside a
``transaction.atomic()`` block instead of mutating Asset rows directly.
"""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, IntegerField, Q, Value, When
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
from .models import Asset, Category, validate_unit_number


class AssetNotFoundError(Exception):
    """Raised when a requested non-archived asset cannot be found."""


class AssetAlreadyExistsError(Exception):
    """Raised when attempting to bind a label code already assigned to another active asset."""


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


def list_categories():
    """Return all asset categories ordered by name."""
    return [
        {"id": cat.pk, "name": cat.name}
        for cat in Category.objects.all().order_by("name")
    ]


def search_linkable_assets(query="", *, limit=25):
    """Search active non-archived assets for QR label linking, prioritizing un-tagged assets."""
    cleaned = (query or "").strip()
    qs = Asset.objects.select_related("category").filter(is_archived=False)
    if cleaned:
        qs = qs.filter(
            Q(unit_number__icontains=cleaned)
            | Q(name__icontains=cleaned)
            | Q(model__icontains=cleaned)
            | Q(serial_number__icontains=cleaned)
            | Q(location__icontains=cleaned)
            | Q(category__name__icontains=cleaned)
        )
    qs = qs.annotate(
        tag_priority=Case(
            When(
                Q(unit_number__isnull=True)
                | Q(unit_number="")
                | Q(unit_number__istartswith="AUTO-"),
                then=Value(0),
            ),
            default=Value(1),
            output_field=IntegerField(),
        )
    ).order_by("tag_priority", "-created_at", "id")[:limit]

    results = []
    for asset in qs:
        display_name = (asset.name or "").strip()
        if not display_name or display_name == "Untitled Asset":
            display_name = (asset.model or "").strip() or "Untitled Asset"
        is_untagged = (
            not asset.unit_number
            or asset.unit_number.upper().startswith("AUTO-")
        )
        results.append(
            {
                "id": asset.pk,
                "unit_number": asset.unit_number or "",
                "name": display_name,
                "model": asset.model or "",
                "category": asset.category.name if asset.category_id else "",
                "location": asset.location or "",
                "status": asset.status or "",
                "version": asset.version,
                "is_untagged": is_untagged,
            }
        )
    return results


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


def create_asset_for_label(
    *,
    unit_number,
    name,
    category_id,
    model="",
    location="",
    condition="good",
    serial_number="",
    status="available",
):
    """Create a new active Asset bound to a scanned QR label code."""
    normalized_code = (unit_number or "").strip().upper()
    if not normalized_code:
        raise ValueError("A QR label code is required to create an asset.")
    try:
        validate_unit_number(normalized_code)
    except ValidationError as exc:
        raise ValueError(exc.messages[0]) from exc
    if Asset.objects.select_for_update().filter(
        unit_number__iexact=normalized_code, is_archived=False
    ).exists():
        raise AssetAlreadyExistsError(
            f"Label code {normalized_code} is already linked to an active asset."
        )
    try:
        category = Category.objects.get(pk=int(category_id))
    except (ValueError, TypeError, Category.DoesNotExist) as exc:
        raise ValueError("Select a valid asset category.") from exc

    cleaned_name = (name or "").strip() or (model or "").strip()
    if not cleaned_name:
        raise ValueError("Asset name or model is required.")

    try:
        with transaction.atomic():
            asset = Asset.objects.create(
                name=cleaned_name,
                unit_number=normalized_code,
                category=category,
                model=(model or "").strip() or cleaned_name,
                serial_number=(serial_number or "").strip() or None,
                status=(status or "available").strip(),
                condition=(condition or "good").strip(),
                location=(location or "").strip() or None,
                version=1,
            )
    except IntegrityError as exc:
        raise AssetAlreadyExistsError(
            f"Label code {normalized_code} is already linked to another active asset."
        ) from exc
    return asset


def edit_asset_details(
    *,
    asset_id,
    expected_version,
    name=None,
    model=None,
    category_id=None,
    location=None,
    condition=None,
    serial_number=None,
    status=None,
):
    """Inline-edit a linked Asset with strict OCC version verification."""
    locked = lock_asset_for_update(asset_id=asset_id, expected_version=expected_version)
    update_fields = ["version"]

    if name is not None and name.strip():
        locked.name = name.strip()
        update_fields.append("name")
    if model is not None:
        locked.model = model.strip() or None
        update_fields.append("model")
    if category_id is not None and str(category_id).strip():
        try:
            locked.category = Category.objects.get(pk=int(category_id))
        except (ValueError, TypeError, Category.DoesNotExist) as exc:
            raise ValueError("Select a valid asset category.") from exc
        update_fields.append("category")
    if location is not None:
        locked.location = location.strip() or None
        update_fields.append("location")
    if condition is not None and condition.strip():
        locked.condition = condition.strip()
        update_fields.append("condition")
    if serial_number is not None:
        locked.serial_number = serial_number.strip() or None
        update_fields.append("serial_number")
    if status is not None and status.strip():
        locked.status = status.strip()
        update_fields.append("status")

    locked.version = locked.version + 1
    locked.save(update_fields=update_fields)
    return locked


def link_label_to_asset(*, asset_id, label_code, expected_version=None):
    """Bind a scanned QR code to an existing active Asset with OCC check."""
    normalized_code = (label_code or "").strip().upper()
    if not normalized_code:
        raise ValueError("A QR label code is required.")
    try:
        validate_unit_number(normalized_code)
    except ValidationError as exc:
        raise ValueError(exc.messages[0]) from exc

    if (
        Asset.objects.select_for_update()
        .filter(unit_number__iexact=normalized_code, is_archived=False)
        .exclude(pk=asset_id)
        .exists()
    ):
        raise AssetAlreadyExistsError(
            f"Label code {normalized_code} is already linked to another active asset."
        )

    locked = lock_asset_for_update(asset_id=asset_id, expected_version=expected_version)
    previous_code = locked.unit_number or ""
    update_fields = ["unit_number", "version"]

    if (
        previous_code
        and previous_code.upper() != normalized_code
        and not previous_code.upper().startswith("AUTO-")
        and not locked.old_tag_number
    ):
        locked.old_tag_number = previous_code
        update_fields.append("old_tag_number")

    locked.unit_number = normalized_code
    locked.version = locked.version + 1
    try:
        with transaction.atomic():
            locked.save(update_fields=update_fields)
    except IntegrityError as exc:
        raise AssetAlreadyExistsError(
            f"Label code {normalized_code} is already linked to another active asset."
        ) from exc
    return locked, previous_code


def verify_asset(
    *,
    asset_id,
    expected_version=None,
    condition=None,
    location=None,
    audit_status="pass",
):
    """Record an in-place audit verification on an Asset with OCC check."""
    locked = lock_asset_for_update(asset_id=asset_id, expected_version=expected_version)
    locked.last_verified_at = timezone.now()
    update_fields = ["last_verified_at", "version"]

    if condition:
        locked.condition = condition
        update_fields.append("condition")
    elif audit_status == "fail" and (not locked.condition or locked.condition == "good"):
        locked.condition = "needs_repair"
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
