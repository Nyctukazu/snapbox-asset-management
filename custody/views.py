
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import Http404
from django.core.exceptions import PermissionDenied
from django.views.decorators.http import require_http_methods
from accounts.models import Role
from .forms import HolderForm
from django.shortcuts import render, get_object_or_404, redirect


from .models import Holder


FILTERS = [
    ("all", "All"),
    ("holding", "Holding assets"),
    ("none", "Not holding any"),
]

PAGE_SIZE = 5


# Temporary fictional records for local UI testing.
# These records are never saved to PostgreSQL.

PREVIEW_CUSTODIANS = [
    {
        "pk": 1,
        "name": "Flora Mayumi Sakura",
        "initials": "FS",
        "email": "flora@example.com",
        "ministry": "Media Ministry",
        "phone": "0917 000 0001",
        "asset_count": 2,
    },
    {
        "pk": 2,
        "name": "Marco Dela Cruz",
        "initials": "MD",
        "email": "marco@example.com",
        "ministry": "Music Ministry",
        "phone": "0917 000 0002",
        "asset_count": 1,
    },
    {
        "pk": 3,
        "name": "Paolo Santos",
        "initials": "PS",
        "email": "paolo@example.com",
        "ministry": "Ushering Ministry",
        "phone": "0917 000 0003",
        "asset_count": 3,
    },
    {
        "pk": 4,
        "name": "Anna Reyes",
        "initials": "AR",
        "email": "anna@example.com",
        "ministry": "Youth Ministry",
        "phone": "0917 000 0004",
        "asset_count": 0,
    },
    {
        "pk": 5,
        "name": "Grace Villanueva",
        "initials": "GV",
        "email": "grace@example.com",
        "ministry": "Administration",
        "phone": "0917 000 0005",
        "asset_count": 0,
    },
    {
        "pk": 6,
        "name": "Daniel Garcia",
        "initials": "DG",
        "email": "daniel@example.com",
        "ministry": "Media Ministry",
        "phone": "0917 000 0006",
        "asset_count": 4,
    },
    {
        "pk": 7,
        "name": "Sarah Mendoza",
        "initials": "SM",
        "email": "sarah@example.com",
        "ministry": "Music Ministry",
        "phone": "0917 000 0007",
        "asset_count": 0,
    },
    {
        "pk": 8,
        "name": "Joshua Lim",
        "initials": "JL",
        "email": "joshua@example.com",
        "ministry": "Youth Ministry",
        "phone": "0917 000 0008",
        "asset_count": 1,
    },
]


@login_required
def custodian(request):

    current = request.GET.get("filter", "all")

    if current not in dict(FILTERS):
        current = "all"

    try:
        page = max(int(request.GET.get("page", 1)), 1)
    except (ValueError, TypeError):
        page = 1

    # Temporary local development data.
    preview_mode = (
        settings.DEBUG
        and getattr(settings, "CUSTODIAN_USE_SAMPLE_DATA", False)
    )

    if preview_mode:

        records = sample_records(request)

        if current == "holding":
            records = [
                c for c in records
                if c["asset_count"] > 0
            ]

        elif current == "none":
            records = [
                c for c in records
                if c["asset_count"] == 0
            ]

        total = len(records)

        custodians = records[:page * PAGE_SIZE]

    else:

        # Existing PostgreSQL implementation.

        queryset = Holder.objects.annotate(
            asset_count=Count(
                "assignments",
                filter=Q(
                    assignments__returned_at__isnull=True
                ),
            )
        ).order_by("last_name", "first_name", "pk")

        if current == "holding":
            queryset = queryset.filter(
                asset_count__gt=0
            )

        elif current == "none":
            queryset = queryset.filter(
                asset_count=0
            )

        total = queryset.count()

        custodians = list(
            queryset[:page * PAGE_SIZE]
        )

        for holder in custodians:

            holder.name = (
                f"{holder.first_name} {holder.last_name}"
            )

            holder.initials = (
                holder.first_name[:1]
                + holder.last_name[:1]
            ).upper()

            holder.phone = holder.contact_number

    context = {
        "active_nav": "custodian",
        "filters": FILTERS,
        "current": current,
        "custodians": custodians,
        "total": total,
        "shown": len(custodians),
        "preview_mode": preview_mode,
        "next_page": (
            page + 1
            if len(custodians) < total
            else None
        ),
    }

    return render(
        request,
        "custody/custodian.html",
        context,
    )
    
    
# =========================================
# CUSTODIAN INFORMATION PAGE
# =========================================

# Fictional assets for local UI development only.

SAMPLE_ASSETS = [
    ("Camera", "Media Equipment"),
    ("Tripod", "Media Equipment"),
    ("Microphone", "Audio Equipment"),
    ("Laptop", "Computer Equipment"),
]


