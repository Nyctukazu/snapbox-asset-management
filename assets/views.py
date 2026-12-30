from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.views.decorators.http import require_POST, require_http_methods
from django.db.models import F, Prefetch, Q
from django.utils import timezone
from accounts.models import Role
from integrity.services import log_activity
from .models import Category
from .forms import CONDITIONS, AssetCreateForm, AssetEditForm, CategoryCreateForm
from .label_display import label_context
from .repair_display import repair_context
from .activity_display import activity_context
from pathlib import Path
from urllib.parse import quote, urlencode
from uuid import uuid4
import mimetypes
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, get_object_or_404
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
import csv
import io
import json
from .services import (
    UNUSABLE_CONDITIONS,
    AssetLifecycleError,
    CategoryAlreadyExistsError,
    CategoryInUseError,
    CategoryNotFoundError,
    CategoryValidationError,
    LocationAlreadyExistsError,
    LocationNotFoundError,
    LocationValidationError,
    archive_asset,
    asset_has_active_qr_label,
    asset_has_footprint,
    create_category,
    create_location,
    delete_category,
    delete_location,
    derive_asset_status,
    is_official_qr_code,
    list_categories_with_counts,
    list_locations,
    list_locations_with_counts,
    permanently_delete_asset,
    restore_archived_asset,
    sync_asset_status,
    update_category,
    update_location,
)
from django.urls import NoReverseMatch, reverse
from django.views.decorators.http import require_safe
from .models import Asset
from custody.models import Assignment
from custody.views import sample_mode, sample_records, SAMPLE_ASSETS

FILTERS = [
    ('all', 'All'),
    ('available', 'Available'),
    ('checked_out', 'Checked Out'),
    ('stored', 'Stored'),
    ('unusable', 'Unusable'),
    ('archived', 'Archived'),
]
SORTS = [
    ("name_asc", "Name A–Z"),
    ("name_desc", "Name Z–A"),
    ("recent", "Recently added"),
    ("oldest", "Oldest first"),
    ("code_asc", "Asset ID A–Z"),
    ("code_desc", "Asset ID Z–A"),
]
PAGE_SIZE = 7
MAX_PAGE = 50
MAX_SEARCH_TERMS = 5
SAMPLE_DESKTOP_PHOTOS = {
    "Camera": "assets/images/sample-equipment.png",
    "Projector": "assets/images/sample-equipment.png",
    "Tripod": "assets/images/sample-equipment.png",
    "Microphone": "assets/images/sample-equipment.png",
    "Laptop": "assets/images/sample-qr-phone.png",
}

def label(value):
    return (value or 'Not set').replace('_', ' ').title()

def person(holder):
    return dict(pk=holder.pk, name=f'{holder.first_name} {holder.last_name}', initials=(holder.first_name[:1]+holder.last_name[:1]).upper(), ministry=holder.ministry)

def present(code, name, category, status, condition=None, current=None, past=None, **extra):
    try:
        detail_url = reverse('assets:asset_detail', args=[code])
    except NoReverseMatch:
        detail_url = reverse('assets:inventory')
    return dict(code=code, name=name, category=category, status=status or '', condition=condition or '', get_status_display=label(status), get_condition_display=label(condition), get_absolute_url=detail_url, current=current, past=past or [], custodian_name=current['holder']['name'] if current else '', **extra)

def base_samples(request):
    for holder in sample_records(request):
        pk = holder['pk']
        for i in range(holder['asset_count']):
            name, category = SAMPLE_ASSETS[i % len(SAMPLE_ASSETS)]
            yield present(
                f'DEMO-{pk:02d}-{i+1:02d}',
                name,
                category,
                'checked_out',
                current={'holder':holder},
                desktop_photo_url=SAMPLE_DESKTOP_PHOTOS.get(name),
            )
        yield present(
            f'DEMO-{pk:02d}-R01',
            'Projector',
            'Media Equipment',
            'available',
            past=[{'holder':holder}],
            desktop_photo_url=SAMPLE_DESKTOP_PHOTOS['Projector'],
        )

def samples(request):
    edits = request.session.get("asset_sample_edits", {})
    rows = list(base_samples(request))
    for row in request.session.get("asset_sample_additions", []):
        rows.append(present(
            row["code"], row["name"], row["category"], row["status"],
            row.get("condition"), location=row.get("location", ""),
            serial_number=row.get("serial_number", ""),
            old_tag_number=row.get("old_tag_number", ""),
            warranty_expiry=row.get("warranty_expiry"),
            metadata=row.get("metadata") or {},
            created_at=row.get("created_at", 0),
        ))
    for asset in rows:
        asset.update(edits.get(asset["code"], {}))
        asset["get_condition_display"] = label(asset.get("condition"))
        yield asset

def can_edit_asset(request):
    user = request.user
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (sample_mode() or user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER))
    )


def _inventory_acting_role(user):
    roles = user._role_cache()
    by_name = {role.name: role for role in roles}
    return by_name.get(Role.INVENTORY_MANAGER) or by_name.get(Role.SUPER_ADMIN)

