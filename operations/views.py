import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, Prefetch, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from accounts.admin_mode import get_active_admin_session
from accounts.models import Role
from assets.models import Asset
from assets.services import (
    AssetAlreadyExistsError,
    list_categories,
    list_locations,
    resolve_asset_by_code,
    search_linkable_assets,
    sync_asset_status,
    verify_asset,
)
from custody.models import Assignment, Holder
from custody.services import (
    CustodyStateError,
    can_view_holder_contact,
    checkin_asset,
    checkout_asset,
    get_active_assignment,
)
from integrity.services import log_activity

from .forms import (
    CheckinForm,
    CheckoutForm,
    ReplaceLabelForm,
    ReportProblemForm,
    VerifyForm,
)
from .models import RepairLog
from .services import (
    ScanOperationError,
    acting_role as _acting_role,
    can_checkout_checkin,
    can_encode_label,
    can_verify_asset,
    execute_batch_scan_action,
    execute_single_scan_action,
    get_encode_options,
    remove_asset_qr_label,
    replace_asset_qr_label,
    resolve_scan_request,
)


def can_manage_label(user):
    return (
        user.is_authenticated
        and user.is_account_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER))
    )


def can_report_problem(user):
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER))
    )


def _get_asset(code):
    return get_object_or_404(
        Asset.objects.select_related("category"),
        unit_number=code,
        is_archived=False,
    )


def _parse_request_payload(request):
    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        raw_body = request.body.decode("utf-8") if request.body else "{}"
        try:
            data = json.loads(raw_body)
        except ValueError as exc:
            raise ScanOperationError(
                "Malformed JSON request body.",
                status_code=400,
                code="invalid_json",
            ) from exc
        if not isinstance(data, dict):
            raise ScanOperationError(
                "JSON payload must be an object.",
                status_code=400,
                code="invalid_json",
            )
        return data

    data = request.POST.dict()
    if "items" in data and isinstance(data["items"], str):
        try:
            data["items"] = json.loads(data["items"])
        except ValueError as exc:
            raise ScanOperationError(
                "Batch items field must be valid JSON.",
                status_code=400,
                code="invalid_json",
            ) from exc
    return data


def _wants_json(request):
    if request.headers.get("HX-Request") == "true":
        return False
    accept = (request.headers.get("Accept") or "").lower()
    content_type = (request.content_type or "").lower()
    return "application/json" in accept or "application/json" in content_type


def _scan_response(request, *, status_code, payload, template_name, is_replay=False, extra_context=None):
    if _wants_json(request):
        response = JsonResponse(payload, status=status_code)
    else:
        context = dict(payload)
        if extra_context:
            context.update(extra_context)
        response = render(request, template_name, context, status=status_code)
    if is_replay:
        response["X-Idempotent-Replay"] = "true"
    return response


def _is_admin_readonly_request(request, data=None):
    if request.headers.get("X-Admin-Readonly") == "true":
        return True
    if data and str(data.get("read_only") or "").strip().lower() in ("1", "true", "yes"):
        return True
    return get_active_admin_session(request, hydrate_from_session=False) is not None


ADMIN_READONLY_MESSAGE = "Admin mode is read-only. You can look up assets but not change them."


@login_required
@require_POST
def scanner_resolve(request):
    """Read-only QR / manual resolution returning linked, unlinked, invalid_signature, or not_found."""
    try:
        data = _parse_request_payload(request)
        read_only = _is_admin_readonly_request(request, data)
        mode = "view" if read_only else data.get("mode", "view")
        raw_payload = data.get("raw_payload") or data.get("code") or data.get("q") or ""
        explicit_sig = data.get("sig")
        input_source = (data.get("input_source") or "manual").strip().lower()
        if input_source not in ("qr", "manual"):
            input_source = "manual"
        result = resolve_scan_request(
            user=request.user,
            mode=mode,
            raw_payload=raw_payload,
            explicit_sig=explicit_sig,
            input_source=input_source,
        )
    except ScanOperationError as exc:
        return _scan_response(
            request,
            status_code=exc.status_code,
            payload=exc.to_dict(),
            template_name="operations/partials/scanner_result.html",
            extra_context={"status_level": "warning" if exc.status_code == 404 else "error"},
        )

    extra_context = {}
    if read_only:
        result["can_encode"] = False
        result["read_only"] = True
        extra_context["read_only"] = True

    if not _wants_json(request):
        if result.get("mode") == "check-out" and not result.get("custody_mismatch"):
            extra_context["holders"] = Holder.objects.all()
        if result.get("mode") in ("encode", "verify"):
            extra_context["locations"] = list_locations()
        if result.get("mode") == "encode":
            extra_context["categories"] = list_categories()
            if result.get("resolution_state") == "unlinked":
                extra_context["linkable_assets"] = search_linkable_assets()

    return _scan_response(
        request,
        status_code=200,
        payload=result,
        template_name="operations/partials/scanner_result.html",
        extra_context=extra_context,
    )


