"""Domain services for asset lookups and OCC-guarded asset writes.

Other apps (custody, operations) should call these functions inside a
``transaction.atomic()`` block instead of mutating Asset rows directly.
"""

import re
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.utils import timezone

from integrity.services import log_activity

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
from .models import Asset, Category, Location, validate_unit_number


UNUSABLE_CONDITIONS = frozenset({"needs_repair", "damaged"})
_OFFICIAL_QR_CODE_RE = re.compile(r"^[A-Z]{2,6}-\d{1,7}$")


def is_official_qr_code(code: str | None) -> bool:
    """Return True if code matches the branch-prefixed SnapBox QR format (e.g. MNL-00001)."""
    return bool(code and _OFFICIAL_QR_CODE_RE.fullmatch(code.strip().upper()))


def asset_has_active_qr_label(asset) -> bool:
    """Return True when the asset is deployed with an active (non-revoked) QR label."""
    if asset is None:
        return False
    if asset.pk and hasattr(asset, "qr_labels"):
        if asset.qr_labels.filter(revoked_at__isnull=True).exists():
            return True
    candidate = (asset.unit_number or "").strip().upper()
    if is_official_qr_code(candidate):
        if asset.pk and hasattr(asset, "qr_labels"):
            if asset.qr_labels.filter(
                label_code__iexact=candidate, revoked_at__isnull=False
            ).exists():
                return False
        return True
    return False


def is_asset_checked_out(asset) -> bool:
    """Return True if the asset has an active (unreturned) custody assignment."""
    return bool(
        asset is not None
        and asset.pk
        and hasattr(asset, "assignments")
        and asset.assignments.filter(returned_at__isnull=True).exists()
    )


def derive_asset_status(
    *,
    condition: str | None,
    has_qr_label: bool,
    is_checked_out: bool = False,
) -> str:
    """Compute canonical Asset.status from custody state, condition, and QR deployment."""
    if is_checked_out:
        return "checked_out"
    if (condition or "").strip().lower() in UNUSABLE_CONDITIONS:
        return "unusable"
    if has_qr_label:
        return "available"
    return "stored"


def sync_asset_status(
    asset,
    *,
    has_qr_label: bool | None = None,
    is_checked_out: bool | None = None,
) -> str:
    """Derive canonical status for an Asset instance using reverse relations for missing flags."""
    qr_flag = asset_has_active_qr_label(asset) if has_qr_label is None else has_qr_label
    out_flag = is_asset_checked_out(asset) if is_checked_out is None else is_checked_out
    return derive_asset_status(
        condition=asset.condition,
        has_qr_label=qr_flag,
        is_checked_out=out_flag,
    )


class AssetNotFoundError(Exception):
    """Raised when a requested non-archived asset cannot be found."""


class AssetLifecycleError(Exception):
    """Raised when an archive, restore, or permanent-delete rule is violated."""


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


class CategoryValidationError(Exception):
    """Raised when a category name or description fails validation."""


class CategoryAlreadyExistsError(Exception):
    """Raised when creating or renaming a category to an existing name."""


class CategoryNotFoundError(Exception):
    """Raised when a requested category does not exist."""


class CategoryInUseError(Exception):
    """Raised when attempting to delete a category still referenced by assets."""


def list_categories():
    """Return all asset categories ordered by name."""
    return [
        {"id": cat.pk, "name": cat.name}
        for cat in Category.objects.all().order_by("name")
    ]


def list_categories_with_counts():
    """Return all categories ordered by name with active asset counts."""
    rows = Category.objects.annotate(
        asset_count=Count("assets", filter=Q(assets__is_archived=False))
    ).order_by("name")
    return [
        {
            "id": cat.pk,
            "name": cat.name,
            "description": cat.description or "",
            "asset_count": cat.asset_count,
            "search": f"{cat.name} {cat.description or ''}".strip().lower(),
        }
        for cat in rows
    ]


def _normalize_category_fields(name, description=""):
    cleaned_name = (name or "").strip()
    cleaned_desc = (description or "").strip()
    if not cleaned_name:
        raise CategoryValidationError("Category name is required.")
    if len(cleaned_name) > 50:
        raise CategoryValidationError("Category name must be 50 characters or fewer.")
    return cleaned_name, cleaned_desc


def _serialize_category(cat, asset_count=0):
    return {
        "id": cat.pk,
        "name": cat.name,
        "description": cat.description or "",
        "asset_count": asset_count,
        "search": f"{cat.name} {cat.description or ''}".strip().lower(),
    }