def real_asset(asset):
    current, past = None, []
    assignments = getattr(asset, "prefetched_assignments", None)
    if assignments is None:
        assignments = asset.assignments.select_related("holder", "assigned_by").order_by("-assigned_at", "-pk")
    for a in assignments:
        row = dict(holder=person(a.holder), assigned_at=a.assigned_at, returned_at=a.returned_at, condition=a.return_condition, assigned_by=(a.assigned_by.full_name or "Staff"))
        if a.returned_at is None:
            current = row
        else:
            past.append(row)
    name = asset.name
    if not name or name == "Untitled Asset":
        name = asset.model or name
    photo_url = None
    if asset.photo and asset.unit_number:
        try:
            version = quote(Path(asset.photo.name).name)
            photo_url = f"{reverse('assets:asset_photo', args=[asset.unit_number])}?v={version}"
        except NoReverseMatch:
            photo_url = None
    return present(
        asset.unit_number,
        name,
        asset.category.name,
        asset.status,
        asset.condition,
        current,
        past,
        model=asset.model,
        photo_url=photo_url,
        location=asset.location,
        last_verified_at=asset.last_verified_at,
        serial_number=asset.serial_number,
        old_tag_number=asset.old_tag_number,
        warranty_expiry=asset.warranty_expiry,
        metadata=asset.metadata or {},
        created_at=asset.created_at,
    )


def generate_asset_code(request, demo):
    existing_codes = (
        {asset["code"].casefold() for asset in samples(request)}
        if demo
        else {
            code.casefold()
            for code in Asset.objects.exclude(unit_number__isnull=True)
            .values_list("unit_number", flat=True)
            if code
        }
    )
    while True:
        code = f"AUTO-{uuid4().hex[:10].upper()}"
        if code.casefold() not in existing_codes:
            return code