@login_required
def custodian_detail(request, pk):

    active_tab = request.GET.get("tab", "current")

    if active_tab not in ("current", "past"):
        active_tab = "current"

    preview_mode = (
        settings.DEBUG
        and getattr(
            settings,
            "CUSTODIAN_USE_SAMPLE_DATA",
            False,
        )
    )

    if preview_mode:

        holder = next(
            (
                c.copy()
                for c in sample_records(request)
                if c["pk"] == pk
            ),
            None,
        )

        if holder is None:
            raise Http404("Custodian not found")

        current_assets = []

        for index in range(holder["asset_count"]):

            model, category = SAMPLE_ASSETS[
                index % len(SAMPLE_ASSETS)
            ]

            current_assets.append({
                "model": model,
                "unit_number": f"DEMO-{pk:02d}-{index + 1:02d}",
                "category": category,
                "status": "Holding",
            })

        past_assets = [
            {
                "model": "Projector",
                "unit_number": f"DEMO-{pk:02d}-R01",
                "category": "Media Equipment",
                "status": "Returned",
            },
        ]

    else:

        holder = get_object_or_404(
            Holder,
            pk=pk,
        )

        holder.name = (
            f"{holder.first_name} "
            f"{holder.last_name}"
        )

        holder.initials = (
            holder.first_name[:1]
            + holder.last_name[:1]
        ).upper()

        holder.phone = holder.contact_number

        assignments = (
            holder.assignments
            .select_related(
                "asset",
                "asset__category",
            )
            .order_by("-assigned_at", "-pk")
        )

        current_assets = []
        past_assets = []

        for assignment in assignments:

            asset = assignment.asset

            item = {
                "model": asset.model,
                "unit_number": asset.unit_number,
                "category": asset.category.name,
                "condition": asset.condition,
                "assigned_at": assignment.assigned_at,
                "returned_at": assignment.returned_at,
            }

            if assignment.returned_at is None:

                item["status"] = "Holding"
                current_assets.append(item)

            else:

                item["status"] = "Returned"
                past_assets.append(item)

    # Mobile past asset pagination
    try:
        past_page = max(int(request.GET.get("past_page", 1)), 1)
    except (ValueError, TypeError):
        past_page = 1

    mobile_past_assets = past_assets[:past_page * 3]

    context = {
        "active_nav": "custodian",
        "holder": holder,
        "can_edit": can_edit_holder(request),
        "sample_edit": sample_mode(),
        "active_tab": active_tab,
        "holding_count": len(current_assets),
        "returned_count": len(past_assets),
        "overdue_count": None,
        "current_assets": current_assets,
        "mobile_past_assets": mobile_past_assets,
        "past_shown": len(mobile_past_assets),
        "past_next_page": (
            past_page + 1 if len(mobile_past_assets) < len(past_assets) else None
        ),
        "assets": (
            current_assets
            if active_tab == "current"
            else past_assets
        ),
    }

    return render(
        request,
        "custody/custodian_detail.html",
        context,
    )



def sample_mode():
    return settings.DEBUG and getattr(settings, "CUSTODIAN_USE_SAMPLE_DATA", False)


def can_edit_holder(request):
    user = request.user
    return user.is_authenticated and user.is_active and not user.is_viewer_only and (
        sample_mode() or user.has_role(Role.ASSIGNMENT_OFFICER)
    )


def sample_records(request):
    edits = request.session.get("custodian_sample_edits", {})
    return [dict(row, **edits.get(str(row["pk"]), {})) for row in PREVIEW_CUSTODIANS]


@login_required
@require_http_methods(["GET", "POST"])
def custodian_edit(request, pk):
    if not can_edit_holder(request):
        raise PermissionDenied
    demo = sample_mode()
    if demo:
        row = next((r for r in sample_records(request) if r["pk"] == pk), None)
        if row is None:
            raise Http404("Custodian not found")
        first, _, last = row["name"].rpartition(" ")
        holder = Holder(first_name=row.get("first_name", first),
                        last_name=row.get("last_name", last), email=row["email"],
                        contact_number=row["phone"], ministry=row["ministry"])
        ministries = {r["ministry"] for r in sample_records(request)}
    else:
        holder = get_object_or_404(Holder, pk=pk)
        ministries = set(Holder.objects.values_list("ministry", flat=True).distinct())
    form = HolderForm(request.POST if request.method == "POST" else None,
                      instance=holder, ministries=ministries)
    if request.method == "POST" and form.is_valid():
        if demo:
            data = form.cleaned_data
            edits = request.session.get("custodian_sample_edits", {}).copy()
            edits[str(pk)] = dict(first_name=data["first_name"], last_name=data["last_name"],
                name=f'{data["first_name"]} {data["last_name"]}',
                initials=(data["first_name"][:1]+data["last_name"][:1]).upper(),
                email=data["email"], phone=data["contact_number"], ministry=data["ministry"])
            request.session["custodian_sample_edits"] = edits
        else:
            holder.save(update_fields=["first_name", "last_name", "email", "contact_number", "ministry"])
        return redirect("custody:custodian_detail", pk=pk)
    return render(request, "custody/custodian_edit.html", {
        "form": form, "holder_pk": pk,
        "initials": (holder.first_name[:1]+holder.last_name[:1]).upper(),
    })
