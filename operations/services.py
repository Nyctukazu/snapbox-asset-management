"""Transactional scan orchestration for the operations app.

Coordinates:
- HMAC verification on scan-gated actions (check-in, check-out, verify/audit)
- Idempotency-Key claiming & replay via integrity.services
- Domain writes via assets.services and custody.services inside transaction.atomic()
- Optimistic concurrency control (OCC) 409 conflict reporting
- Hash-chained ActivityLog entries appended in the same transaction
"""

from dataclasses import dataclass

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from assets.services import (
    AssetNotFoundError,
    AssetVersionConflictError,
    resolve_asset_by_code,
    verify_asset,
)
from custody.models import Holder
from custody.services import (
    CustodyStateError,
    checkin_asset,
    checkout_asset,
    get_active_assignment,
)
from integrity.services import (
    IdempotencyConflictError,
    InvalidIdempotencyKeyError,
    claim_idempotency_key,
    log_activity,
    parse_idempotency_key,
    store_idempotency_response,
)

from .models import QRLabel
from .qr_tokens import ParsedQRPayload, parse_qr_payload, verify_qr_signature

GATED_SCAN_MODES = frozenset({"check-in", "check-out", "verify"})
BATCH_CAPABLE_MODES = frozenset({"check-in", "check-out", "verify"})
ALL_SCAN_MODES = frozenset({"view", "encode", "check-in", "check-out", "verify"})
VALID_CONDITIONS = frozenset({"good", "fair", "needs_repair", "damaged"})
VALID_ASSIGNMENT_TYPES = frozenset({"standard", "event", "long_term"})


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
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER))
    )


def can_encode_label(user) -> bool:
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
            "You need the Inventory Manager or Assignment Officer role to audit/verify assets.",
            status_code=403,
            code="permission_denied",
        )
    if mode == "encode" and not can_encode_label(user):
        raise ScanOperationError(
            "You need the Inventory Manager role to encode QR labels.",
            status_code=403,
            code="permission_denied",
        )


def _format_status(value: str | None) -> str:
    return (value or "Not set").replace("_", " ").title()


def serialize_asset_snapshot(asset, *, active_assignment=None, qr_label=None, verified_qr=False, raw_payload=""):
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
    return {
        "asset_id": asset.pk,
        "unit_number": asset.unit_number,
        "name": display_name,
        "model": asset.model or "",
        "category": asset.category.name if asset.category_id else "",
        "status": asset.status or "",
        "status_display": _format_status(asset.status),
        "condition": asset.condition or "",
        "condition_display": _format_status(asset.condition),
        "location": asset.location or "",
        "version": asset.version,
        "last_verified_at": asset.last_verified_at.isoformat() if asset.last_verified_at else None,
        "active_holder": holder_data,
        "label_code": qr_label.label_code if qr_label is not None else None,
        "verified_qr": verified_qr,
        "raw_payload": raw_payload,
        "detail_url": reverse("assets:asset_detail", args=[asset.unit_number]) if asset.unit_number else "",
    }


@dataclass
class ResolvedScan:
    parsed: ParsedQRPayload
    asset: object | None
    qr_label: QRLabel | None
    verified_qr: bool
    hmac_reason: str