@login_required
@require_safe
def inventory(request):
    status = request.GET.get('status','all')
    if status not in dict(FILTERS): status = 'all'
    query = request.GET.get("q", "").strip()[:100]
    sort = request.GET.get("sort", "name_asc")
    if sort not in dict(SORTS):
        sort = "name_asc"
    condition = request.GET.get("condition", "")
    valid_conditions = {value for value, _ in CONDITIONS if value}
    if condition not in valid_conditions | {"unset"}:
        condition = ""
    category_choices = (
        [(name, name) for name in sorted({category for _, category in SAMPLE_ASSETS})]
        if sample_mode()
        else [(str(pk), name) for pk, name in Category.objects.values_list("pk", "name")]
    )
    category = request.GET.get("category", "")
    if category not in {value for value, _ in category_choices}:
        category = ""
    try: page = min(MAX_PAGE, max(1, int(request.GET.get('page',1))))
    except (ValueError, TypeError): page = 1
    demo = sample_mode()
    if demo:
        rows = [a for a in samples(request) if status == 'all' or a['status'] == status]
        if query:
            terms = list(dict.fromkeys(query.casefold().split()))[:MAX_SEARCH_TERMS]
            rows = [
                asset for asset in rows
                if all(term in " ".join(str(asset.get(key, "")) for key in (
                    "name", "code", "category", "location", "custodian_name",
                )).casefold() for term in terms)
            ]
        if category:
            rows = [asset for asset in rows if asset["category"] == category]
        if condition == "unset":
            rows = [asset for asset in rows if not asset.get("condition")]
        elif condition:
            rows = [asset for asset in rows if asset.get("condition") == condition]
        sort_keys = {
            "name_asc": lambda asset: (asset["name"].casefold(), asset["code"].casefold()),
            "name_desc": lambda asset: (asset["name"].casefold(), asset["code"].casefold()),
            "recent": lambda asset: (asset.get("created_at", 0), asset["code"].casefold()),
            "oldest": lambda asset: (asset.get("created_at", 0), asset["code"].casefold()),
            "code_asc": lambda asset: asset["code"].casefold(),
            "code_desc": lambda asset: asset["code"].casefold(),
        }
        rows.sort(key=sort_keys[sort], reverse=sort in {"name_desc", "code_desc", "recent"})
        total = len(rows)
        rows = rows[:page*PAGE_SIZE]
    else:
        assignments_prefetch = Prefetch(
            "assignments",
            queryset=Assignment.objects.select_related("holder", "assigned_by").order_by("-assigned_at", "-pk"),
            to_attr="prefetched_assignments",
        )
        qs = (
            Asset.objects.filter(is_archived=(status == 'archived'))
            .select_related("category")
            .prefetch_related(assignments_prefetch)
        )
        if status not in ('all', 'archived'):
            qs = qs.filter(status=status)
        if category:
            qs = qs.filter(category_id=category)
        if condition == "unset":
            qs = qs.filter(Q(condition__isnull=True) | Q(condition=""))
        elif condition:
            qs = qs.filter(condition=condition)
        if query:
            terms = list(dict.fromkeys(query.split()))[:MAX_SEARCH_TERMS]
            for term in terms:
                qs = qs.filter(
                    Q(unit_number__icontains=term)
                    | Q(name__icontains=term)
                    | Q(model__icontains=term)
                    | Q(category__name__icontains=term)
                    | Q(location__icontains=term)
                    | Q(assignments__returned_at__isnull=True, assignments__holder__first_name__icontains=term)
                    | Q(assignments__returned_at__isnull=True, assignments__holder__last_name__icontains=term)
                )
            qs = qs.distinct()
        ordering = {
            "name_asc": ("name", "model", "unit_number"),
            "name_desc": ("-name", "-model", "-unit_number"),
            "recent": ("-created_at", "-pk"),
            "oldest": ("created_at", "pk"),
            "code_asc": ("unit_number",),
            "code_desc": ("-unit_number",),
        }
        qs = qs.order_by(*ordering[sort])
        total = qs.count()
        db_assets = list(qs[:page*PAGE_SIZE])
        db_assets_by_code = {a.unit_number: a for a in db_assets}
        rows = [real_asset(a) for a in db_assets]
    selected_code = request.GET.get("selected", "")
    selected_asset = next(
        (asset for asset in rows if asset["code"] == selected_code),
        rows[0] if rows else None,
    )
    user_can_add = can_edit_asset(request)
    selected_db_asset = (
        db_assets_by_code.get(selected_asset["code"])
        if (not demo and selected_asset is not None)
        else None
    )
    selected_is_archived = bool(selected_db_asset and selected_db_asset.is_archived)
    selected_can_edit = user_can_add and not selected_is_archived
    selected_is_real = selected_db_asset is not None
    selected_is_checked_out = bool(selected_asset and selected_asset.get("current") is not None)
    selected_has_custody_role = (
        selected_is_real
        and not selected_is_archived
        and request.user.is_account_active
        and not request.user.is_viewer_only
        and (request.user.is_superadmin or request.user.has_role(Role.ASSIGNMENT_OFFICER))
    )
    selected_is_unusable = bool(
        selected_is_real
        and (
            (selected_db_asset.condition or "").strip().lower() in UNUSABLE_CONDITIONS
            or selected_db_asset.status == "unusable"
        )
    )
    selected_can_checkout_checkin = selected_has_custody_role and (
        selected_is_checked_out
        or (
            asset_has_active_qr_label(selected_db_asset)
            and not selected_is_unusable
            and selected_db_asset.status == "available"
        )
    )
    selected_can_verify = (
        selected_is_real
        and not selected_is_archived
        and request.user.is_account_active
        and not request.user.is_viewer_only
        and (request.user.is_superadmin or request.user.has_role(Role.INVENTORY_MANAGER))
    )
    selected_can_report_problem = (
        selected_is_real
        and not selected_is_archived
        and request.user.is_active
        and not request.user.is_viewer_only
        and (
            request.user.is_superadmin
            or request.user.has_role(Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER)
        )
    )
    filter_values = {
        "status": status, "q": query, "sort": sort,
        "category": category, "condition": condition,
    }
    filter_links = [
        {
            "slug": slug,
            "label": filter_label,
            "url": "?" + urlencode({**filter_values, "status": slug}),
        }
        for slug, filter_label in FILTERS
    ]
    filter_query = urlencode(filter_values)
    ctx = dict(
        active_nav='inventory', filters=FILTERS, filter_links=filter_links,
        status=status, query=query, sort=sort, sorts=SORTS, page=page,
        category=category, category_choices=category_choices,
        condition=condition,
        condition_choices=[("", "All conditions"), ("unset", "Not set")]
        + [(value, text) for value, text in CONDITIONS if value],
        assets=rows, total=total, shown=len(rows),
        selected_asset=selected_asset,
        selected_can_edit=selected_can_edit,
        selected_can_checkout_checkin=selected_can_checkout_checkin,
        selected_can_verify=selected_can_verify,
        selected_can_report_problem=selected_can_report_problem,
        filter_query=filter_query,
        can_add=user_can_add,
        next_page=page + 1 if len(rows) < total and page < MAX_PAGE else None,
    )
    partial = request.headers.get('HX-Request') and not request.headers.get('HX-History-Restore-Request')
    return render(request, 'assets/partials/list.html' if partial else 'assets/inventory.html', ctx)


