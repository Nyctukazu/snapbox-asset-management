from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.models import Role
from assets.models import Asset
from custody.models import Assignment, Holder
from integrity.services import log_activity

from .forms import CheckinForm, CheckoutForm, ReportProblemForm, VerifyForm
from .models import RepairLog


def can_checkout_checkin(user):
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.ASSIGNMENT_OFFICER))
    )


def can_verify_asset(user):
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER))
    )


def can_report_problem(user):
    return can_verify_asset(user)


def _acting_role(user, *preferred_names):
    roles = user._role_cache()
    by_name = {role.name: role for role in roles}
    for name in preferred_names:
        if name in by_name:
            return by_name[name]
    if Role.SUPER_ADMIN in by_name:
        return by_name[Role.SUPER_ADMIN]
    return roles[0] if roles else None


def _get_asset(code):
    return get_object_or_404(
        Asset.objects.select_related("category"),
        unit_number=code,
        is_archived=False,
    )


@login_required
@require_http_methods(["GET", "POST"])
def asset_checkout(request, code):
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
        with transaction.atomic():
            locked = Asset.objects.select_for_update().get(pk=asset.pk)
            if Assignment.objects.filter(asset=locked, returned_at__isnull=True).exists():
                form.add_error(None, "This asset is already checked out.")
            else:
                Assignment.objects.create(
                    asset=locked,
                    holder=holder,
                    assigned_by=request.user,
                    assignment_type=assignment_type,
                    notes=notes,
                )
                locked.status = "checked_out"
                locked.version = F("version") + 1
                locked.save(update_fields=["status", "version"])
                log_activity(
                    action="custody.checkout",
                    entity="asset",
                    entity_id=locked.pk,
                    user=request.user,
                    role=_acting_role(request.user, Role.ASSIGNMENT_OFFICER),
                    details={
                        "unit_number": locked.unit_number,
                        "holder_id": holder.pk,
                        "holder_name": f"{holder.first_name} {holder.last_name}".strip(),
                        "assignment_type": assignment_type,
                    },
                )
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
        with transaction.atomic():
            locked = Asset.objects.select_for_update().get(pk=asset.pk)
            active = (
                Assignment.objects.select_for_update()
                .select_related("holder")
                .filter(asset=locked, returned_at__isnull=True)
                .first()
            )
            if active is None:
                messages.warning(request, "This asset is not currently checked out.")
                return redirect("assets:asset_detail", code=locked.unit_number)

            now = timezone.now()
            active.returned_at = max(now, active.assigned_at)
            active.return_condition = return_condition
            if notes:
                active.notes = f"{active.notes}\nReturn note: {notes}".strip() if active.notes else f"Return note: {notes}"
            active.save(update_fields=["returned_at", "return_condition", "notes"])

            locked.condition = return_condition
            locked.status = "unusable" if return_condition == "damaged" else "available"
            locked.version = F("version") + 1
            locked.save(update_fields=["status", "condition", "version"])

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
                },
            )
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
    if not can_verify_asset(request.user):
        raise PermissionDenied
    asset = _get_asset(code)
    cancel_url = reverse("assets:asset_detail", args=[asset.unit_number])
    form = VerifyForm(
        request.POST or None,
        initial={"location": asset.location or ""},
    )

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        condition = data["condition"]
        location = data["location"].strip()
        notes = data["notes"].strip()
        with transaction.atomic():
            locked = Asset.objects.select_for_update().get(pk=asset.pk)
            locked.last_verified_at = timezone.now()
            update_fields = ["last_verified_at", "version"]
            if condition:
                locked.condition = condition
                update_fields.append("condition")
            if location:
                locked.location = location
                update_fields.append("location")
            locked.version = F("version") + 1
            locked.save(update_fields=update_fields)

            log_activity(
                action="asset.verify",
                entity="asset",
                entity_id=locked.pk,
                user=request.user,
                role=_acting_role(request.user, Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER),
                details={
                    "unit_number": locked.unit_number,
                    "condition": locked.condition or "",
                    "location": locked.location or "",
                    "notes": notes,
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
            update_fields = ["condition", "version"]
            if condition == "damaged" and locked.status != "checked_out":
                locked.status = "unusable"
                update_fields.append("status")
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