def create_category(*, name, description="", actor=None, role=None):
    cleaned_name, cleaned_desc = _normalize_category_fields(name, description)
    with transaction.atomic():
        if Category.objects.filter(name__iexact=cleaned_name).exists():
            raise CategoryAlreadyExistsError(
                f"A category named '{cleaned_name}' already exists."
            )
        try:
            cat = Category.objects.create(name=cleaned_name, description=cleaned_desc)
        except IntegrityError as exc:
            raise CategoryAlreadyExistsError(
                f"A category named '{cleaned_name}' already exists."
            ) from exc
        if actor is not None:
            log_activity(
                action="category.create",
                entity="category",
                entity_id=cat.pk,
                user=actor,
                role=role,
                details={"name": cat.name, "source": "menu"},
            )
    return _serialize_category(cat, asset_count=0)


def update_category(*, category_id, name, description="", actor=None, role=None):
    cleaned_name, cleaned_desc = _normalize_category_fields(name, description)
    with transaction.atomic():
        cat = Category.objects.select_for_update().filter(pk=category_id).first()
        if cat is None:
            raise CategoryNotFoundError("Category not found.")
        if Category.objects.filter(name__iexact=cleaned_name).exclude(pk=cat.pk).exists():
            raise CategoryAlreadyExistsError(
                f"A category named '{cleaned_name}' already exists."
            )
        old_name = cat.name
        cat.name = cleaned_name
        cat.description = cleaned_desc
        try:
            cat.save(update_fields=["name", "description"])
        except IntegrityError as exc:
            raise CategoryAlreadyExistsError(
                f"A category named '{cleaned_name}' already exists."
            ) from exc
        active_count = Asset.objects.filter(category=cat, is_archived=False).count()
        if actor is not None:
            log_activity(
                action="category.update",
                entity="category",
                entity_id=cat.pk,
                user=actor,
                role=role,
                details={"old_name": old_name, "name": cat.name, "source": "menu"},
            )
    return _serialize_category(cat, asset_count=active_count)


def delete_category(*, category_id, actor=None, role=None):
    with transaction.atomic():
        cat = Category.objects.select_for_update().filter(pk=category_id).first()
        if cat is None:
            raise CategoryNotFoundError("Category not found.")
        total_refs = Asset.objects.filter(category=cat).count()
        if total_refs > 0:
            raise CategoryInUseError(
                f"Cannot delete '{cat.name}' because {total_refs} asset"
                f"{'s' if total_refs != 1 else ''} still reference it."
            )
        deleted_name = cat.name
        deleted_id = cat.pk
        cat.delete()
        if actor is not None:
            log_activity(
                action="category.delete",
                entity="category",
                entity_id=deleted_id,
                user=actor,
                role=role,
                details={"name": deleted_name, "source": "menu"},
            )
    return deleted_id


class LocationValidationError(Exception):
    """Raised when a location name or description fails validation."""


class LocationAlreadyExistsError(Exception):
    """Raised when creating or renaming a location to an existing name."""


class LocationNotFoundError(Exception):
    """Raised when a requested location does not exist."""


def _normalize_location_fields(location_name, description=""):
    cleaned_name = (location_name or "").strip()
    cleaned_desc = (description or "").strip()
    if not cleaned_name:
        raise LocationValidationError("Location name is required.")
    if len(cleaned_name) > 100:
        raise LocationValidationError("Location name must be 100 characters or fewer.")
    return cleaned_name, cleaned_desc


def _serialize_location(loc, asset_count=0):
    return {
        "id": loc.pk,
        "location_name": loc.location_name,
        "name": loc.location_name,
        "description": loc.description or "",
        "asset_count": asset_count,
        "count": asset_count,
        "search": f"{loc.location_name} {loc.description or ''}".strip().lower(),
    }


def list_locations():
    """Return all Location names ordered alphabetically for form dropdowns."""
    return list(
        Location.objects.all()
        .order_by("location_name")
        .values_list("location_name", flat=True)
    )


def list_locations_with_counts():
    """Return all locations ordered by location_name with active asset counts."""
    count_rows = (
        Asset.objects.filter(is_archived=False)
        .exclude(location__isnull=True)
        .exclude(location="")
        .values("location")
        .annotate(count=Count("pk"))
    )
    count_by_lower = {}
    for row in count_rows:
        key = (row["location"] or "").strip().casefold()
        if key:
            count_by_lower[key] = count_by_lower.get(key, 0) + row["count"]
    return [
        _serialize_location(loc, count_by_lower.get(loc.location_name.casefold(), 0))
        for loc in Location.objects.all().order_by("location_name")
    ]