@login_required
@require_http_methods(["GET", "POST"])
def asset_create(request):
    if not can_edit_asset(request):
        raise PermissionDenied

    demo = sample_mode()
    categories = (
        [(name, name) for name in sorted({category for _, category in SAMPLE_ASSETS})]
        if demo
        else [(str(pk), name) for pk, name in Category.objects.values_list("pk", "name")]
    )
    locations = (
        sorted({asset["location"] for asset in samples(request) if asset.get("location")})
        if demo
        else list_locations()
    )
    is_category_post = (
        request.method == "POST" and request.POST.get("add_category") == "1"
    )
    category_form = CategoryCreateForm(request.POST if is_category_post else None)
    if is_category_post and category_form.is_valid():
        with transaction.atomic():
            category = category_form.save()
            log_activity(
                action="category.create",
                entity="category",
                entity_id=category.pk,
                user=request.user,
                role=_inventory_acting_role(request.user),
                details={"name": category.name},
            )
        return redirect(
            f"{reverse('assets:asset_create')}?{urlencode({'category': category.pk})}"
        )

    initial = {}
    selected_category = request.GET.get("category", "")
    if selected_category in {value for value, _ in categories}:
        initial["category"] = selected_category
    form = AssetCreateForm(
        request.POST if request.method == "POST" and not is_category_post else None,
        request.FILES if request.method == "POST" and not is_category_post else None,
        categories=categories,
        locations=locations,
        initial=initial,
    )
    if request.method == "POST" and not is_category_post and form.is_valid():
        data = form.cleaned_data
        code = data["unit_number"].strip()
        if not code:
            code = generate_asset_code(request, demo)
        duplicate = (
            any(asset["code"].casefold() == code.casefold() for asset in samples(request))
            if demo
            else Asset.objects.filter(unit_number__iexact=code, is_archived=False).exists()
        )
        has_qr_label = is_official_qr_code(code)
        derived_status = derive_asset_status(
            condition=None,
            has_qr_label=has_qr_label,
            is_checked_out=False,
        )
        if demo and data["photo"]:
            form.add_error("photo", "Photo uploads are not saved in preview mode.")
        elif duplicate:
            form.add_error("unit_number", "An asset with this ID already exists.")
        elif demo:
            additions = request.session.get("asset_sample_additions", [])
            additions.append({
                "code": code,
                "name": data["name"].strip() or data["model"].strip(),
                "model": data["model"].strip(),
                "category": data["category"],
                "status": derived_status,
                "condition": "",
                "location": data["location"].strip(),
                "serial_number": data["serial_number"].strip(),
                "old_tag_number": data["old_tag_number"].strip(),
                "warranty_expiry": data["warranty_expiry"].isoformat() if data["warranty_expiry"] else None,
                "metadata": data["metadata"],
                "created_at": timezone.now().timestamp(),
            })
            request.session["asset_sample_additions"] = additions
            return redirect("assets:asset_detail", code=code)
        else:
            try:
                with transaction.atomic():
                    asset = Asset.objects.create(
                        unit_number=code,
                        name=data["name"].strip() or data["model"].strip(),
                        model=data["model"].strip() or None,
                        category_id=int(data["category"]),
                        status=derived_status,
                        condition=None,
                        photo=data["photo"] or None,
                        metadata=data["metadata"],
                        serial_number=data["serial_number"].strip() or None,
                        old_tag_number=data["old_tag_number"].strip() or None,
                        location=data["location"].strip() or None,
                        warranty_expiry=data["warranty_expiry"],
                    )
                    log_activity(
                        action="asset.register",
                        entity="asset",
                        entity_id=asset.pk,
                        user=request.user,
                        role=_inventory_acting_role(request.user),
                        details={"unit_number": asset.unit_number, "source": "web_form"},
                    )
            except IntegrityError:
                form.add_error("unit_number", "An asset with this ID already exists.")
            else:
                return redirect("assets:asset_detail", code=asset.unit_number)

    return render(request, "assets/asset_create.html", {
        "form": form,
        "category_form": category_form,
        "active_nav": "inventory",
        "categories_available": bool(categories),
        "demo_mode": demo,
    })

