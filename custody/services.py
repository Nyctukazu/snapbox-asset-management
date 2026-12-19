"""Domain services for custody check-out and check-in workflows.

All functions assume the caller has opened ``transaction.atomic()``.
"""

from django.utils import timezone

from accounts.models import Role
from assets.services import (
    UNUSABLE_CONDITIONS,
    asset_has_active_qr_label,
    derive_asset_status,
    lock_asset_for_update,
)

from .models import Assignment


def can_view_holder_contact(user) -> bool:
    return (
        bool(user)
        and user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (user.can_enter_admin_mode or user.has_role(Role.ASSIGNMENT_OFFICER))
    )


class CustodyStateError(Exception):
    """Raised when an asset's current custody state prevents the requested action."""


def get_active_assignment(asset):
    """Return the active (unreturned) Assignment for an asset, or None."""
    return (
        Assignment.objects.select_related("holder")
        .filter(asset=asset, returned_at__isnull=True)
        .first()
    )


def has_active_assignment(asset_id, *, lock=False) -> bool:
    qs = Assignment.objects.filter(asset_id=asset_id, returned_at__isnull=True)
    if lock:
        qs = qs.select_for_update()
    return qs.exists()


def checkout_asset(
    *,
    asset_id,
    holder,
    assigned_by,
    assignment_type="standard",
    notes="",
    expected_version=None,
):
    """Assign an asset to a holder with OCC check and atomic status transition."""
    locked = lock_asset_for_update(asset_id=asset_id, expected_version=expected_version)
    if Assignment.objects.select_for_update().filter(
        asset=locked, returned_at__isnull=True
    ).exists():
        raise CustodyStateError("This asset is already checked out.")
    if not asset_has_active_qr_label(locked):
        raise CustodyStateError(
            "This asset has no QR label (stored) and cannot be checked out until a QR label is linked."
        )
    if locked.status in ("unusable", "stored"):
        raise CustodyStateError(
            f"This asset is marked '{locked.status.replace('_', ' ')}' and cannot be checked out."
        )
    if (locked.condition or "").strip().lower() in UNUSABLE_CONDITIONS:
        raise CustodyStateError(
            "This asset needs repair or is damaged (unusable) and cannot be checked out until repaired."
        )

    assignment = Assignment.objects.create(
        asset=locked,
        holder=holder,
        assigned_by=assigned_by,
        assignment_type=assignment_type or "standard",
        notes=(notes or "").strip(),
    )
    locked.status = "checked_out"
    locked.version = locked.version + 1
    locked.save(update_fields=["status", "version"])
    return locked, assignment


def checkin_asset(
    *,
    asset_id,
    return_condition="good",
    notes="",
    expected_version=None,
):
    """Return an active asset assignment with OCC check and status/condition update."""
    locked = lock_asset_for_update(asset_id=asset_id, expected_version=expected_version)
    active = (
        Assignment.objects.select_for_update()
        .select_related("holder")
        .filter(asset=locked, returned_at__isnull=True)
        .first()
    )
    if active is None:
        raise CustodyStateError("This asset is not currently checked out.")

    now = timezone.now()
    cleaned_notes = (notes or "").strip()
    active.returned_at = max(now, active.assigned_at)
    active.return_condition = return_condition
    if cleaned_notes:
        prefix = f"{active.notes}\nReturn note: {cleaned_notes}" if active.notes else f"Return note: {cleaned_notes}"
        active.notes = prefix.strip()
    active.save(update_fields=["returned_at", "return_condition", "notes"])

    locked.condition = return_condition
    locked.status = derive_asset_status(
        condition=return_condition,
        has_qr_label=asset_has_active_qr_label(locked),
        is_checked_out=False,
    )
    locked.version = locked.version + 1
    locked.save(update_fields=["status", "condition", "version"])
    return locked, active