@login_required
@require_POST
def scanner_action(request):
    """Execute a single-scan write action with Idempotency-Key, HMAC gate, OCC, and ActivityLog."""
    idem_key = request.headers.get("Idempotency-Key")
    try:
        data = _parse_request_payload(request)
        if _is_admin_readonly_request(request, data):
            raise ScanOperationError(
                ADMIN_READONLY_MESSAGE,
                status_code=403,
                code="admin_readonly",
            )
        status_code, payload, is_replay = execute_single_scan_action(
            user=request.user,
            idempotency_key_raw=idem_key,
            mode=data.get("mode"),
            raw_payload=data.get("raw_payload") or data.get("code"),
            explicit_sig=data.get("sig"),
            expected_version=data.get("expected_version", data.get("version")),
            params=data,
        )
    except ScanOperationError as exc:
        return _scan_response(
            request,
            status_code=exc.status_code,
            payload=exc.to_dict(),
            template_name="operations/partials/scanner_result.html",
            extra_context={"status_level": "warning" if exc.status_code == 409 else "error"},
        )

    return _scan_response(
        request,
        status_code=status_code,
        payload=payload,
        template_name="operations/partials/scanner_result.html",
        is_replay=is_replay,
        extra_context={"completed": True},
    )


@login_required
@require_POST
def scanner_batch(request):
    """Execute an atomic batch-scan commit (encode create, check-in, check-out, verify)."""
    idem_key = request.headers.get("Idempotency-Key")
    try:
        data = _parse_request_payload(request)
        if _is_admin_readonly_request(request, data):
            raise ScanOperationError(
                ADMIN_READONLY_MESSAGE,
                status_code=403,
                code="admin_readonly",
            )
        status_code, payload, is_replay = execute_batch_scan_action(
            user=request.user,
            idempotency_key_raw=idem_key,
            mode=data.get("mode"),
            items=data.get("items"),
            params=data,
        )
    except ScanOperationError as exc:
        return _scan_response(
            request,
            status_code=exc.status_code,
            payload=exc.to_dict(),
            template_name="operations/partials/scanner_batch_review.html",
            extra_context={"show_batch": True},
        )

    return _scan_response(
        request,
        status_code=status_code,
        payload=payload,
        template_name="operations/partials/scanner_batch_review.html",
        is_replay=is_replay,
        extra_context={"show_batch": True},
    )


@login_required
@require_GET
def scanner_holders(request):
    """Return custodian options for Check-out mode inside the scanner overlay."""
    if not can_checkout_checkin(request.user):
        return JsonResponse(
            {"ok": False, "error": "permission_denied", "holders": []},
            status=403,
        )
    holders = [
        {
            "id": holder.pk,
            "name": f"{holder.first_name} {holder.last_name}".strip(),
            "ministry": holder.ministry,
        }
        for holder in Holder.objects.all()
    ]
    return JsonResponse({"ok": True, "holders": holders})


@login_required
@require_GET
def scanner_encode_options(request):
    """Return categories and searchable linkable assets for Inventory Manager encode flows."""
    try:
        data = get_encode_options(user=request.user, query=request.GET.get("q", ""))
    except ScanOperationError as exc:
        return JsonResponse(exc.to_dict(), status=exc.status_code)
    return JsonResponse(data)