@login_required
@require_safe
def asset_detail(request, code):
    if sample_mode():
        db_asset = None
        asset = next((a for a in samples(request) if a['code']==code), None)
        if asset is None: raise Http404('Asset not found')
    else:
        db_asset = (
            Asset.objects.select_related("category")
            .filter(unit_number=code, is_archived=False)
            .first()
        )
        if db_asset is None:
            db_asset = (
                Asset.objects.select_related("category")
                .filter(unit_number=code, is_archived=True)
                .order_by("-archived_at", "-pk")
                .first()
            )
        if db_asset is None:
            raise Http404("Asset not found")

        asset = real_asset(db_asset)
    tabs = [('custody','Custody'),('repairs','Repairs'),('activity','Activity'),('label','Label')]
    tab = request.GET.get('tab','custody')
    if tab not in dict(tabs): tab = 'custody'
        # Context-aware back navigation
    from_custodian = request.GET.get("from_custodian", "")
    return_tab = request.GET.get("return_tab", "current")

    if return_tab not in ("current", "past"):
        return_tab = "current"

    back_url = reverse("assets:inventory")
    back_label = "Back to inventory"
    navigation_query = ""

    if (
        from_custodian.isascii()
        and from_custodian.isdigit()
        and len(from_custodian) <= 18
        and int(from_custodian) > 0
    ):
        back_url = reverse(
            "custody:custodian_detail",
            args=[int(from_custodian)],
        )

        back_url += "?" + urlencode({
            "tab": return_tab,
        })

        back_label = "Back to custodian"

        navigation_query = "&" + urlencode({
            "from_custodian": from_custodian,
            "return_tab": return_tab,
        })

    is_real_asset = db_asset is not None
    is_archived_asset = bool(is_real_asset and db_asset.is_archived)
    user_can_edit = can_edit_asset(request)
    has_custody_role = (
        is_real_asset
        and not is_archived_asset
        and request.user.is_account_active
        and not request.user.is_viewer_only
        and (request.user.is_superadmin or request.user.has_role(Role.ASSIGNMENT_OFFICER))
    )
    is_checked_out = asset.get("current") is not None
    has_qr_label = asset_has_active_qr_label(db_asset) if is_real_asset else False
    is_unusable = (
        is_real_asset
        and (
            (db_asset.condition or "").strip().lower() in UNUSABLE_CONDITIONS
            or db_asset.status == "unusable"
        )
    )
    can_checkout_checkin = has_custody_role and (
        is_checked_out
        or (has_qr_label and not is_unusable and db_asset.status == "available")
    )
    checkout_blocked_reason = ""
    if has_custody_role and not is_checked_out and not can_checkout_checkin:
        if db_asset.condition == "damaged":
            checkout_blocked_reason = (
                "Damaged (beyond repair) — unusable and cannot be checked out. You may archive this asset."
            )
        elif db_asset.condition == "needs_repair" or is_unusable:
            checkout_blocked_reason = (
                "Needs repair — unusable and cannot be checked out until repaired."
            )
        elif not has_qr_label or db_asset.status == "stored":
            checkout_blocked_reason = (
                "Stored asset (no QR label). Link a QR label before checking out."
            )
    can_verify_asset = (
        is_real_asset
        and not is_archived_asset
        and request.user.is_account_active
        and not request.user.is_viewer_only
        and (request.user.is_superadmin or request.user.has_role(Role.INVENTORY_MANAGER))
    )
    can_report_problem = (
        is_real_asset
        and not is_archived_asset
        and request.user.is_active
        and not request.user.is_viewer_only
        and (request.user.is_superadmin or request.user.has_role(Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER))
    )
    can_archive_asset = (
        is_real_asset
        and not is_archived_asset
        and user_can_edit
        and (db_asset.condition or "").strip().lower() == "damaged"
        and not is_checked_out
    )
    can_restore_asset = (
        is_archived_asset and user_can_edit and db_asset.can_restore_archive
    )
    can_delete_mistake = (
        is_real_asset
        and not is_archived_asset
        and user_can_edit
        and not asset_has_footprint(db_asset)
    )

    context = {
        "asset": asset,
        "active_nav": "inventory",
        "is_archived": is_archived_asset,
        "archived_at": db_asset.archived_at if is_archived_asset else None,
        "archive_undo_deadline": db_asset.archive_undo_deadline if is_archived_asset else None,
        "can_edit_asset": user_can_edit and not is_archived_asset,
        "can_checkout_checkin": can_checkout_checkin,
        "checkout_blocked_reason": checkout_blocked_reason,
        "can_verify_asset": can_verify_asset,
        "can_manage_label": can_verify_asset,
        "can_remove_label": can_verify_asset and not is_checked_out,
        "can_report_problem": can_report_problem,
        "can_archive_asset": can_archive_asset,
        "can_restore_asset": can_restore_asset,
        "can_delete_mistake": can_delete_mistake,
        "tabs": tabs,
        "tab": tab,
        "back_url": back_url,
        "back_label": back_label,
        "navigation_query": navigation_query,
    }
    
    # Asset repairs and condition history
    if tab == "repairs":
        context.update(
            repair_context(asset, db_asset)
        )

    # Asset activity log
    elif tab == "activity":
        context.update(
            activity_context(request, asset, db_asset)
        )

    elif tab == "label":
        context.update(label_context(asset, db_asset))

    return render(
        request,
        "assets/asset_detail.html",
        context,
    )


@login_required
@require_http_methods(["GET", "POST"])
def asset_edit(request, code):
    if not can_edit_asset(request):
        raise PermissionDenied
    demo = sample_mode()
    if demo:
        asset = next((a for a in samples(request) if a["code"] == code), None)
        if asset is None:
            raise Http404("Asset not found")
        categories = sorted({c for _, c in SAMPLE_ASSETS} | {asset["category"]})
        choices = [(c, c) for c in categories]
        category = asset["category"]
        locations = sorted(
            {a["location"] for a in samples(request) if a.get("location")}
            | ({asset["location"]} if asset.get("location") else set())
        )
    else:
        db_asset = get_object_or_404(Asset.objects.select_related("category"), unit_number=code, is_archived=False)
        asset = real_asset(db_asset)
        choices = [(str(c.pk), c.name) for c in Category.objects.all()]
        category = str(db_asset.category_id)
        locations = list_locations()
    initial = {k: asset.get(k) for k in ("serial_number", "old_tag_number", "location", "warranty_expiry")}
    initial.update(
        name=asset["name"],
        model=asset.get("model") or "",
        category=category,
        metadata=asset.get("metadata") or {},
    )
    tab = request.GET.get("tab", "custody")
    if tab not in ("custody", "repairs", "activity", "label"):
        tab = "custody"
    query = {"tab": tab}
    origin = request.GET.get("from_custodian", "")
    if origin.isascii() and origin.isdigit() and len(origin) <= 18 and int(origin) > 0:
        query.update(from_custodian=origin, return_tab="past" if request.GET.get("return_tab") == "past" else "current")
    cancel_url = reverse("assets:asset_detail", args=[code]) + "?" + urlencode(query)
    form = AssetEditForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        initial=initial,
        categories=choices,
        locations=locations,
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data.copy()
        new_photo = data.pop("photo", None)
        remove_photo = bool(data.pop("remove_photo", False))
        for text_key in ("name", "model", "serial_number", "old_tag_number", "location"):
            data[text_key] = (data.get(text_key) or "").strip()
        if demo and new_photo:
            form.add_error("photo", "Photo uploads are not saved in preview mode.")
        elif demo:
            data["warranty_expiry"] = data["warranty_expiry"].isoformat() if data["warranty_expiry"] else None
            edits = request.session.get("asset_sample_edits", {}).copy()
            edits[code] = data
            request.session["asset_sample_edits"] = edits
            return redirect(cancel_url)
        else:
            category_id = int(data.pop("category"))
            for nullable_key in ("model", "serial_number", "old_tag_number", "location"):
                if not data.get(nullable_key):
                    data[nullable_key] = None
            with transaction.atomic():
                locked = Asset.objects.select_for_update().get(pk=db_asset.pk, is_archived=False)
                old_photo_name = locked.photo.name if locked.photo else ""
                old_storage = locked.photo.storage if old_photo_name else None
                locked.name = data["name"]
                locked.model = data["model"]
                locked.category_id = category_id
                locked.serial_number = data["serial_number"]
                locked.old_tag_number = data["old_tag_number"]
                locked.location = data["location"]
                locked.metadata = data["metadata"]
                locked.warranty_expiry = data["warranty_expiry"]
                locked.status = sync_asset_status(locked)
                update_fields = [
                    "name",
                    "model",
                    "category",
                    "serial_number",
                    "old_tag_number",
                    "location",
                    "metadata",
                    "status",
                    "warranty_expiry",
                    "version",
                ]
                photo_changed = False
                if new_photo:
                    locked.photo = new_photo
                    update_fields.append("photo")
                    photo_changed = True
                elif remove_photo and old_photo_name:
                    locked.photo = ""
                    update_fields.append("photo")
                    photo_changed = True
                locked.version = locked.version + 1
                locked.save(update_fields=update_fields)
                if (
                    photo_changed
                    and old_photo_name
                    and old_photo_name != (locked.photo.name or "")
                ):
                    transaction.on_commit(
                        lambda name=old_photo_name, storage=old_storage: (
                            storage.delete(name) if storage and storage.exists(name) else None
                        )
                    )
                log_activity(
                    action="asset.update",
                    entity="asset",
                    entity_id=locked.pk,
                    user=request.user,
                    role=_inventory_acting_role(request.user),
                    details={
                        "unit_number": locked.unit_number,
                        "source": "web_form",
                        "photo_changed": photo_changed,
                    },
                )
            return redirect(cancel_url)
    return render(request, "assets/asset_edit.html", {"asset": asset, "form": form, "cancel_url": cancel_url, "active_nav": "inventory"})