def create_location(*, location_name, description="", actor=None, role=None):
    cleaned_name, cleaned_desc = _normalize_location_fields(location_name, description)
    with transaction.atomic():
        if Location.objects.filter(location_name__iexact=cleaned_name).exists():
            raise LocationAlreadyExistsError(
                f"A location named '{cleaned_name}' already exists."
            )
        try:
            loc = Location.objects.create(
                location_name=cleaned_name, description=cleaned_desc
            )
        except IntegrityError as exc:
            raise LocationAlreadyExistsError(
                f"A location named '{cleaned_name}' already exists."
            ) from exc
        active_count = Asset.objects.filter(
            is_archived=False, location__iexact=loc.location_name
        ).count()
        if actor is not None:
            log_activity(
                action="location.create",
                entity="location",
                entity_id=loc.pk,
                user=actor,
                role=role,
                details={"location_name": loc.location_name, "source": "menu"},
            )
    return _serialize_location(loc, asset_count=active_count)


def update_location(*, location_id, location_name, description="", actor=None, role=None):
    cleaned_name, cleaned_desc = _normalize_location_fields(location_name, description)
    with transaction.atomic():
        loc = Location.objects.select_for_update().filter(pk=location_id).first()
        if loc is None:
            raise LocationNotFoundError("Location not found.")
        if (
            Location.objects.filter(location_name__iexact=cleaned_name)
            .exclude(pk=loc.pk)
            .exists()
        ):
            raise LocationAlreadyExistsError(
                f"A location named '{cleaned_name}' already exists."
            )
        old_name = loc.location_name
        loc.location_name = cleaned_name
        loc.description = cleaned_desc
        try:
            loc.save(update_fields=["location_name", "description"])
        except IntegrityError as exc:
            raise LocationAlreadyExistsError(
                f"A location named '{cleaned_name}' already exists."
            ) from exc
        if old_name.casefold() != cleaned_name.casefold():
            Asset.objects.filter(location__iexact=old_name).update(location=cleaned_name)
        active_count = Asset.objects.filter(
            is_archived=False, location__iexact=loc.location_name
        ).count()
        if actor is not None:
            log_activity(
                action="location.update",
                entity="location",
                entity_id=loc.pk,
                user=actor,
                role=role,
                details={
                    "old_name": old_name,
                    "location_name": loc.location_name,
                    "source": "menu",
                },
            )
    return _serialize_location(loc, asset_count=active_count)