@login_required
@require_http_methods(["GET", "POST"])
def asset_checkout(request, code):
    """Role-gated web fallback for checkout; logged with scan_verified=False."""
    if not can_checkout_checkin(request.user):
        raise PermissionDenied
    asset = _get_asset(code)
    cancel_url = reverse("assets:asset_detail", args=[asset.unit_number])
    form = CheckoutForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        holder = data["holder"]
        assignment_type = data["assignment_type"]
        notes = data["notes"].strip()
        try:
            with transaction.atomic():
                locked, _ = checkout_asset(
                    asset_id=asset.pk,
                    holder=holder,
                    assigned_by=request.user,
                    assignment_type=assignment_type,
                    notes=notes,
                )
                log_activity(
                    action="custody.checkout",
                    entity="asset",
                    entity_id=locked.pk,
                    user=request.user,
                    role=_acting_role(request.user, Role.ASSIGNMENT_OFFICER),
                    details={
                        "unit_number": locked.unit_number,
                        "holder_id": holder.pk,
                        "assignment_type": assignment_type,
                        "scan_verified": False,
                        "source": "web_form",
                    },
                )
        except CustodyStateError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request,
                f"Checked out {locked.unit_number} to {holder.first_name} {holder.last_name}.",
            )
            return redirect("assets:asset_detail", code=locked.unit_number)

    return render(
        request,
        "operations/checkout_form.html",
        {
            "asset": asset,
            "form": form,
            "cancel_url": cancel_url,
            "active_nav": "inventory",
            "has_holders": Holder.objects.exists(),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def asset_checkin(request, code):
    """Role-gated web fallback for check-in; logged with scan_verified=False."""
    if not can_checkout_checkin(request.user):
        raise PermissionDenied
    asset = _get_asset(code)
    active_assignment = (
        Assignment.objects.select_related("holder")
        .filter(asset=asset, returned_at__isnull=True)
        .first()
    )
    if active_assignment is None:
        messages.warning(request, "This asset is not currently checked out.")
        return redirect("assets:asset_detail", code=asset.unit_number)

    cancel_url = reverse("assets:asset_detail", args=[asset.unit_number])
    form = CheckinForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        return_condition = data["return_condition"]
        notes = data["notes"].strip()
        try:
            with transaction.atomic():
                locked, active = checkin_asset(
                    asset_id=asset.pk,
                    return_condition=return_condition,
                    notes=notes,
                )
                log_activity(
                    action="custody.checkin",
                    entity="asset",
                    entity_id=locked.pk,
                    user=request.user,
                    role=_acting_role(request.user, Role.ASSIGNMENT_OFFICER),
                    details={
                        "unit_number": locked.unit_number,
                        "holder_id": active.holder_id,
                        "return_condition": return_condition,
                        "scan_verified": False,
                        "source": "web_form",
                    },
                )
        except CustodyStateError as exc:
            messages.warning(request, str(exc))
            return redirect("assets:asset_detail", code=asset.unit_number)
        else:
            messages.success(
                request,
                f"Checked in {locked.unit_number} ({locked.get_status_display() if hasattr(locked, 'get_status_display') else locked.status.replace('_', ' ').title()}).",
            )
            return redirect("assets:asset_detail", code=locked.unit_number)

    return render(
        request,
        "operations/checkin_form.html",
        {
            "asset": asset,
            "active_assignment": active_assignment,
            "form": form,
            "cancel_url": cancel_url,
            "active_nav": "inventory",
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def asset_verify(request, code):
    """Role-gated web fallback for verify; logged with scan_verified=False."""
    if not can_verify_asset(request.user):
        raise PermissionDenied
    asset = _get_asset(code)
    cancel_url = reverse("assets:asset_detail", args=[asset.unit_number])
    form = VerifyForm(
        request.POST or None,
        initial={"location": asset.location or ""},
        locations=list_locations(),
    )

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        condition = data["condition"] or None
        location = data["location"].strip()
        notes = data["notes"].strip()
        with transaction.atomic():
            locked = verify_asset(
                asset_id=asset.pk,
                condition=condition,
                location=location or None,
            )
            log_activity(
                action="asset.verify",
                entity="asset",
                entity_id=locked.pk,
                user=request.user,
                role=_acting_role(request.user, Role.INVENTORY_MANAGER),
                details={
                    "unit_number": locked.unit_number,
                    "condition": locked.condition or "",
                    "location": locked.location or "",
                    "notes": notes,
                    "scan_verified": False,
                    "source": "web_form",
                },
            )
            messages.success(request, f"Verified {locked.unit_number} in place.")
            return redirect("assets:asset_detail", code=locked.unit_number)

    return render(
        request,
        "operations/verify_form.html",
        {
            "asset": asset,
            "form": form,
            "cancel_url": cancel_url,
            "active_nav": "inventory",
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def asset_report_problem(request, code):
    if not can_report_problem(request.user):
        raise PermissionDenied
    asset = _get_asset(code)
    cancel_url = reverse("assets:asset_detail", args=[asset.unit_number])
    form = ReportProblemForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        issue = data["issue"].strip()
        condition = data["condition"]
        with transaction.atomic():
            locked = Asset.objects.select_for_update().get(pk=asset.pk)
            RepairLog.objects.create(
                asset=locked,
                logged_by=request.user,
                issue=issue,
            )
            locked.condition = condition
            update_fields = ["condition", "status", "version"]
            locked.status = sync_asset_status(locked)
            locked.version = F("version") + 1
            locked.save(update_fields=update_fields)

            log_activity(
                action="asset.update",
                entity="asset",
                entity_id=locked.pk,
                user=request.user,
                role=_acting_role(request.user, Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER),
                details={
                    "unit_number": locked.unit_number,
                    "repair_logged": True,
                    "condition": condition,
                },
            )
            messages.success(request, f"Reported problem for {locked.unit_number}.")
            return redirect(f"{reverse('assets:asset_detail', args=[locked.unit_number])}?tab=repairs")

    return render(
        request,
        "operations/report_problem_form.html",
        {
            "asset": asset,
            "form": form,
            "cancel_url": cancel_url,
            "active_nav": "inventory",
        },
    )


@login_required
@require_POST
def asset_label_remove(request, code):
    if not can_manage_label(request.user):
        raise PermissionDenied
    asset = _get_asset(code)
    try:
        locked_asset, removed_code = remove_asset_qr_label(
            asset=asset, actor=request.user
        )
    except ScanOperationError as exc:
        messages.error(request, exc.message)
        return redirect(f"{reverse('assets:asset_detail', args=[asset.unit_number])}?tab=label")

    messages.success(
        request,
        f"Removed QR label {removed_code} from {locked_asset.name}.",
    )
    return redirect(f"{reverse('assets:asset_detail', args=[locked_asset.unit_number])}?tab=label")


@login_required
@require_http_methods(["GET", "POST"])
def asset_label_replace(request, code):
    if not can_manage_label(request.user):
        raise PermissionDenied
    asset = _get_asset(code)
    current_label = (
        asset.qr_labels.filter(revoked_at__isnull=True)
        .order_by("-linked_at")
        .first()
    )
    cancel_url = f"{reverse('assets:asset_detail', args=[asset.unit_number])}?tab=label"
    form = ReplaceLabelForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        try:
            locked_asset, linked_label, _previous_code = replace_asset_qr_label(
                asset=asset,
                raw_code=form.cleaned_data["label_code"],
                actor=request.user,
            )
        except (ScanOperationError, AssetAlreadyExistsError, ValueError) as exc:
            err_msg = exc.message if isinstance(exc, ScanOperationError) else str(exc)
            form.add_error("label_code", err_msg)
        else:
            label_display = (
                linked_label.label_code if linked_label is not None else locked_asset.unit_number
            )
            messages.success(
                request,
                f"Linked QR label {label_display} to {locked_asset.name}.",
            )
            return redirect(
                f"{reverse('assets:asset_detail', args=[locked_asset.unit_number])}?tab=label"
            )

    return render(
        request,
        "operations/replace_label_form.html",
        {
            "asset": asset,
            "current_label": current_label,
            "form": form,
            "cancel_url": cancel_url,
            "active_nav": "inventory",
        },
    )


def _serialize_field_asset(asset, *, active_assignment=None, show_contact=False):
    holder_name = ""
    holder_meta = ""
    holder_contact = ""
    if active_assignment is not None and active_assignment.holder_id:
        holder = active_assignment.holder
        holder_name = f"{holder.first_name} {holder.last_name}".strip()
        holder_meta = holder.ministry or ""
        if show_contact:
            holder_contact = " · ".join(
                p for p in (holder.contact_number, holder.email) if p
            )
    status = asset.status or "stored"
    if status == "checked_out":
        badge_tone, status_label = "warn", "Checked out"
    elif status == "available":
        badge_tone, status_label = "ok", "Available"
    elif status == "unusable":
        badge_tone, status_label = "danger", "Unusable"
    else:
        badge_tone, status_label = "muted", status.replace("_", " ").capitalize()

    return {
        "unit_number": asset.unit_number,
        "name": asset.name or asset.model or asset.unit_number,
        "model": asset.model or "",
        "location": asset.location or "",
        "condition": (asset.condition or "").replace("_", " ").title(),
        "status": status,
        "status_label": status_label,
        "badge_tone": badge_tone,
        "is_checked_out": status == "checked_out",
        "holder_name": holder_name,
        "holder_meta": holder_meta,
        "holder_contact": holder_contact,
        "detail_url": reverse("assets:asset_detail", args=[asset.unit_number]),
    }


@login_required
@require_GET
def field_lookup(request):
    """Lean HTMX manual asset ID lookup card for the mobile field companion."""
    q = (request.GET.get("q") or "").strip()
    show_contact = can_view_holder_contact(request.user)
    ctx = {
        "query": q,
        "item": None,
        "matches": [],
        "can_checkout_checkin": can_checkout_checkin(request.user),
        "can_verify": can_verify_asset(request.user),
    }
    if not q:
        return render(request, "operations/partials/field_asset_card.html", ctx)

    asset = resolve_asset_by_code(q)
    if asset is None:
        partial_qs = list(
            Asset.objects.select_related("category")
            .filter(is_archived=False)
            .filter(Q(unit_number__icontains=q) | Q(old_tag_number__icontains=q))
            .order_by("unit_number")[:5]
        )
        if len(partial_qs) == 1:
            asset = partial_qs[0]
        elif partial_qs:
            ctx["matches"] = [
                {
                    "unit_number": row.unit_number,
                    "name": row.name or row.model or row.unit_number,
                    "status_label": (row.status or "stored").replace("_", " ").title(),
                }
                for row in partial_qs
            ]

    if asset is not None:
        active_assignment = get_active_assignment(asset)
        ctx["item"] = _serialize_field_asset(
            asset,
            active_assignment=active_assignment,
            show_contact=show_contact,
        )

    return render(request, "operations/partials/field_asset_card.html", ctx)


@login_required
@require_GET
def field_custody(request):
    """Lean mobile custody status & quick view (no desktop split-pane/table payload)."""
    tab = (request.GET.get("tab") or "checked_out").strip().lower()
    if tab not in ("checked_out", "available", "attention", "all"):
        tab = "checked_out"
    q = (request.GET.get("q") or "").strip()

    base_qs = Asset.objects.filter(is_archived=False)
    checked_out_count = base_qs.filter(status="checked_out").count()
    available_count = base_qs.filter(status="available").count()
    attention_count = base_qs.filter(
        Q(status="unusable") | Q(condition__in=("damaged", "needs_repair"))
    ).count()

    qs = base_qs.select_related("category").prefetch_related(
        Prefetch(
            "assignments",
            queryset=Assignment.objects.select_related("holder").filter(
                returned_at__isnull=True
            ),
            to_attr="active_assignments",
        )
    )
    if tab == "checked_out":
        qs = qs.filter(status="checked_out")
    elif tab == "available":
        qs = qs.filter(status="available")
    elif tab == "attention":
        qs = qs.filter(
            Q(status="unusable") | Q(condition__in=("damaged", "needs_repair"))
        )

    if q:
        qs = qs.filter(
            Q(unit_number__icontains=q)
            | Q(name__icontains=q)
            | Q(model__icontains=q)
            | Q(location__icontains=q)
            | Q(
                assignments__returned_at__isnull=True,
                assignments__holder__first_name__icontains=q,
            )
            | Q(
                assignments__returned_at__isnull=True,
                assignments__holder__last_name__icontains=q,
            )
        ).distinct()

    page_size = 15
    try:
        page = max(1, int(request.GET.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    offset = (page - 1) * page_size
    page_rows = list(qs.order_by("unit_number")[offset : offset + page_size + 1])
    has_next = len(page_rows) > page_size
    page_rows = page_rows[:page_size]

    show_contact = can_view_holder_contact(request.user)
    items = []
    for asset in page_rows:
        active = asset.active_assignments[0] if asset.active_assignments else None
        items.append(
            _serialize_field_asset(
                asset,
                active_assignment=active,
                show_contact=show_contact,
            )
        )

    append_only = request.GET.get("append") == "1"
    ctx = {
        "active_nav": "field_custody",
        "tab": tab,
        "query": q,
        "items": items,
        "page": page,
        "has_next": has_next,
        "next_page": page + 1 if has_next else None,
        "append_only": append_only,
        "checked_out_count": checked_out_count,
        "available_count": available_count,
        "attention_count": attention_count,
        "can_checkout_checkin": can_checkout_checkin(request.user),
        "can_verify": can_verify_asset(request.user),
    }
    if (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Target") != "sb-page-content"
        and request.headers.get("HX-History-Restore-Request") != "true"
    ):
        return render(request, "operations/partials/field_custody_list.html", ctx)
    return render(request, "operations/field_custody.html", ctx)