@login_required
@require_POST
def asset_archive(request, code):
    if not can_edit_asset(request):
        raise PermissionDenied
    db_asset = get_object_or_404(Asset, unit_number=code, is_archived=False)
    try:
        locked = archive_asset(
            asset_id=db_asset.pk,
            actor=request.user,
            role=_inventory_acting_role(request.user),
        )
    except AssetLifecycleError as exc:
        messages.error(request, str(exc))
        return redirect("assets:asset_detail", code=code)
    messages.success(
        request,
        f"Archived {locked.unit_number}. You can undo this within 24 hours; history stays preserved.",
    )
    return redirect("assets:asset_detail", code=locked.unit_number)


@login_required
@require_POST
def asset_restore(request, code):
    if not can_edit_asset(request):
        raise PermissionDenied
    db_asset = (
        Asset.objects.filter(unit_number=code, is_archived=True)
        .order_by("-archived_at", "-pk")
        .first()
    )
    if db_asset is None:
        raise Http404("Archived asset not found")
    try:
        locked = restore_archived_asset(
            asset_id=db_asset.pk,
            actor=request.user,
            role=_inventory_acting_role(request.user),
        )
    except AssetLifecycleError as exc:
        messages.error(request, str(exc))
        return redirect("assets:asset_detail", code=code)
    messages.success(request, f"Restored {locked.unit_number} from archive.")
    return redirect("assets:asset_detail", code=locked.unit_number)


@login_required
@require_POST
def asset_delete(request, code):
    if not can_edit_asset(request):
        raise PermissionDenied
    db_asset = get_object_or_404(Asset, unit_number=code, is_archived=False)
    try:
        unit_number = permanently_delete_asset(
            asset_id=db_asset.pk,
            actor=request.user,
            role=_inventory_acting_role(request.user),
        )
    except AssetLifecycleError as exc:
        messages.error(request, str(exc))
        return redirect("assets:asset_detail", code=code)
    messages.success(request, f"Permanently deleted mistaken asset {unit_number}.")
    return redirect("assets:inventory")


@login_required
@require_safe
def asset_photo(request, code):
    db_asset = Asset.objects.filter(unit_number=code, is_archived=False).first()
    if db_asset is None:
        db_asset = (
            Asset.objects.filter(unit_number=code, is_archived=True)
            .order_by("-archived_at", "-pk")
            .first()
        )
    if db_asset is None:
        raise Http404("Asset not found")
    if not db_asset.photo or not db_asset.photo.storage.exists(db_asset.photo.name):
        raise Http404("Photo not found")
    guessed, _ = mimetypes.guess_type(db_asset.photo.name)
    content_type = guessed if guessed and guessed.startswith("image/") else "application/octet-stream"
    response = FileResponse(db_asset.photo.open("rb"), content_type=content_type)
    response["Cache-Control"] = "private, max-age=300"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = "inline"
    return response


