"""Transactional scan orchestration for all 5 scanner modes in `operations`.

Coordinates:
- Constant-time HMAC verification via ``integrity.services``
- Resolution states: ``linked`` | ``unlinked`` | ``invalid_signature`` | ``not_found``
- Strict server-side RBAC:
  - ``view``: all authenticated roles (read-only)
  - ``encode``: Inventory Manager (and Super Admin)
  - ``check-in`` / ``check-out``: Assignment Officer (and Super Admin), HMAC required
  - ``verify``: Inventory Manager (and Super Admin), HMAC required
- Smart custody mismatch prompts (check-in <-> check-out one-tap switch)
- Idempotency-Key claiming & replay via ``integrity.services``
- Domain writes via ``assets.services`` and ``custody.services`` inside ``transaction.atomic()``
- Optimistic concurrency control (OCC) 409 conflict reporting
- Hash-chained ``ActivityLog`` entries appended in the same transaction
"""

from dataclasses import dataclass

from django.db import transaction
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.models import Role
from assets.models import validate_unit_number
from assets.services import (
    AssetAlreadyExistsError,
    AssetNotFoundError,
    AssetVersionConflictError,
    LabelValidationError,
    create_asset_for_label,
    edit_asset_details,
    link_label_to_asset,
    list_categories,
    list_locations,
    parse_label_code,
    resolve_asset_by_code,
    search_linkable_assets,
    unlink_label_from_asset,
    verify_asset,
)
from custody.models import Holder
from custody.services import (
    CustodyStateError,
    checkin_asset,
    checkout_asset,
    get_active_assignment,
    has_active_assignment,
)
from integrity.services import (
    IdempotencyConflictError,
    InvalidIdempotencyKeyError,
    claim_idempotency_key,
    log_activity,
    parse_idempotency_key,
    store_idempotency_response,
)

from .models import LabelBatch, QRLabel
from .qr_tokens import ParsedQRPayload, parse_qr_payload, verify_qr_signature

GATED_SCAN_MODES = frozenset({"encode", "check-in", "check-out", "verify"})
BATCH_CAPABLE_MODES = frozenset({"encode", "check-in", "check-out", "verify"})
ALL_SCAN_MODES = frozenset({"view", "encode", "check-in", "check-out", "verify"})
VALID_CONDITIONS = frozenset({"good", "fair", "needs_repair", "damaged"})
NON_CUSTODY_STATUSES = frozenset({"available", "stored", "unusable"})
VALID_STATUSES = frozenset({"available", "checked_out", "stored", "unusable"})
VALID_ASSIGNMENT_TYPES = frozenset({"standard", "event", "long_term"})
VALID_AUDIT_STATUSES = frozenset({"pass", "fail"})
MAX_BATCH_ITEMS = 50


class ScanOperationError(Exception):
    """Structured error mapped cleanly to HTTP status + JSON/HTMX partial."""

    def __init__(self, message, *, status_code=400, code="bad_request", extra=None):
        self.message = message
        self.status_code = status_code
        self.code = code
        self.extra = extra or {}
        super().__init__(message)

    def to_dict(self):
        payload = {
            "ok": False,
            "error": self.code,
            "message": self.message,
        }
        payload.update(self.extra)
        return payload


class _BatchAbort(Exception):
    """Internal sentinel used to roll back a batch transaction on conflict."""

    def __init__(self, error: ScanOperationError):
        self.error = error
        super().__init__(error.message)


def normalize_scan_mode(raw_mode: str | None) -> str:
    mode = (raw_mode or "view").strip().lower().replace("_", "-")
    if mode == "audit":
        return "verify"
    if mode not in ALL_SCAN_MODES:
        raise ScanOperationError(
            f"Unsupported scanner mode '{raw_mode}'.",
            status_code=400,
            code="invalid_mode",
        )
    return mode


def can_checkout_checkin(user) -> bool:
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.ASSIGNMENT_OFFICER))
    )


def can_verify_asset(user) -> bool:
    """Audit/verify in scanner is restricted to Inventory Manager (and Super Admin)."""
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER))
    )


def can_encode_label(user) -> bool:
    """Encode (create/link/edit) is restricted to Inventory Manager (and Super Admin)."""
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER))
    )


def acting_role(user, *preferred_names):
    roles = user._role_cache()
    by_name = {role.name: role for role in roles}
    for name in preferred_names:
        if name in by_name:
            return by_name[name]
    if Role.SUPER_ADMIN in by_name:
        return by_name[Role.SUPER_ADMIN]
    return roles[0] if roles else None


def check_mode_permission(user, mode: str) -> None:
    if mode == "view":
        return
    if mode in ("check-in", "check-out") and not can_checkout_checkin(user):
        raise ScanOperationError(
            "You need the Assignment Officer role to check assets in or out.",
            status_code=403,
            code="permission_denied",
        )
    if mode == "verify" and not can_verify_asset(user):
        raise ScanOperationError(
            "You need the Inventory Manager role to audit or verify assets.",
            status_code=403,
            code="permission_denied",
        )
    if mode == "encode" and not can_encode_label(user):
        raise ScanOperationError(
            "You need the Inventory Manager role to encode or edit assets via QR.",
            status_code=403,
            code="permission_denied",
        )


def allowed_actions_for_user(user, *, is_linked: bool, is_checked_out: bool) -> list[str]:
    actions = []
    if is_linked:
        actions.append("view")
    if can_encode_label(user):
        actions.append("encode")
    if is_linked and can_checkout_checkin(user):
        actions.append("check-in" if is_checked_out else "check-out")
    if is_linked and can_verify_asset(user):
        actions.append("verify")
    return actions


def _format_status(value: str | None) -> str:
    return (value or "Not set").replace("_", " ").title()


def _is_official_label_code(code: str) -> bool:
    try:
        parse_label_code(code)
        return True
    except LabelValidationError:
        return False