def _resolve_and_verify_scan(raw_payload: str | None, *, explicit_sig: str | None = None, require_hmac: bool = False) -> ResolvedScan:
    parsed = parse_qr_payload(raw_payload, explicit_sig=explicit_sig)
    if not parsed.code:
        raise ScanOperationError(
            "Enter an asset ID or scan a QR label first.",
            status_code=400,
            code="missing_code",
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
            extra={"code": qr_label.label_code},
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

    if require_hmac and not verified_qr:
        if hmac_reason == "missing_hmac":
            msg = (
                "This action requires scanning a signed QR asset label. "
                "Manual asset IDs can only be used in View mode."
            )
        else:
            msg = (
                "Invalid QR security signature. Re-scan the physical asset label "
                "or replace the label if damaged."
            )
        raise ScanOperationError(
            msg,
            status_code=403,
            code=hmac_reason,
            extra={
                "scanned_code": parsed.code,
                "hmac_reason": hmac_reason,
                "unit_number": asset.unit_number if asset is not None else parsed.code,
            },
        )

    return ResolvedScan(
        parsed=parsed,
        asset=asset,
        qr_label=qr_label,
        verified_qr=verified_qr,
        hmac_reason=hmac_reason,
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


def resolve_scan_request(*, user, mode: str, raw_payload: str | None, explicit_sig: str | None = None) -> dict:
    """Resolve a scanned QR tag or manual ID (read-only) for single or batch review."""
    normalized_mode = normalize_scan_mode(mode)
    check_mode_permission(user, normalized_mode)

    resolved = _resolve_and_verify_scan(
        raw_payload,
        explicit_sig=explicit_sig,
        require_hmac=normalized_mode in GATED_SCAN_MODES,
    )

    if normalized_mode == "encode" and resolved.qr_label is not None and resolved.asset is None:
        return {
            "ok": True,
            "mode": normalized_mode,
            "unlinked_label": True,
            "label_code": resolved.qr_label.label_code,
            "verified_qr": resolved.verified_qr,
            "hmac_reason": resolved.hmac_reason,
            "raw_payload": resolved.parsed.raw,
            "message": f"Label {resolved.qr_label.label_code} is ready to link to an asset.",
        }

    if resolved.asset is None:
        raise ScanOperationError(
            f"No active asset found matching '{resolved.parsed.code}'.",
            status_code=404,
            code="asset_not_found",
            extra={"scanned_code": resolved.parsed.code},
        )

    snapshot = serialize_asset_snapshot(
        resolved.asset,
        qr_label=resolved.qr_label,
        verified_qr=resolved.verified_qr,
        raw_payload=resolved.parsed.raw,
    )
    return {
        "ok": True,
        "mode": normalized_mode,
        "asset": snapshot,
        "verified_qr": resolved.verified_qr,
        "hmac_reason": resolved.hmac_reason,
        "message": f"Loaded {snapshot['unit_number']} (v{snapshot['version']}).",
    }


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
        target_code = (params.get("unit_number") or params.get("target_unit_number") or "").strip()
        if resolved.qr_label is None:
            raise ScanOperationError(
                f"'{resolved.parsed.code}' is not a registered pre-printed QR label.",
                status_code=404,
                code="label_not_found",
            )
        if not target_code:
            raise ScanOperationError(
                "Provide a target asset ID to link this QR label.",
                status_code=400,
                code="missing_target_asset",
            )
        target_asset = resolve_asset_by_code(target_code)
        if target_asset is None:
            raise ScanOperationError(
                f"No active asset found matching '{target_code}'.",
                status_code=404,
                code="asset_not_found",
            )
        label_locked = QRLabel.objects.select_for_update().get(pk=resolved.qr_label.pk)
        if label_locked.revoked_at is not None:
            raise ScanOperationError(
                f"QR label {label_locked.label_code} has been revoked.",
                status_code=403,
                code="revoked_label",
            )
        if label_locked.asset_id is not None and label_locked.asset_id != target_asset.pk:
            raise ScanOperationError(
                f"QR label {label_locked.label_code} is already linked to another asset.",
                status_code=409,
                code="label_already_linked",
            )
        # Verify asset version and bump version when linking label.
        from assets.services import update_asset_state

        locked_asset = update_asset_state(
            asset_id=target_asset.pk,
            expected_version=expected_version,
        )
        now = timezone.now()
        # Revoke any previous active label on this asset before linking the new one.
        QRLabel.objects.filter(
            asset=locked_asset, revoked_at__isnull=True
        ).exclude(pk=label_locked.pk).update(revoked_at=now)
        label_locked.asset = locked_asset
        label_locked.linked_at = now
        label_locked.save(update_fields=["asset", "linked_at"])

        log_activity(
            action="label.encode",
            entity="asset",
            entity_id=locked_asset.pk,
            user=user,
            role=acting_role(user, Role.INVENTORY_MANAGER),
            details={
                "unit_number": locked_asset.unit_number,
                "label_code": label_locked.label_code,
                "scan_verified": resolved.verified_qr,
                "idempotency_key": idem_key_str,
                "version": locked_asset.version,
            },
        )
        snapshot = serialize_asset_snapshot(
            locked_asset,
            qr_label=label_locked,
            verified_qr=resolved.verified_qr,
            raw_payload=resolved.parsed.raw,
        )
        return {
            "action": "encode",
            "asset": snapshot,
            "message": f"Linked label {label_locked.label_code} to {locked_asset.unit_number}.",
        }

    if resolved.asset is None:
        raise ScanOperationError(
            f"No active asset found matching '{resolved.parsed.code}'.",
            status_code=404,
            code="asset_not_found",
            extra={"scanned_code": resolved.parsed.code},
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
                "holder_name": f"{holder.first_name} {holder.last_name}".strip(),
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
        )
        log_activity(
            action="asset.verify",
            entity="asset",
            entity_id=locked.pk,
            user=user,
            role=acting_role(user, Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER),
            details={
                "unit_number": locked.unit_number,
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
        return {
            "action": "verify",
            "asset": snapshot,
            "message": f"Verified {locked.unit_number} in place (v{locked.version}).",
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
    """Execute a single-scan mutation atomically with HMAC, idempotency, OCC, and ActivityLog.

    Returns ``(status_code, response_body, is_replay)``.
    """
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

    # Enforce HMAC gate BEFORE writing IdempotencyKey or opening mutation lock.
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
        raise ScanOperationError(
            str(exc),
            status_code=409,
            code="custody_state_conflict",
            extra={
                "unit_number": resolved.asset.unit_number if resolved.asset else resolved.parsed.code,
            },
        ) from exc
    except AssetNotFoundError as exc:
        raise ScanOperationError(str(exc), status_code=404, code="asset_not_found") from exc


def execute_batch_scan_action(
    *,
    user,
    idempotency_key_raw: str | None,
    mode: str,
    items: list[dict],
    params: dict | None = None,
) -> tuple[int, dict, bool]:
    """Execute a batch-scan mutation atomically across all queued items.

    - All items MUST pass HMAC verification before any write runs (403 otherwise).
    - If any item hits an OCC version conflict or custody state conflict, the
      entire transaction rolls back (409) and returns fresh state for conflicting
      items so the user can reload and retry cleanly.
    - Duplicate Idempotency-Key replays the stored batch response with zero
      duplicate writes or duplicate ActivityLog entries.
    """
    try:
        idem_uuid = parse_idempotency_key(idempotency_key_raw)
    except InvalidIdempotencyKeyError as exc:
        raise ScanOperationError(str(exc), status_code=400, code="invalid_idempotency_key") from exc

    normalized_mode = normalize_scan_mode(mode)
    if normalized_mode not in BATCH_CAPABLE_MODES:
        raise ScanOperationError(
            f"Batch scanning is supported for check-in, check-out, and verify (not '{normalized_mode}').",
            status_code=400,
            code="unsupported_batch_mode",
        )
    check_mode_permission(user, normalized_mode)

    if not isinstance(items, list) or not items:
        raise ScanOperationError(
            "Scan at least one asset before submitting a batch.",
            status_code=400,
            code="empty_batch",
        )

    # Pre-validate and verify HMAC for every item before opening write lock.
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
                code="asset_not_found",
                extra={"scanned_code": resolved.parsed.code, "index": idx},
            )
        if resolved.asset.pk in seen_asset_ids:
            continue  # Deduplicate identical assets within the same batch payload
        seen_asset_ids.add(resolved.asset.pk)
        prepared.append((resolved, expected_version))

    if hmac_failures:
        raise ScanOperationError(
            (
                f"{len(hmac_failures)} item(s) failed QR security verification. "
                "Remove unverified entries and scan physical QR labels."
            ),
            status_code=403,
            code="invalid_hmac",
            extra={"failed_items": hmac_failures},
        )

    # Lock in deterministic asset PK order to avoid cross-request deadlocks.
    prepared.sort(key=lambda pair: pair[0].asset.pk)

    action_name = f"scanner.batch.{normalized_mode}"
    shared_params = params or {}
    try:
        with transaction.atomic():
            idem_record, is_replay = claim_idempotency_key(
                key=idem_uuid,
                action=action_name,
                user=user,
            )
            if is_replay:
                body = dict(idem_record.response_body or {})
                body["replayed"] = True
                return idem_record.response_status or 200, body, True

            results = []
            for resolved, expected_version in prepared:
                try:
                    item_result = _apply_asset_action(
                        user=user,
                        mode=normalized_mode,
                        resolved=resolved,
                        expected_version=expected_version,
                        params=shared_params,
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