def _parse_category_payload(request):
    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return None, None, "Invalid JSON payload."
        if not isinstance(payload, dict):
            return None, None, "Invalid JSON payload."
        return payload.get("name", ""), payload.get("description", ""), None
    return request.POST.get("name", ""), request.POST.get("description", ""), None


@login_required
@require_http_methods(["GET", "POST"])
def categories_api(request):
    if request.method == "GET":
        rows = [
            {
                **row,
                "detail_url": reverse("assets:category_detail_api", args=[row["id"]]),
            }
            for row in list_categories_with_counts()
        ]
        return JsonResponse({"categories": rows})

    if not can_edit_asset(request):
        return JsonResponse(
            {"error": "You do not have permission to manage categories."},
            status=403,
        )
    name, description, err = _parse_category_payload(request)
    if err:
        return JsonResponse({"error": err}, status=400)
    try:
        cat = create_category(
            name=name,
            description=description,
            actor=request.user,
            role=_inventory_acting_role(request.user),
        )
    except CategoryValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except CategoryAlreadyExistsError as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    cat["detail_url"] = reverse("assets:category_detail_api", args=[cat["id"]])
    return JsonResponse({"category": cat}, status=201)


@login_required
@require_http_methods(["POST", "PATCH", "DELETE"])
def category_detail_api(request, category_id):
    if not can_edit_asset(request):
        return JsonResponse(
            {"error": "You do not have permission to manage categories."},
            status=403,
        )
    if request.method == "DELETE":
        try:
            deleted_id = delete_category(
                category_id=category_id,
                actor=request.user,
                role=_inventory_acting_role(request.user),
            )
        except CategoryNotFoundError as exc:
            return JsonResponse({"error": str(exc)}, status=404)
        except CategoryInUseError as exc:
            return JsonResponse({"error": str(exc)}, status=409)
        return JsonResponse({"deleted_id": deleted_id})

    name, description, err = _parse_category_payload(request)
    if err:
        return JsonResponse({"error": err}, status=400)
    try:
        cat = update_category(
            category_id=category_id,
            name=name,
            description=description,
            actor=request.user,
            role=_inventory_acting_role(request.user),
        )
    except CategoryNotFoundError as exc:
        return JsonResponse({"error": str(exc)}, status=404)
    except CategoryValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except CategoryAlreadyExistsError as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    cat["detail_url"] = reverse("assets:category_detail_api", args=[cat["id"]])
    return JsonResponse({"category": cat})


def _parse_location_payload(request):
    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return None, None, "Invalid JSON payload."
        if not isinstance(payload, dict):
            return None, None, "Invalid JSON payload."
        raw_name = payload.get("location_name")
        if raw_name is None:
            raw_name = payload.get("name", "")
        return raw_name, payload.get("description", ""), None
    raw_name = request.POST.get("location_name")
    if raw_name is None:
        raw_name = request.POST.get("name", "")
    return raw_name, request.POST.get("description", ""), None


@login_required
@require_http_methods(["GET", "POST"])
def locations_api(request):
    if request.method == "GET":
        rows = [
            {
                **row,
                "detail_url": reverse("assets:location_detail_api", args=[row["id"]]),
            }
            for row in list_locations_with_counts()
        ]
        return JsonResponse({"locations": rows})

    if not can_edit_asset(request):
        return JsonResponse(
            {"error": "You do not have permission to manage locations."},
            status=403,
        )
    location_name, description, err = _parse_location_payload(request)
    if err:
        return JsonResponse({"error": err}, status=400)
    try:
        loc = create_location(
            location_name=location_name,
            description=description,
            actor=request.user,
            role=_inventory_acting_role(request.user),
        )
    except LocationValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except LocationAlreadyExistsError as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    loc["detail_url"] = reverse("assets:location_detail_api", args=[loc["id"]])
    return JsonResponse({"location": loc}, status=201)


@login_required
@require_http_methods(["POST", "PATCH", "DELETE"])
def location_detail_api(request, location_id):
    if not can_edit_asset(request):
        return JsonResponse(
            {"error": "You do not have permission to manage locations."},
            status=403,
        )
    if request.method == "DELETE":
        try:
            deleted_id = delete_location(
                location_id=location_id,
                actor=request.user,
                role=_inventory_acting_role(request.user),
            )
        except LocationNotFoundError as exc:
            return JsonResponse({"error": str(exc)}, status=404)
        return JsonResponse({"deleted_id": deleted_id})

    location_name, description, err = _parse_location_payload(request)
    if err:
        return JsonResponse({"error": err}, status=400)
    try:
        loc = update_location(
            location_id=location_id,
            location_name=location_name,
            description=description,
            actor=request.user,
            role=_inventory_acting_role(request.user),
        )
    except LocationNotFoundError as exc:
        return JsonResponse({"error": str(exc)}, status=404)
    except LocationValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except LocationAlreadyExistsError as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    loc["detail_url"] = reverse("assets:location_detail_api", args=[loc["id"]])
    return JsonResponse({"location": loc})


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_csv_cell(value) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return f"'{text}"
    return text


def _parse_iso_date(raw: str):
    from datetime import date

    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