def serialize_asset_snapshot(
    asset,
    *,
    active_assignment=None,
    qr_label=None,
    verified_qr=False,
    raw_payload="",
):
    if active_assignment is None:
        active_assignment = get_active_assignment(asset)
    holder_data = None
    if active_assignment is not None:
        holder = active_assignment.holder
        holder_data = {
            "id": holder.pk,
            "name": f"{holder.first_name} {holder.last_name}".strip(),
            "ministry": holder.ministry,
        }
    display_name = asset.name
    if not display_name or display_name == "Untitled Asset":
        display_name = asset.model or display_name
    detail_url = ""
    if asset.unit_number:
        try:
            detail_url = reverse("assets:asset_detail", args=[asset.unit_number])
        except NoReverseMatch:
            detail_url = ""
    return {
        "asset_id": asset.pk,
        "unit_number": asset.unit_number,
        "name": display_name,
        "model": asset.model or "",
        "category": asset.category.name if asset.category_id else "",
        "category_id": asset.category_id,
        "serial_number": asset.serial_number or "",
        "status": asset.status or "",
        "status_display": _format_status(asset.status),
        "condition": asset.condition or "",
        "condition_display": _format_status(asset.condition),
        "location": asset.location or "",
        "version": asset.version,
        "last_verified_at": asset.last_verified_at.isoformat() if asset.last_verified_at else None,
        "active_holder": holder_data,
        "is_checked_out": holder_data is not None,
        "label_code": qr_label.label_code if qr_label is not None else None,
        "verified_qr": verified_qr,
        "raw_payload": raw_payload,
        "detail_url": detail_url,
    }


@dataclass
class ResolvedScan:
    parsed: ParsedQRPayload
    asset: object | None
    qr_label: QRLabel | None
    verified_qr: bool
    hmac_reason: str
    is_official_blank: bool


def _resolve_and_verify_scan(
    raw_payload: str | None,
    *,
    explicit_sig: str | None = None,
    require_hmac: bool = False,
    reject_invalid_supplied_hmac: bool = True,
    input_source: str = "manual",
) -> ResolvedScan:
    raw_text = (raw_payload or "").strip()
    parsed = parse_qr_payload(raw_text, explicit_sig=explicit_sig)
    if not parsed.code:
        if input_source == "qr" and raw_text:
            preview = raw_text[:48] + ("..." if len(raw_text) > 48 else "")
            raise ScanOperationError(
                "QR code not accepted. This is not a valid SnapBox asset QR label.",
                status_code=422,
                code="unrecognized_qr",
                extra={
                    "resolution_state": "invalid_qr",
                    "scanned_code": preview,
                },
            )
        raise ScanOperationError(
            "Enter an asset ID or scan a QR label first.",
            status_code=400,
            code="missing_code",
            extra={"resolution_state": "not_found"},
        )

    qr_label = (
        QRLabel.objects.select_related("asset__category")
        .filter(label_code__iexact=parsed.code)
        .first()
    )

    if qr_label is not None and qr_label.revoked_at is not None:
        raise ScanOperationError(
            f"QR label {qr_label.label_code} has been revoked and cannot be used.",
            status_code=403,
            code="revoked_label",
            extra={
                "resolution_state": "invalid_signature",
                "code": qr_label.label_code,
            },
        )

    if qr_label is not None and qr_label.asset_id and qr_label.asset.is_archived:
        raise ScanOperationError(
            f"Asset {qr_label.asset.unit_number} has been archived.",
            status_code=410,
            code="asset_archived",
            extra={
                "resolution_state": "not_found",
                "code": qr_label.label_code,
                "unit_number": qr_label.asset.unit_number,
            },
        )

    asset = None
    expected_identifiers = [parsed.code]
    if qr_label is not None:
        expected_identifiers = [qr_label.label_code]
        if qr_label.asset_id and not qr_label.asset.is_archived:
            asset = qr_label.asset
    else:
        asset = resolve_asset_by_code(parsed.code)
        if asset is not None and asset.unit_number:
            expected_identifiers = [asset.unit_number]

    verified_qr, hmac_reason = verify_qr_signature(
        parsed, expected_identifiers=expected_identifiers
    )

    # Reject invalid/tampered signatures whenever HMAC is required OR whenever a signature was supplied.
    if not verified_qr and (require_hmac or (reject_invalid_supplied_hmac and parsed.signature)):
        if input_source == "qr" and asset is None and qr_label is None and not parsed.signature and not _is_official_label_code(parsed.code):
            preview = raw_text[:48] + ("..." if len(raw_text) > 48 else "")
            raise ScanOperationError(
                "QR code not accepted. This is not a valid SnapBox asset QR label.",
                status_code=422,
                code="unrecognized_qr",
                extra={
                    "resolution_state": "invalid_qr",
                    "scanned_code": preview,
                },
            )
        if hmac_reason == "missing_hmac":
            msg = (
                "QR code not accepted. This action requires scanning an official signed "
                "SnapBox QR label (manual IDs only work in View mode)."
            )
        else:
            msg = (
                "QR code not accepted: invalid security signature. Re-scan the physical "
                "SnapBox label or reprint a replacement label if damaged."
            )
        raise ScanOperationError(
            msg,
            status_code=403,
            code=hmac_reason,
            extra={
                "resolution_state": "invalid_signature",
                "scanned_code": parsed.code,
                "hmac_reason": hmac_reason,
                "unit_number": asset.unit_number if asset is not None else parsed.code,
            },
        )

    is_official_blank = (
        asset is None
        and (
            qr_label is not None
            or (verified_qr and _is_official_label_code(parsed.code))
        )
    )

    return ResolvedScan(
        parsed=parsed,
        asset=asset,
        qr_label=qr_label,
        verified_qr=verified_qr,
        hmac_reason=hmac_reason,
        is_official_blank=is_official_blank,
    )


