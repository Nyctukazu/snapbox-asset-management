from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.views.decorators.http import require_http_methods
from django.db.models import F
from accounts.models import Role
from .models import Category
from .forms import AssetEditForm
from .label_display import label_context
from .repair_display import repair_context
from .activity_display import activity_context
from urllib.parse import urlencode
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, get_object_or_404
from django.http import Http404
from django.urls import reverse
from django.views.decorators.http import require_safe
from .models import Asset
from custody.views import sample_mode, sample_records, SAMPLE_ASSETS

FILTERS = [('all','All'), ('available','Available'), ('checked_out','Checked Out'), ('stored','Stored'), ('unusable','Unusable')]
PAGE_SIZE = 7

def label(value):
    return (value or 'Not set').replace('_', ' ').title()

def person(holder):
    return dict(pk=holder.pk, name=f'{holder.first_name} {holder.last_name}', initials=(holder.first_name[:1]+holder.last_name[:1]).upper(), ministry=holder.ministry)

def present(code, name, category, status, condition=None, current=None, past=None, **extra):
    return dict(code=code, name=name, category=category, status=status or '', condition=condition or '', get_status_display=label(status), get_condition_display=label(condition), get_absolute_url=reverse('assets:asset_detail', args=[code]), current=current, past=past or [], custodian_name=current['holder']['name'] if current else '', **extra)

def base_samples(request):
    for holder in sample_records(request):
        pk = holder['pk']
        for i in range(holder['asset_count']):
            name, category = SAMPLE_ASSETS[i % len(SAMPLE_ASSETS)]
            yield present(f'DEMO-{pk:02d}-{i+1:02d}', name, category, 'checked_out', current={'holder':holder})
        yield present(f'DEMO-{pk:02d}-R01', 'Projector', 'Media Equipment', 'available', past=[{'holder':holder}])

def samples(request):
    edits = request.session.get("asset_sample_edits", {})
    for asset in base_samples(request):
        asset.update(edits.get(asset["code"], {}))
        asset["get_condition_display"] = label(asset.get("condition"))
        yield asset

def can_edit_asset(request):
    user = request.user
    return user.is_authenticated and user.is_active and not user.is_viewer_only and (sample_mode() or user.has_role(Role.INVENTORY_MANAGER))

def real_asset(asset):
    current, past = None, []
    for a in asset.assignments.select_related('holder','assigned_by').order_by('-assigned_at','-pk'):
        row = dict(holder=person(a.holder), assigned_at=a.assigned_at, returned_at=a.returned_at, condition=a.return_condition, assigned_by=str(a.assigned_by))
        if a.returned_at is None:
            current = row
        else:
            past.append(row)
    return present(asset.unit_number, asset.model, asset.category.name, asset.status, asset.condition, current, past, location=asset.location, last_verified_at=asset.last_verified_at, serial_number=asset.serial_number, old_tag_number=asset.old_tag_number, warranty_expiry=asset.warranty_expiry)

@login_required
@require_safe
def inventory(request):
    status = request.GET.get('status','all')
    if status not in dict(FILTERS): status = 'all'
    try: page = max(1, int(request.GET.get('page',1)))
    except (ValueError, TypeError): page = 1
    if sample_mode():
        rows = [a for a in samples(request) if status == 'all' or a['status'] == status]
        total = len(rows)
        rows = rows[:page*PAGE_SIZE]
    else:
        qs = Asset.objects.filter(is_archived=False).select_related('category').order_by('pk')
        if status != 'all': qs = qs.filter(status=status)
        total = qs.count()
        rows = [real_asset(a) for a in qs[:page*PAGE_SIZE]]
    ctx = dict(active_nav='inventory', filters=FILTERS, status=status, assets=rows, total=total, shown=len(rows), next_page=page+1 if len(rows)<total else None)
    partial = request.headers.get('HX-Request') and not request.headers.get('HX-History-Restore-Request')
    return render(request, 'assets/partials/list.html' if partial else 'assets/inventory.html', ctx)

@login_required
@require_safe
def asset_detail(request, code):
    if sample_mode():
        db_asset = None
        asset = next((a for a in samples(request) if a['code']==code), None)
        if asset is None: raise Http404('Asset not found')
    else:
        db_asset = get_object_or_404(
            Asset.objects.select_related("category"),
            unit_number=code,
            is_archived=False,
        )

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

    context = {
        "asset": asset,
        "can_edit_asset": can_edit_asset(request),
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
        context.update(label_context(asset))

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
    else:
        db_asset = get_object_or_404(Asset.objects.select_related("category"), unit_number=code, is_archived=False)
        asset = real_asset(db_asset)
        choices = [(str(c.pk), c.name) for c in Category.objects.all()]
        category = str(db_asset.category_id)
    initial = {k: asset.get(k) for k in ("serial_number", "old_tag_number", "location", "condition", "warranty_expiry")}
    initial.update(model=asset["name"], category=category)
    tab = request.GET.get("tab", "custody")
    if tab not in ("custody", "repairs", "activity", "label"):
        tab = "custody"
    query = {"tab": tab}
    origin = request.GET.get("from_custodian", "")
    if origin.isascii() and origin.isdigit() and len(origin) <= 18 and int(origin) > 0:
        query.update(from_custodian=origin, return_tab="past" if request.GET.get("return_tab") == "past" else "current")
    cancel_url = reverse("assets:asset_detail", args=[code]) + "?" + urlencode(query)
    form = AssetEditForm(request.POST if request.method == "POST" else None, initial=initial, categories=choices)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data.copy()
        if demo:
            data["name"] = data.pop("model")
            data["warranty_expiry"] = data["warranty_expiry"].isoformat() if data["warranty_expiry"] else None
            edits = request.session.get("asset_sample_edits", {}).copy()
            edits[code] = data
            request.session["asset_sample_edits"] = edits
        else:
            data["category_id"] = int(data.pop("category"))
            Asset.objects.filter(pk=db_asset.pk, is_archived=False).update(**data, version=F("version")+1)
        return redirect(cancel_url)
    return render(request, "assets/asset_edit.html", {"asset": asset, "form": form, "cancel_url": cancel_url, "active_nav": "inventory"})