@login_required
@require_http_methods(["GET"])
def export_report(request):
    """Export real Asset Information or Dashboard Summary CSV for Excel / Sheets."""
    user = request.user
    allowed = (
        user.is_active
        and not user.is_viewer_only
        and (user.can_enter_admin_mode or user.has_role(Role.INVENTORY_MANAGER))
    )
    if not allowed:
        raise PermissionDenied("You do not have permission to export reports.")

    source = (request.GET.get("source") or "assets").strip().lower()
    if source not in ("assets", "dashboard"):
        source = "assets"
    location_filter = (request.GET.get("location") or "").strip()
    status_filter = (request.GET.get("status") or "").strip().lower()
    date_start = _parse_iso_date(request.GET.get("date_start") or "")
    date_end = _parse_iso_date(request.GET.get("date_end") or "")

    qs = Asset.objects.filter(is_archived=False).select_related("category")
    if location_filter and location_filter.lower() != "all":
        qs = qs.filter(location__iexact=location_filter)
    if status_filter and status_filter != "all":
        qs = qs.filter(status=status_filter)
    if date_start:
        qs = qs.filter(created_at__date__gte=date_start)
    if date_end:
        qs = qs.filter(created_at__date__lte=date_end)

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM so Microsoft Excel opens UTF-8 cleanly
    writer = csv.writer(buf)

    if source == "dashboard":
        assets_list = list(qs.values("status", "condition", "location"))
        total = len(assets_list)
        by_status = {
            "available": sum(1 for a in assets_list if a["status"] == "available"),
            "checked_out": sum(1 for a in assets_list if a["status"] == "checked_out"),
            "stored": sum(1 for a in assets_list if a["status"] == "stored"),
            "unusable": sum(1 for a in assets_list if a["status"] == "unusable"),
        }
        by_condition = {
            "good": sum(1 for a in assets_list if a["condition"] == "good"),
            "fair": sum(1 for a in assets_list if a["condition"] == "fair"),
            "needs_repair": sum(1 for a in assets_list if a["condition"] == "needs_repair"),
            "damaged": sum(1 for a in assets_list if a["condition"] == "damaged"),
        }
        writer.writerow(["Metric", "Value"])
        writer.writerow(["Total active assets", total])
        writer.writerow(["Available", by_status["available"]])
        writer.writerow(["Checked Out", by_status["checked_out"]])
        writer.writerow(["Stored (untagged)", by_status["stored"]])
        writer.writerow(["Unusable", by_status["unusable"]])
        writer.writerow(["Condition: Good", by_condition["good"]])
        writer.writerow(["Condition: Fair", by_condition["fair"]])
        writer.writerow(["Condition: Needs Repair", by_condition["needs_repair"]])
        writer.writerow(["Condition: Damaged", by_condition["damaged"]])
        row_count = total
    else:
        raw_cols = [c.strip() for c in (request.GET.get("cols") or "").split(",") if c.strip()]
        allowed_col_map = {
            "asset name": "Asset name",
            "unit code": "Unit code",
            "serial number": "Serial number",
            "category": "Category",
            "custodian": "Custodian",
            "location": "Location",
            "status": "Status",
            "condition": "Condition",
            "date acquired": "Date acquired",
            "remarks": "Remarks",
        }
        cols = [
            allowed_col_map[c.lower()]
            for c in raw_cols
            if c.lower() in allowed_col_map
        ]
        if not cols:
            cols = ["Asset name", "Serial number", "Custodian", "Location", "Status"]
        writer.writerow(cols)

        active_assignments = Assignment.objects.filter(returned_at__isnull=True).select_related("holder")
        assets_qs = qs.prefetch_related(
            Prefetch("assignments", queryset=active_assignments, to_attr="open_assignments")
        ).order_by("name", "unit_number")

        row_count = 0
        for asset in assets_qs:
            row_count += 1
            open_asgn = getattr(asset, "open_assignments", [])
            holder = open_asgn[0].holder if open_asgn else None
            custodian_name = (
                f"{holder.first_name} {holder.last_name}".strip() if holder else ""
            )
            meta_notes = ""
            if isinstance(asset.metadata, dict):
                meta_notes = str(asset.metadata.get("remarks") or asset.metadata.get("notes") or "")
            value_by_col = {
                "Asset name": asset.name or asset.model or asset.unit_number,
                "Unit code": asset.unit_number or "",
                "Serial number": asset.serial_number or "",
                "Category": asset.category.name if asset.category_id else "",
                "Custodian": custodian_name,
                "Location": asset.location or "",
                "Status": (asset.status or "").replace("_", " ").title(),
                "Condition": (asset.condition or "").replace("_", " ").title(),
                "Date acquired": timezone.localtime(asset.created_at).strftime("%Y-%m-%d")
                if asset.created_at
                else "",
                "Remarks": meta_notes,
            }
            writer.writerow([_safe_csv_cell(value_by_col.get(col, "")) for col in cols])

    with transaction.atomic():
        log_activity(
            action="report.export",
            entity="report",
            entity_id=user.pk,
            user=user,
            role=_inventory_acting_role(user),
            details={
                "source": source,
                "row_count": row_count,
                "location": location_filter or "all",
                "status": status_filter or "all",
            },
        )

    today_str = timezone.localdate().isoformat()
    response = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="SnapBOX-Report-{source}-{today_str}.csv"'
    response["Cache-Control"] = "no-store"
    return response