def delete_location(*, location_id, actor=None, role=None):
    with transaction.atomic():
        loc = Location.objects.select_for_update().filter(pk=location_id).first()
        if loc is None:
            raise LocationNotFoundError("Location not found.")
        deleted_name = loc.location_name
        deleted_id = loc.pk
        cleared_count = Asset.objects.filter(location__iexact=deleted_name).update(
            location=None
        )
        loc.delete()
        if actor is not None:
            log_activity(
                action="location.delete",
                entity="location",
                entity_id=deleted_id,
                user=actor,
                role=role,
                details={
                    "location_name": deleted_name,
                    "cleared_assets": cleared_count,
                    "source": "menu",
                },
            )
    return deleted_id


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

    effective_condition = (condition or "good").strip()
    derived_status = derive_asset_status(
        condition=effective_condition,
        has_qr_label=True,
        is_checked_out=False,
    )

    try:
        with transaction.atomic():
            asset = Asset.objects.create(
                name=cleaned_name,
                unit_number=normalized_code,
                category=category,
                model=(model or "").strip() or cleaned_name,
                serial_number=(serial_number or "").strip() or None,
                status=derived_status,
                condition=effective_condition,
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

    locked.status = sync_asset_status(locked)
    if "status" not in update_fields:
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
    locked.status = derive_asset_status(
        condition=locked.condition,
        has_qr_label=True,
        is_checked_out=is_asset_checked_out(locked),
    )
    if "status" not in update_fields:
        update_fields.append("status")
    locked.version = locked.version + 1
    try:
        with transaction.atomic():
            locked.save(update_fields=update_fields)
    except IntegrityError as exc:
        raise AssetAlreadyExistsError(
            f"Label code {normalized_code} is already linked to another active asset."
        ) from exc
    return locked, previous_code


def unlink_label_from_asset(*, asset_id, expected_version=None):
    """Detach the QR label code from an active Asset, assigning an internal AUTO-* ID."""
    locked = lock_asset_for_update(asset_id=asset_id, expected_version=expected_version)
    previous_code = locked.unit_number or ""
    while True:
        candidate = f"AUTO-{uuid4().hex[:10].upper()}"
        if not Asset.objects.filter(unit_number__iexact=candidate).exists():
            new_code = candidate
            break

    update_fields = ["unit_number", "status", "version"]
    if (
        previous_code
        and not previous_code.upper().startswith("AUTO-")
        and not locked.old_tag_number
    ):
        locked.old_tag_number = previous_code
        update_fields.append("old_tag_number")

    locked.unit_number = new_code
    locked.status = derive_asset_status(
        condition=locked.condition,
        has_qr_label=False,
        is_checked_out=is_asset_checked_out(locked),
    )
    locked.version = locked.version + 1
    locked.save(update_fields=update_fields)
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

    locked.status = sync_asset_status(locked)
    if "status" not in update_fields:
        update_fields.append("status")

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


def asset_has_footprint(asset) -> bool:
    """Return True if the asset has left any operational, custody, QR, repair, or edit footprint."""
    from integrity.models import ActivityLog

    if asset is None or not asset.pk:
        return True
    if asset.is_archived:
        return True
    if asset.last_verified_at is not None or asset.version > 1:
        return True
    if hasattr(asset, "assignments") and asset.assignments.exists():
        return True
    if hasattr(asset, "repair_logs") and asset.repair_logs.exists():
        return True
    if hasattr(asset, "qr_labels") and asset.qr_labels.exists():
        return True
    if is_official_qr_code(asset.unit_number):
        return True
    if (
        ActivityLog.objects.filter(entity="asset", entity_id=asset.pk)
        .exclude(action="asset.register")
        .exists()
    ):
        return True
    return False


def archive_asset(*, asset_id, actor, role=None):
    """Archive a damaged (beyond-repair) asset with a 24-hour undo window."""
    with transaction.atomic():
        try:
            locked = (
                Asset.objects.select_for_update()
                .select_related("category")
                .get(pk=asset_id, is_archived=False)
            )
        except Asset.DoesNotExist as exc:
            raise AssetNotFoundError(f"Asset #{asset_id} was not found.") from exc

        if is_asset_checked_out(locked):
            raise AssetLifecycleError(
                "Cannot archive a checked-out asset. Check it in first."
            )
        if (locked.condition or "").strip().lower() != "damaged":
            raise AssetLifecycleError(
                "Only assets marked as Damaged (beyond repair) can be archived."
            )

        now = timezone.now()
        locked.is_archived = True
        locked.archived_at = now
        locked.status = "unusable"
        locked.version = locked.version + 1
        locked.save(update_fields=["is_archived", "archived_at", "status", "version"])

        log_activity(
            action="asset.archive",
            entity="asset",
            entity_id=locked.pk,
            user=actor,
            role=role,
            details={
                "unit_number": locked.unit_number,
                "archived_at": now.isoformat(),
                "undo_hours": 24,
            },
        )
        return locked


def restore_archived_asset(*, asset_id, actor, role=None):
    """Undo archiving within the 24-hour undo window."""
    with transaction.atomic():
        try:
            locked = (
                Asset.objects.select_for_update()
                .select_related("category")
                .get(pk=asset_id, is_archived=True)
            )
        except Asset.DoesNotExist as exc:
            raise AssetNotFoundError(f"Archived asset #{asset_id} was not found.") from exc

        if not locked.can_restore_archive:
            raise AssetLifecycleError(
                "The 24-hour undo window has expired. This archived asset can no longer be restored."
            )
        if (
            locked.unit_number
            and Asset.objects.filter(
                unit_number__iexact=locked.unit_number, is_archived=False
            )
            .exclude(pk=locked.pk)
            .exists()
        ):
            raise AssetLifecycleError(
                f"Asset ID {locked.unit_number} is already in use by another active asset."
            )

        locked.is_archived = False
        locked.archived_at = None
        locked.status = sync_asset_status(locked)
        locked.version = locked.version + 1
        locked.save(update_fields=["is_archived", "archived_at", "status", "version"])

        log_activity(
            action="asset.restore",
            entity="asset",
            entity_id=locked.pk,
            user=actor,
            role=role,
            details={"unit_number": locked.unit_number},
        )
        return locked


def permanently_delete_asset(*, asset_id, actor, role=None):
    """Permanently delete a newly created asset ONLY if it has left zero operational footprint."""
    with transaction.atomic():
        try:
            locked = (
                Asset.objects.select_for_update()
                .get(pk=asset_id, is_archived=False)
            )
        except Asset.DoesNotExist as exc:
            raise AssetNotFoundError(f"Asset #{asset_id} was not found.") from exc

        if asset_has_footprint(locked):
            raise AssetLifecycleError(
                "This asset has recorded history and cannot be permanently deleted. "
                "Mark it as Damaged and archive it instead."
            )

        pk = locked.pk
        unit_number = locked.unit_number
        name = locked.name
        old_photo_name = locked.photo.name if locked.photo else ""
        old_storage = locked.photo.storage if old_photo_name else None

        locked.delete()
        if old_photo_name and old_storage:
            transaction.on_commit(
                lambda name=old_photo_name, storage=old_storage: (
                    storage.delete(name) if storage.exists(name) else None
                )
            )

        log_activity(
            action="asset.delete_mistake",
            entity="asset",
            entity_id=pk,
            user=actor,
            role=role,
            details={
                "unit_number": unit_number,
                "name": name,
                "reason": "created_by_mistake",
            },
        )
        return unit_number