def _parse_expected_version(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ScanOperationError(
            "expected_version must be a positive integer.",
            status_code=400,
            code="invalid_version",
        ) from exc
    if parsed < 1:
        raise ScanOperationError(
            "expected_version must be a positive integer.",
            status_code=400,
            code="invalid_version",
        )
    return parsed


def _conflict_error_from_occ(exc: AssetVersionConflictError) -> ScanOperationError:
    fresh = serialize_asset_snapshot(exc.asset)
    return ScanOperationError(
        (
            f"Version conflict on {exc.asset.unit_number}: expected v{exc.expected_version}, "
            f"but the current record is v{exc.current_version}. Reload the latest state and retry."
        ),
        status_code=409,
        code="version_conflict",
        extra={
            "unit_number": exc.asset.unit_number,
            "expected_version": exc.expected_version,
            "current_version": exc.current_version,
            "asset": fresh,
        },
    )


def _ensure_and_link_qr_label(
    *,
    qr_label: QRLabel | None,
    label_code: str,
    asset,
    actor,
) -> QRLabel | None:
    code = (qr_label.label_code if qr_label is not None else label_code or "").strip().upper()
    if not code or len(code) > 15:
        return None
    label_locked = (
        QRLabel.objects.select_for_update()
        .filter(label_code__iexact=code)
        .first()
    )
    now = timezone.now()
    if label_locked is not None:
        if label_locked.revoked_at is not None:
            raise ScanOperationError(
                f"QR label {label_locked.label_code} has been revoked.",
                status_code=403,
                code="revoked_label",
                extra={"resolution_state": "invalid_signature"},
            )
        if label_locked.asset_id is not None and label_locked.asset_id != asset.pk:
            raise ScanOperationError(
                f"QR label {label_locked.label_code} is already linked to another asset.",
                status_code=409,
                code="label_already_linked",
            )
        QRLabel.objects.filter(asset=asset, revoked_at__isnull=True).exclude(
            pk=label_locked.pk
        ).update(revoked_at=now)
        label_locked.asset = asset
        label_locked.linked_at = now
        label_locked.save(update_fields=["asset", "linked_at"])
        return label_locked

    QRLabel.objects.filter(asset=asset, revoked_at__isnull=True).update(revoked_at=now)
    batch = LabelBatch.objects.create(created_by=actor, first_code=code, last_code=code)
    return QRLabel.objects.create(
        label_code=code,
        batch=batch,
        asset=asset,
        linked_at=now,
    )


def remove_asset_qr_label(*, asset, actor):
    """Revoke the active QR label on an asset and move the asset to an internal AUTO-* ID."""
    check_mode_permission(actor, "encode")
    now = timezone.now()
    with transaction.atomic():
        if has_active_assignment(asset.pk, lock=True):
            raise ScanOperationError(
                "Cannot remove QR label while this asset is checked out. Check it in first.",
                status_code=409,
                code="custody_state_conflict",
            )
        active_label = (
            QRLabel.objects.select_for_update()
            .filter(asset=asset, revoked_at__isnull=True)
            .order_by("-linked_at")
            .first()
        )
        fallback_code = None
        if active_label is None:
            candidate = (asset.unit_number or "").strip().upper()
            if (
                candidate
                and len(candidate) <= 15
                and _is_official_label_code(candidate)
                and not QRLabel.objects.filter(
                    label_code__iexact=candidate, revoked_at__isnull=False
                ).exists()
            ):
                fallback_code = candidate

        if active_label is None and fallback_code is None:
            raise ScanOperationError(
                "No active QR label is linked to this asset.",
                status_code=400,
                code="no_active_label",
            )

        if active_label is not None:
            active_label.revoked_at = now
            active_label.save(update_fields=["revoked_at"])
            removed_code = active_label.label_code
        else:
            existing_fallback = (
                QRLabel.objects.select_for_update()
                .filter(label_code__iexact=fallback_code)
                .first()
            )
            if existing_fallback is not None:
                existing_fallback.asset = asset
                existing_fallback.linked_at = (
                    existing_fallback.linked_at or asset.created_at or now
                )
                existing_fallback.revoked_at = now
                existing_fallback.save(update_fields=["asset", "linked_at", "revoked_at"])
                removed_code = existing_fallback.label_code
            else:
                batch = LabelBatch.objects.create(
                    created_by=actor, first_code=fallback_code, last_code=fallback_code
                )
                QRLabel.objects.create(
                    label_code=fallback_code,
                    batch=batch,
                    asset=asset,
                    linked_at=asset.created_at or now,
                    revoked_at=now,
                )
                removed_code = fallback_code

        locked_asset, previous_code = unlink_label_from_asset(asset_id=asset.pk)
        log_activity(
            action="label.revoke",
            entity="asset",
            entity_id=locked_asset.pk,
            user=actor,
            role=acting_role(actor, Role.INVENTORY_MANAGER),
            details={
                "label_code": removed_code,
                "previous_unit_number": previous_code,
                "new_unit_number": locked_asset.unit_number,
                "source": "web_form",
            },
        )
        return locked_asset, removed_code


def replace_asset_qr_label(*, asset, raw_code: str, actor):
    """Replace an asset's QR label with a new code (revoking any previously active label)."""
    check_mode_permission(actor, "encode")
    parsed = parse_qr_payload(raw_code)
    new_code = (parsed.code or "").strip().upper()
    if not new_code:
        raise ScanOperationError(
            "Enter a QR label code or scan a valid SnapBox label.",
            status_code=400,
            code="missing_code",
        )
    if parsed.signature:
        verified_qr, hmac_reason = verify_qr_signature(
            parsed, expected_identifiers=[new_code]
        )
        if not verified_qr:
            raise ScanOperationError(
                "Invalid QR security signature. Check the label payload and try again.",
                status_code=403,
                code=hmac_reason or "invalid_hmac",
            )
    if len(new_code) > 15:
        raise ScanOperationError(
            "QR label code must be 15 characters or fewer.",
            status_code=400,
            code="invalid_code",
        )
    if new_code.startswith("AUTO-"):
        raise ScanOperationError(
            "Internal AUTO-* IDs cannot be used as QR label codes.",
            status_code=400,
            code="invalid_code",
        )
    try:
        validate_unit_number(new_code)
    except Exception as exc:
        msg = exc.messages[0] if hasattr(exc, "messages") else str(exc)
        raise ScanOperationError(msg, status_code=400, code="invalid_code") from exc

    with transaction.atomic():
        existing_label = (
            QRLabel.objects.select_for_update()
            .filter(label_code__iexact=new_code)
            .first()
        )
        if existing_label is not None:
            if existing_label.revoked_at is not None:
                raise ScanOperationError(
                    f"QR label {new_code} has been revoked and cannot be reused.",
                    status_code=403,
                    code="revoked_label",
                )
            if existing_label.asset_id is not None and existing_label.asset_id != asset.pk:
                raise ScanOperationError(
                    f"QR label {new_code} is already linked to another asset.",
                    status_code=409,
                    code="label_already_linked",
                )

        try:
            locked_asset, previous_code = link_label_to_asset(
                asset_id=asset.pk,
                label_code=new_code,
            )
        except AssetAlreadyExistsError as exc:
            raise ScanOperationError(str(exc), status_code=409, code="label_already_linked") from exc
        except ValueError as exc:
            raise ScanOperationError(str(exc), status_code=400, code="validation_error") from exc

        linked_label = _ensure_and_link_qr_label(
            qr_label=existing_label,
            label_code=new_code,
            asset=locked_asset,
            actor=actor,
        )
        prev_upper = (previous_code or "").strip().upper()
        if (
            prev_upper
            and prev_upper != new_code
            and len(prev_upper) <= 15
            and _is_official_label_code(prev_upper)
        ):
            now = timezone.now()
            prev_label = (
                QRLabel.objects.select_for_update()
                .filter(label_code__iexact=prev_upper)
                .first()
            )
            if prev_label is None:
                prev_batch = LabelBatch.objects.create(
                    created_by=actor, first_code=prev_upper, last_code=prev_upper
                )
                QRLabel.objects.create(
                    label_code=prev_upper,
                    batch=prev_batch,
                    asset=locked_asset,
                    linked_at=locked_asset.created_at or now,
                    revoked_at=now,
                )
            elif prev_label.revoked_at is None and prev_label.asset_id in (None, locked_asset.pk):
                prev_label.asset = locked_asset
                prev_label.linked_at = prev_label.linked_at or locked_asset.created_at or now
                prev_label.revoked_at = now
                prev_label.save(update_fields=["asset", "linked_at", "revoked_at"])
        log_activity(
            action="label.replace",
            entity="asset",
            entity_id=locked_asset.pk,
            user=actor,
            role=acting_role(actor, Role.INVENTORY_MANAGER),
            details={
                "label_code": new_code,
                "previous_unit_number": previous_code,
                "unit_number": locked_asset.unit_number,
                "source": "web_form",
            },
        )
        return locked_asset, linked_label, previous_code


def resolve_scan_request(
    *,
    user,
    mode: str,
    raw_payload: str | None,
    explicit_sig: str | None = None,
    input_source: str = "manual",
) -> dict:
    """Resolve a scanned QR tag or manual ID into explicit state:
    ``linked`` | ``unlinked`` | ``invalid_signature`` (403) | ``invalid_qr`` (422) | ``not_found`` (404).
    """
    normalized_mode = normalize_scan_mode(mode)
    check_mode_permission(user, normalized_mode)

    resolved = _resolve_and_verify_scan(
        raw_payload,
        explicit_sig=explicit_sig,
        require_hmac=normalized_mode in GATED_SCAN_MODES,
        input_source=input_source,
    )

    # 1. Unlinked official SnapBox blank label
    if resolved.is_official_blank:
        label_code = (
            resolved.qr_label.label_code
            if resolved.qr_label is not None
            else resolved.parsed.code.strip().upper()
        )
        allowed = allowed_actions_for_user(user, is_linked=False, is_checked_out=False)
        if normalized_mode == "view":
            msg = f"Label {label_code} is not linked to any asset yet."
        elif normalized_mode == "encode":
            msg = f"Label {label_code} is unlinked. Create a new asset or link it to an existing one."
        else:
            msg = f"Label {label_code} is not linked to any asset yet. Encode it before running {normalized_mode.replace('-', ' ')}."
        return {
            "ok": True,
            "mode": normalized_mode,
            "resolution_state": "unlinked",
            "unlinked_label": True,
            "label_code": label_code,
            "label_kind": resolved.parsed.label_kind or "batch",
            "verified_qr": resolved.verified_qr,
            "hmac_reason": resolved.hmac_reason,
            "raw_payload": resolved.parsed.raw,
            "allowed_actions": allowed,
            "can_encode": can_encode_label(user),
            "message": msg,
        }

    # 2. Unknown code (not linked & not an official signed blank label)
    if resolved.asset is None:
        if input_source == "qr" and not resolved.verified_qr:
            raw_preview = (raw_payload or "").strip()
            preview = raw_preview[:48] + ("..." if len(raw_preview) > 48 else "")
            raise ScanOperationError(
                "QR code not accepted. This is not a valid SnapBox asset QR label.",
                status_code=422,
                code="unrecognized_qr",
                extra={
                    "resolution_state": "invalid_qr",
                    "scanned_code": preview,
                },
            )
        raise ScanOperationError(
            f"No active asset found matching '{resolved.parsed.code}'.",
            status_code=404,
            code="not_found",
            extra={
                "resolution_state": "not_found",
                "scanned_code": resolved.parsed.code,
            },
        )

    # 3. Linked asset
    snapshot = serialize_asset_snapshot(
        resolved.asset,
        qr_label=resolved.qr_label,
        verified_qr=resolved.verified_qr,
        raw_payload=resolved.parsed.raw,
    )
    is_checked_out = snapshot["is_checked_out"]
    allowed = allowed_actions_for_user(user, is_linked=True, is_checked_out=is_checked_out)

    custody_mismatch = None
    suggested_mode = None
    mismatch_message = ""
    if normalized_mode == "check-in" and not is_checked_out:
        custody_mismatch = "not_checked_out"
        suggested_mode = "check-out"
        mismatch_message = (
            f"{snapshot['unit_number']} is not currently checked out to anyone. "
            "Switch to Check out mode to assign it."
        )
    elif normalized_mode == "check-out" and is_checked_out:
        holder = snapshot["active_holder"]
        holder_desc = holder["name"]
        if holder.get("ministry"):
            holder_desc = f"{holder_desc} ({holder['ministry']})"
        custody_mismatch = "already_checked_out"
        suggested_mode = "check-in"
        mismatch_message = (
            f"{snapshot['unit_number']} is already checked out to {holder_desc}. "
            "Switch to Check in mode to record its return."
        )

    return {
        "ok": True,
        "mode": normalized_mode,
        "resolution_state": "linked",
        "asset": snapshot,
        "label_kind": resolved.parsed.label_kind,
        "verified_qr": resolved.verified_qr,
        "hmac_reason": resolved.hmac_reason,
        "allowed_actions": allowed,
        "custody_mismatch": custody_mismatch,
        "suggested_mode": suggested_mode,
        "mismatch_message": mismatch_message,
        "message": mismatch_message or f"Loaded {snapshot['unit_number']} (v{snapshot['version']}).",
    }


def _apply_encode_action(
    *,
    user,
    resolved: ResolvedScan,
    expected_version: int | None,
    params: dict,
    idem_key_str: str,
) -> dict:
    encode_op = (params.get("encode_op") or "").strip().lower()
    if not encode_op:
        if resolved.asset is not None:
            encode_op = "edit"
        elif params.get("target_asset_id") or params.get("target_unit_number") or params.get("unit_number"):
            encode_op = "link"
        else:
            encode_op = "create"

    label_code = (
        resolved.qr_label.label_code
        if resolved.qr_label is not None
        else resolved.parsed.code.strip().upper()
    )

    if encode_op == "create":
        if resolved.asset is not None:
            raise ScanOperationError(
                f"Label {label_code} is already linked to {resolved.asset.unit_number}.",
                status_code=409,
                code="label_already_linked",
            )
        if not resolved.is_official_blank:
            raise ScanOperationError(
                "Creating an asset via Encode requires scanning a valid SnapBox QR label.",
                status_code=403,
                code="invalid_hmac",
                extra={"resolution_state": "invalid_signature"},
            )
        create_condition = (params.get("condition") or "good").strip()
        if create_condition not in VALID_CONDITIONS:
            raise ScanOperationError(
                f"Invalid condition '{create_condition}'.",
                status_code=400,
                code="invalid_condition",
            )
        create_status = (params.get("status") or "available").strip()
        if create_status not in NON_CUSTODY_STATUSES:
            raise ScanOperationError(
                "New assets cannot be created with 'checked_out' status. Use Check out instead.",
                status_code=400,
                code="invalid_status",
            )
        try:
            asset = create_asset_for_label(
                unit_number=label_code,
                name=params.get("name", ""),
                category_id=params.get("category_id"),
                model=params.get("model", ""),
                location=params.get("location", ""),
                condition=create_condition,
                serial_number=params.get("serial_number", ""),
                status=create_status,
            )
        except AssetAlreadyExistsError as exc:
            raise ScanOperationError(str(exc), status_code=409, code="label_already_linked") from exc
        except ValueError as exc:
            raise ScanOperationError(str(exc), status_code=400, code="validation_error") from exc

        linked_label = _ensure_and_link_qr_label(
            qr_label=resolved.qr_label,
            label_code=label_code,
            asset=asset,
            actor=user,
        )
        log_activity(
            action="asset.register",
            entity="asset",
            entity_id=asset.pk,
            user=user,
            role=acting_role(user, Role.INVENTORY_MANAGER),
            details={
                "unit_number": asset.unit_number,
                "name": asset.name,
                "model": asset.model or "",
                "category": asset.category.name if asset.category_id else "",
                "label_code": label_code,
                "scan_verified": resolved.verified_qr,
                "idempotency_key": idem_key_str,
                "version": asset.version,
            },
        )
        snapshot = serialize_asset_snapshot(
            asset,
            qr_label=linked_label,
            verified_qr=resolved.verified_qr,
            raw_payload=resolved.parsed.raw,
        )
        return {
            "action": "encode.create",
            "asset": snapshot,
            "message": f"Created and linked {asset.unit_number} ({asset.name}).",
        }

    if encode_op == "link":
        if resolved.asset is not None:
            raise ScanOperationError(
                f"Label {label_code} is already linked to {resolved.asset.unit_number}.",
                status_code=409,
                code="label_already_linked",
            )
        if not resolved.is_official_blank:
            raise ScanOperationError(
                "Linking requires scanning a valid SnapBox QR label.",
                status_code=403,
                code="invalid_hmac",
                extra={"resolution_state": "invalid_signature"},
            )
        target_asset_id = params.get("target_asset_id")
        target_code = (params.get("target_unit_number") or params.get("unit_number") or "").strip()
        if target_asset_id:
            try:
                asset_pk = int(target_asset_id)
            except (TypeError, ValueError) as exc:
                raise ScanOperationError(
                    "Invalid target asset selection.",
                    status_code=400,
                    code="invalid_target_asset",
                ) from exc
        elif target_code:
            target = resolve_asset_by_code(target_code)
            if target is None:
                raise ScanOperationError(
                    f"No active asset found matching '{target_code}'.",
                    status_code=404,
                    code="not_found",
                )
            asset_pk = target.pk
        else:
            raise ScanOperationError(
                "Select an existing asset to link this QR label to.",
                status_code=400,
                code="missing_target_asset",
            )

        try:
            locked_asset, previous_code = link_label_to_asset(
                asset_id=asset_pk,
                label_code=label_code,
                expected_version=expected_version,
            )
        except AssetAlreadyExistsError as exc:
            raise ScanOperationError(str(exc), status_code=409, code="label_already_linked") from exc
        except ValueError as exc:
            raise ScanOperationError(str(exc), status_code=400, code="validation_error") from exc

        linked_label = _ensure_and_link_qr_label(
            qr_label=resolved.qr_label,
            label_code=label_code,
            asset=locked_asset,
            actor=user,
        )
        log_activity(
            action="label.encode",
            entity="asset",
            entity_id=locked_asset.pk,
            user=user,
            role=acting_role(user, Role.INVENTORY_MANAGER),
            details={
                "unit_number": locked_asset.unit_number,
                "previous_unit_number": previous_code,
                "label_code": label_code,
                "scan_verified": resolved.verified_qr,
                "idempotency_key": idem_key_str,
                "version": locked_asset.version,
            },
        )
        snapshot = serialize_asset_snapshot(
            locked_asset,
            qr_label=linked_label,
            verified_qr=resolved.verified_qr,
            raw_payload=resolved.parsed.raw,
        )
        return {
            "action": "encode.link",
            "asset": snapshot,
            "message": f"Linked label {label_code} to {locked_asset.name} (v{locked_asset.version}).",
        }

    if encode_op == "edit":
        if resolved.asset is None:
            raise ScanOperationError(
                f"Label {label_code} is not linked to an asset yet.",
                status_code=404,
                code="not_found",
            )
        condition = (params.get("condition") or "").strip() or None
        if condition is not None and condition not in VALID_CONDITIONS:
            raise ScanOperationError(f"Invalid condition '{condition}'.", status_code=400, code="invalid_condition")
        status = (params.get("status") or "").strip() or None
        if status is not None:
            if status == "checked_out" or status not in NON_CUSTODY_STATUSES:
                raise ScanOperationError(
                    "Status cannot be set to checked out via Encode edit. Use Check out instead.",
                    status_code=400,
                    code="invalid_status",
                )
            if has_active_assignment(resolved.asset.pk, lock=True):
                raise ScanOperationError(
                    "Cannot change status of a checked-out asset via Encode edit. Check it in first.",
                    status_code=409,
                    code="custody_state_conflict",
                )

        try:
            locked_asset = edit_asset_details(
                asset_id=resolved.asset.pk,
                expected_version=expected_version,
                name=params.get("name"),
                model=params.get("model"),
                category_id=params.get("category_id"),
                location=params.get("location"),
                condition=condition,
                serial_number=params.get("serial_number"),
                status=status,
            )
        except ValueError as exc:
            raise ScanOperationError(str(exc), status_code=400, code="validation_error") from exc

        log_activity(
            action="asset.update",
            entity="asset",
            entity_id=locked_asset.pk,
            user=user,
            role=acting_role(user, Role.INVENTORY_MANAGER),
            details={
                "unit_number": locked_asset.unit_number,
                "name": locked_asset.name,
                "location": locked_asset.location or "",
                "condition": locked_asset.condition or "",
                "scan_verified": resolved.verified_qr,
                "idempotency_key": idem_key_str,
                "version": locked_asset.version,
            },
        )
        snapshot = serialize_asset_snapshot(
            locked_asset,
            qr_label=resolved.qr_label,
            verified_qr=resolved.verified_qr,
            raw_payload=resolved.parsed.raw,
        )
        return {
            "action": "encode.edit",
            "asset": snapshot,
            "message": f"Updated {locked_asset.unit_number} (v{locked_asset.version}).",
        }

    raise ScanOperationError(
        f"Unsupported encode operation '{encode_op}'.",
        status_code=400,
        code="invalid_encode_op",
    )


def _apply_asset_action(
    *,
    user,
    mode: str,
    resolved: ResolvedScan,
    expected_version: int | None,
    params: dict,
    idem_key_str: str,
) -> dict:
    """Execute one domain write + ActivityLog append inside an open transaction.atomic()."""
    if mode == "encode":
        return _apply_encode_action(
            user=user,
            resolved=resolved,
            expected_version=expected_version,
            params=params,
            idem_key_str=idem_key_str,
        )

    if resolved.asset is None:
        raise ScanOperationError(
            f"No active asset found matching '{resolved.parsed.code}'.",
            status_code=404,
            code="not_found",
            extra={"resolution_state": "not_found", "scanned_code": resolved.parsed.code},
        )

    if mode == "check-out":
        holder_id = params.get("holder_id")
        if not holder_id:
            raise ScanOperationError(
                "Select a custodian before checking out an asset.",
                status_code=400,
                code="missing_holder",
            )
        try:
            holder = Holder.objects.get(pk=int(holder_id))
        except (ValueError, TypeError, Holder.DoesNotExist) as exc:
            raise ScanOperationError(
                "Selected custodian was not found.",
                status_code=404,
                code="holder_not_found",
            ) from exc

        assignment_type = (params.get("assignment_type") or "standard").strip()
        if assignment_type not in VALID_ASSIGNMENT_TYPES:
            raise ScanOperationError(
                f"Invalid assignment type '{assignment_type}'.",
                status_code=400,
                code="invalid_assignment_type",
            )
        notes = (params.get("notes") or "").strip()

        locked, assignment = checkout_asset(
            asset_id=resolved.asset.pk,
            holder=holder,
            assigned_by=user,
            assignment_type=assignment_type,
            notes=notes,
            expected_version=expected_version,
        )
        log_activity(
            action="custody.checkout",
            entity="asset",
            entity_id=locked.pk,
            user=user,
            role=acting_role(user, Role.ASSIGNMENT_OFFICER),
            details={
                "unit_number": locked.unit_number,
                "holder_id": holder.pk,
                "assignment_type": assignment_type,
                "scan_verified": True,
                "idempotency_key": idem_key_str,
                "version": locked.version,
            },
        )
        snapshot = serialize_asset_snapshot(
            locked,
            active_assignment=assignment,
            qr_label=resolved.qr_label,
            verified_qr=True,
            raw_payload=resolved.parsed.raw,
        )
        return {
            "action": "check-out",
            "asset": snapshot,
            "message": f"Checked out {locked.unit_number} to {holder.first_name} {holder.last_name}.",
        }

    if mode == "check-in":
        return_condition = (params.get("return_condition") or "good").strip()
        if return_condition not in VALID_CONDITIONS:
            raise ScanOperationError(
                f"Invalid return condition '{return_condition}'.",
                status_code=400,
                code="invalid_condition",
            )
        notes = (params.get("notes") or "").strip()

        locked, active = checkin_asset(
            asset_id=resolved.asset.pk,
            return_condition=return_condition,
            notes=notes,
            expected_version=expected_version,
        )
        log_activity(
            action="custody.checkin",
            entity="asset",
            entity_id=locked.pk,
            user=user,
            role=acting_role(user, Role.ASSIGNMENT_OFFICER),
            details={
                "unit_number": locked.unit_number,
                "holder_id": active.holder_id,
                "return_condition": return_condition,
                "scan_verified": True,
                "idempotency_key": idem_key_str,
                "version": locked.version,
            },
        )
        snapshot = serialize_asset_snapshot(
            locked,
            active_assignment=None,
            qr_label=resolved.qr_label,
            verified_qr=True,
            raw_payload=resolved.parsed.raw,
        )
        return {
            "action": "check-in",
            "asset": snapshot,
            "message": f"Checked in {locked.unit_number} ({snapshot['status_display']}).",
        }

    if mode == "verify":
        audit_status = (params.get("audit_status") or "pass").strip().lower()
        if audit_status not in VALID_AUDIT_STATUSES:
            raise ScanOperationError(
                f"Invalid audit status '{audit_status}'. Expected 'pass' or 'fail'.",
                status_code=400,
                code="invalid_audit_status",
            )
        condition = (params.get("condition") or "").strip() or None
        if condition is not None and condition not in VALID_CONDITIONS:
            raise ScanOperationError(
                f"Invalid condition '{condition}'.",
                status_code=400,
                code="invalid_condition",
            )
        location = params.get("location")
        notes = (params.get("notes") or "").strip()

        locked = verify_asset(
            asset_id=resolved.asset.pk,
            expected_version=expected_version,
            condition=condition,
            location=location,
            audit_status=audit_status,
        )
        log_activity(
            action="asset.verify",
            entity="asset",
            entity_id=locked.pk,
            user=user,
            role=acting_role(user, Role.INVENTORY_MANAGER),
            details={
                "unit_number": locked.unit_number,
                "audit_status": audit_status,
                "condition": locked.condition or "",
                "location": locked.location or "",
                "notes": notes,
                "scan_verified": True,
                "idempotency_key": idem_key_str,
                "version": locked.version,
            },
        )
        snapshot = serialize_asset_snapshot(
            locked,
            qr_label=resolved.qr_label,
            verified_qr=True,
            raw_payload=resolved.parsed.raw,
        )
        outcome_label = "PASSED" if audit_status == "pass" else "FAILED"
        return {
            "action": "verify",
            "audit_status": audit_status,
            "asset": snapshot,
            "message": f"Audit {outcome_label} for {locked.unit_number} (v{locked.version}).",
        }

    raise ScanOperationError(
        f"Mode '{mode}' does not support mutations.",
        status_code=400,
        code="unsupported_action",
    )


def execute_single_scan_action(
    *,
    user,
    idempotency_key_raw: str | None,
    mode: str,
    raw_payload: str | None,
    explicit_sig: str | None = None,
    expected_version=None,
    params: dict | None = None,
) -> tuple[int, dict, bool]:
    """Execute a single-scan mutation atomically with HMAC, idempotency, OCC, and ActivityLog."""
    try:
        idem_uuid = parse_idempotency_key(idempotency_key_raw)
    except InvalidIdempotencyKeyError as exc:
        raise ScanOperationError(str(exc), status_code=400, code="invalid_idempotency_key") from exc

    normalized_mode = normalize_scan_mode(mode)
    if normalized_mode == "view":
        raise ScanOperationError(
            "Use the resolve endpoint for read-only View lookups.",
            status_code=400,
            code="read_only_mode",
        )
    check_mode_permission(user, normalized_mode)

    parsed_version = _parse_expected_version(expected_version)

    resolved = _resolve_and_verify_scan(
        raw_payload,
        explicit_sig=explicit_sig,
        require_hmac=normalized_mode in GATED_SCAN_MODES,
    )

    action_name = f"scanner.single.{normalized_mode}"
    try:
        with transaction.atomic():
            idem_record, is_replay = claim_idempotency_key(
                key=idem_uuid,
                action=action_name,
                user=user,
                request_payload={
                    "mode": normalized_mode,
                    "code": resolved.parsed.code.strip().upper(),
                    "expected_version": parsed_version,
                    "params": params or {},
                },
            )
            if is_replay:
                body = dict(idem_record.response_body or {})
                body["replayed"] = True
                return idem_record.response_status or 200, body, True

            result = _apply_asset_action(
                user=user,
                mode=normalized_mode,
                resolved=resolved,
                expected_version=parsed_version,
                params=params or {},
                idem_key_str=str(idem_uuid),
            )
            response_body = {
                "ok": True,
                "mode": normalized_mode,
                "replayed": False,
                "idempotency_key": str(idem_uuid),
                **result,
            }
            store_idempotency_response(idem_record, status_code=200, body=response_body)
            return 200, response_body, False
    except IdempotencyConflictError as exc:
        raise ScanOperationError(str(exc), status_code=409, code="idempotency_conflict") from exc
    except AssetVersionConflictError as exc:
        raise _conflict_error_from_occ(exc) from exc
    except CustodyStateError as exc:
        extra = {
            "unit_number": resolved.asset.unit_number if resolved.asset else resolved.parsed.code,
        }
        if normalized_mode == "check-out" and resolved.asset is not None:
            active = get_active_assignment(resolved.asset)
            if active is not None:
                extra["custody_mismatch"] = "already_checked_out"
                extra["suggested_mode"] = "check-in"
                extra["active_holder"] = {
                    "id": active.holder_id,
                    "name": f"{active.holder.first_name} {active.holder.last_name}".strip(),
                    "ministry": active.holder.ministry,
                }
        elif normalized_mode == "check-in":
            extra["custody_mismatch"] = "not_checked_out"
            extra["suggested_mode"] = "check-out"
        raise ScanOperationError(
            str(exc),
            status_code=409,
            code="custody_state_conflict",
            extra=extra,
        ) from exc
    except AssetNotFoundError as exc:
        raise ScanOperationError(str(exc), status_code=404, code="not_found") from exc


def execute_batch_scan_action(
    *,
    user,
    idempotency_key_raw: str | None,
    mode: str,
    items: list[dict],
    params: dict | None = None,
) -> tuple[int, dict, bool]:
    """Execute an atomic batch commit for ``encode`` (similar-asset creation),
    ``check-in``, ``check-out``, or ``verify``.
    """
    try:
        idem_uuid = parse_idempotency_key(idempotency_key_raw)
    except InvalidIdempotencyKeyError as exc:
        raise ScanOperationError(str(exc), status_code=400, code="invalid_idempotency_key") from exc

    normalized_mode = normalize_scan_mode(mode)
    if normalized_mode not in BATCH_CAPABLE_MODES:
        raise ScanOperationError(
            f"Batch scanning is supported for encode, check-in, check-out, and verify (not '{normalized_mode}').",
            status_code=400,
            code="unsupported_batch_mode",
        )
    check_mode_permission(user, normalized_mode)

    if not isinstance(items, list) or not items:
        raise ScanOperationError(
            "Scan at least one asset or label before submitting a batch.",
            status_code=400,
            code="empty_batch",
        )
    if len(items) > MAX_BATCH_ITEMS:
        raise ScanOperationError(
            f"A batch can contain at most {MAX_BATCH_ITEMS} items.",
            status_code=400,
            code="batch_too_large",
            extra={"max_batch_items": MAX_BATCH_ITEMS},
        )

    shared_params = dict(params or {})

    # Special batch mode: Encode -> create multiple similar assets from queued unlinked QR labels
    if normalized_mode == "encode":
        prepared_encode: list[ResolvedScan] = []
        hmac_failures = []
        already_linked = []
        seen_codes = set()
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise ScanOperationError(
                    f"Batch item #{idx + 1} must be an object.",
                    status_code=400,
                    code="invalid_batch_item",
                )
            raw_payload = item.get("raw_payload") or item.get("code") or ""
            explicit_sig = item.get("sig")
            try:
                resolved = _resolve_and_verify_scan(
                    raw_payload,
                    explicit_sig=explicit_sig,
                    require_hmac=True,
                )
            except ScanOperationError as exc:
                if exc.status_code == 403:
                    hmac_failures.append(
                        {
                            "index": idx,
                            "code": exc.extra.get("scanned_code") or raw_payload,
                            "error": exc.code,
                            "message": exc.message,
                        }
                    )
                    continue
                raise

            if resolved.asset is not None:
                already_linked.append(
                    {
                        "unit_number": resolved.asset.unit_number,
                        "error": "label_already_linked",
                        "message": f"{resolved.asset.unit_number} is already linked to an active asset.",
                    }
                )
                continue
            if not resolved.is_official_blank:
                hmac_failures.append(
                    {
                        "index": idx,
                        "code": resolved.parsed.code,
                        "error": "invalid_label_code",
                        "message": f"'{resolved.parsed.code}' is not a valid SnapBox label code.",
                    }
                )
                continue
            code_key = resolved.parsed.code.strip().upper()
            if code_key in seen_codes:
                continue
            seen_codes.add(code_key)
            prepared_encode.append(resolved)

        if hmac_failures:
            raise ScanOperationError(
                f"{len(hmac_failures)} label(s) failed QR security verification.",
                status_code=403,
                code="invalid_hmac",
                extra={"resolution_state": "invalid_signature", "failed_items": hmac_failures},
            )

        action_name = "scanner.batch.encode"
        try:
            with transaction.atomic():
                idem_record, is_replay = claim_idempotency_key(
                    key=idem_uuid,
                    action=action_name,
                    user=user,
                    request_payload={
                        "mode": "encode",
                        "codes": sorted(
                            seen_codes
                            | {c["unit_number"].strip().upper() for c in already_linked}
                        ),
                        "shared_params": shared_params,
                    },
                )
                if is_replay:
                    body = dict(idem_record.response_body or {})
                    body["replayed"] = True
                    return idem_record.response_status or 200, body, True

                if already_linked:
                    raise _BatchAbort(
                        ScanOperationError(
                            f"{len(already_linked)} scanned label(s) are already linked to existing assets.",
                            status_code=409,
                            code="label_already_linked",
                            extra={"conflicts": already_linked},
                        )
                    )

                created_results = []
                encode_params = {**shared_params, "encode_op": "create", "serial_number": ""}
                for resolved in prepared_encode:
                    item_result = _apply_encode_action(
                        user=user,
                        resolved=resolved,
                        expected_version=None,
                        params=encode_params,
                        idem_key_str=str(idem_uuid),
                    )
                    created_results.append(item_result)

                response_body = {
                    "ok": True,
                    "mode": "encode",
                    "replayed": False,
                    "idempotency_key": str(idem_uuid),
                    "processed_count": len(created_results),
                    "items": created_results,
                    "message": f"Created and linked {len(created_results)} asset(s) from unlinked QR labels.",
                }
                store_idempotency_response(idem_record, status_code=200, body=response_body)
                return 200, response_body, False
        except _BatchAbort as abort:
            raise abort.error from abort
        except IdempotencyConflictError as exc:
            raise ScanOperationError(str(exc), status_code=409, code="idempotency_conflict") from exc

    # Existing linked-asset batch modes: check-in, check-out, verify
    prepared = []
    hmac_failures = []
    seen_asset_ids = set()
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ScanOperationError(
                f"Batch item #{idx + 1} must be an object.",
                status_code=400,
                code="invalid_batch_item",
            )
        raw_payload = item.get("raw_payload") or item.get("code") or ""
        explicit_sig = item.get("sig")
        expected_version = _parse_expected_version(
            item.get("expected_version", item.get("version"))
        )
        try:
            resolved = _resolve_and_verify_scan(
                raw_payload,
                explicit_sig=explicit_sig,
                require_hmac=True,
            )
        except ScanOperationError as exc:
            if exc.status_code == 403:
                hmac_failures.append(
                    {
                        "index": idx,
                        "code": exc.extra.get("scanned_code") or raw_payload,
                        "error": exc.code,
                        "message": exc.message,
                    }
                )
                continue
            raise

        if resolved.asset is None:
            raise ScanOperationError(
                f"No active asset found matching '{resolved.parsed.code}'.",
                status_code=404,
                code="not_found",
                extra={"resolution_state": "not_found", "scanned_code": resolved.parsed.code, "index": idx},
            )
        if resolved.asset.pk in seen_asset_ids:
            continue
        seen_asset_ids.add(resolved.asset.pk)
        prepared.append((resolved, expected_version, item))

    if hmac_failures:
        raise ScanOperationError(
            (
                f"{len(hmac_failures)} item(s) failed QR security verification. "
                "Remove unverified entries and scan physical QR labels."
            ),
            status_code=403,
            code="invalid_hmac",
            extra={"resolution_state": "invalid_signature", "failed_items": hmac_failures},
        )

    prepared.sort(key=lambda triple: triple[0].asset.pk)

    action_name = f"scanner.batch.{normalized_mode}"
    try:
        with transaction.atomic():
            idem_record, is_replay = claim_idempotency_key(
                key=idem_uuid,
                action=action_name,
                user=user,
                request_payload={
                    "mode": normalized_mode,
                    "items": [
                        {
                            "asset_id": r.asset.pk,
                            "expected_version": ver,
                            "overrides": overrides,
                        }
                        for r, ver, overrides in prepared
                    ],
                    "shared_params": shared_params,
                },
            )
            if is_replay:
                body = dict(idem_record.response_body or {})
                body["replayed"] = True
                return idem_record.response_status or 200, body, True

            results = []
            for resolved, expected_version, item_overrides in prepared:
                item_params = {**shared_params}
                for key in ("audit_status", "condition", "location", "notes"):
                    if item_overrides.get(key) not in (None, ""):
                        item_params[key] = item_overrides[key]
                try:
                    item_result = _apply_asset_action(
                        user=user,
                        mode=normalized_mode,
                        resolved=resolved,
                        expected_version=expected_version,
                        params=item_params,
                        idem_key_str=str(idem_uuid),
                    )
                except AssetVersionConflictError as exc:
                    conflict_err = _conflict_error_from_occ(exc)
                    conflict_err.extra["conflicts"] = [
                        {
                            "unit_number": exc.asset.unit_number,
                            "expected_version": exc.expected_version,
                            "current_version": exc.current_version,
                            "asset": conflict_err.extra["asset"],
                        }
                    ]
                    raise _BatchAbort(conflict_err) from exc
                except AssetNotFoundError as exc:
                    raise _BatchAbort(
                        ScanOperationError(
                            str(exc),
                            status_code=404,
                            code="not_found",
                            extra={"unit_number": resolved.asset.unit_number},
                        )
                    ) from exc
                except CustodyStateError as exc:
                    raise _BatchAbort(
                        ScanOperationError(
                            f"{resolved.asset.unit_number}: {exc}",
                            status_code=409,
                            code="custody_state_conflict",
                            extra={
                                "unit_number": resolved.asset.unit_number,
                                "conflicts": [
                                    {
                                        "unit_number": resolved.asset.unit_number,
                                        "error": "custody_state_conflict",
                                        "message": str(exc),
                                    }
                                ],
                            },
                        )
                    ) from exc
                results.append(item_result)

            response_body = {
                "ok": True,
                "mode": normalized_mode,
                "replayed": False,
                "idempotency_key": str(idem_uuid),
                "processed_count": len(results),
                "items": results,
                "message": f"Completed {normalized_mode.replace('-', ' ')} for {len(results)} asset(s).",
            }
            store_idempotency_response(idem_record, status_code=200, body=response_body)
            return 200, response_body, False
    except _BatchAbort as abort:
        raise abort.error from abort
    except IdempotencyConflictError as exc:
        raise ScanOperationError(str(exc), status_code=409, code="idempotency_conflict") from exc


def get_encode_options(*, user, query: str = "") -> dict:
    """Return categories, locations, and linkable assets for Inventory Manager encode/verify flows."""
    check_mode_permission(user, "encode")
    return {
        "ok": True,
        "categories": list_categories(),
        "locations": list_locations(),
        "assets": search_linkable_assets(query=query),
    }
