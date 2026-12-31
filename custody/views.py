
import mimetypes

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe
from urllib.parse import urlencode
from accounts.models import Role
from integrity.services import log_activity
from .forms import HolderCreateForm, HolderForm
from django.shortcuts import render, get_object_or_404, redirect


from .models import Holder
from .services import can_view_holder_contact


FILTERS = [
    ("all", "All"),
    ("holding", "Holding assets"),
    ("none", "Not holding any"),
]
SORTS = [
    ("name_asc", "Name A–Z"),
    ("name_desc", "Name Z–A"),
    ("recent", "Recently added"),
    ("oldest", "Oldest first"),
    ("assets_most", "Most assets"),
    ("assets_least", "Fewest assets"),
]

PAGE_SIZE = 5
MAX_PAGE = 50
MAX_SEARCH_TERMS = 5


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
    query = request.GET.get("q", "").strip()[:100]
    sort = request.GET.get("sort", "name_asc")
    if sort not in dict(SORTS):
        sort = "name_asc"

    try:
        page = min(MAX_PAGE, max(int(request.GET.get("page", 1)), 1))
    except (ValueError, TypeError):
        page = 1

    preview_mode = sample_mode()
    show_contact = can_view_holder_contact(request.user)
    if preview_mode:
        summary_records = sample_records(request)
        summary_total = len(summary_records)
        summary_holding = sum(record["asset_count"] > 0 for record in summary_records)
        summary_assigned = sum(record["asset_count"] for record in summary_records)
    else:
        summary = Holder.objects.aggregate(
            total=Count("pk", distinct=True),
            holding=Count(
                "pk",
                filter=Q(
                    assignments__isnull=False,
                    assignments__returned_at__isnull=True,
                ),
                distinct=True,
            ),
            assigned=Count(
                "assignments",
                filter=Q(
                    assignments__isnull=False,
                    assignments__returned_at__isnull=True,
                ),
            ),
        )
        summary_total = summary["total"]
        summary_holding = summary["holding"]
        summary_assigned = summary["assigned"]

    ministry_choices = (
        sorted({record["ministry"] for record in sample_records(request) if record["ministry"]})
        if preview_mode
        else list(
            Holder.objects.order_by("ministry")
            .values_list("ministry", flat=True).distinct()
        )
    )
    ministry = request.GET.get("ministry", "")
    if ministry not in ministry_choices:
        ministry = ""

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

        if ministry:
            records = [c for c in records if c["ministry"] == ministry]
        if query:
            terms = list(dict.fromkeys(query.casefold().split()))[:MAX_SEARCH_TERMS]
            search_keys = (
                ("name", "email", "ministry", "phone")
                if show_contact
                else ("name", "ministry")
            )
            records = [
                c for c in records
                if all(
                    term in " ".join(str(c.get(key, "")) for key in search_keys).casefold()
                    for term in terms
                )
            ]
        records.sort(
            key=lambda c: {
                "name_asc": (c["name"].casefold(), c["pk"]),
                "name_desc": (c["name"].casefold(), c["pk"]),
                "recent": (c.get("created_at", 0), c["pk"]),
                "oldest": (c.get("created_at", 0), c["pk"]),
                "assets_most": (c["asset_count"], c["name"].casefold()),
                "assets_least": (c["asset_count"], c["name"].casefold()),
            }[sort],
            reverse=sort in {"name_desc", "recent", "assets_most"},
        )
        total = len(records)

        custodians = records[:page * PAGE_SIZE]
        if not show_contact:
            custodians = [{**c, "email": "", "phone": ""} for c in custodians]

    else:

        # Existing PostgreSQL implementation.

        queryset = Holder.objects.annotate(
            asset_count=Count(
                "assignments",
                filter=Q(
                    assignments__returned_at__isnull=True
                ),
            )
        )

        if current == "holding":
            queryset = queryset.filter(
                asset_count__gt=0
            )

        elif current == "none":
            queryset = queryset.filter(
                asset_count=0
            )

        if ministry:
            queryset = queryset.filter(ministry=ministry)
        if query:
            for term in list(dict.fromkeys(query.split()))[:MAX_SEARCH_TERMS]:
                term_filter = (
                    Q(first_name__icontains=term)
                    | Q(last_name__icontains=term)
                    | Q(ministry__icontains=term)
                )
                if show_contact:
                    term_filter = (
                        term_filter
                        | Q(email__icontains=term)
                        | Q(contact_number__icontains=term)
                    )
                queryset = queryset.filter(term_filter)
        ordering = {
            "name_asc": ("first_name", "last_name", "pk"),
            "name_desc": ("-first_name", "-last_name", "-pk"),
            "recent": ("-created_at", "-pk"),
            "oldest": ("created_at", "pk"),
            "assets_most": ("-asset_count", "first_name", "last_name"),
            "assets_least": ("asset_count", "first_name", "last_name"),
        }
        queryset = queryset.order_by(*ordering[sort])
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

            if show_contact:
                holder.phone = holder.contact_number
            else:
                holder.email = ""
                holder.phone = ""

    selected_id = request.GET.get("selected", "")
    selected_custodian = next(
        (
            holder for holder in custodians
            if str(holder["pk"] if preview_mode else holder.pk) == selected_id
        ),
        custodians[0] if custodians else None,
    )
    selected_current_assets = []
    selected_past_assets = []
    if selected_custodian is not None:
        if preview_mode:
            for index in range(selected_custodian["asset_count"]):
                model, category = SAMPLE_ASSETS[index % len(SAMPLE_ASSETS)]
                selected_current_assets.append({
                    "model": model,
                    "unit_number": f"DEMO-{selected_custodian['pk']:02d}-{index + 1:02d}",
                    "category": category,
                    "status": "Holding",
                })
            selected_past_assets.append({
                "model": "Projector",
                "unit_number": f"DEMO-{selected_custodian['pk']:02d}-R01",
                "category": "Media Equipment",
                "status": "Returned",
            })
        else:
            assignments = (
                selected_custodian.assignments
                .select_related("asset", "asset__category")
                .order_by("-assigned_at", "-pk")
            )
            for assignment in assignments:
                row = {
                    "model": assignment.asset.model or assignment.asset.name or assignment.asset.unit_number,
                    "unit_number": assignment.asset.unit_number,
                    "category": assignment.asset.category.name,
                    "status": "Returned" if assignment.returned_at else "Holding",
                    "assigned_at": assignment.assigned_at,
                    "returned_at": assignment.returned_at,
                }
                if assignment.returned_at is None:
                    selected_current_assets.append(row)
                else:
                    selected_past_assets.append(row)

    filter_values = {
        "filter": current, "q": query, "sort": sort, "ministry": ministry,
    }
    filter_links = [
        {
            "slug": slug,
            "label": filter_label,
            "url": "?" + urlencode({**filter_values, "filter": slug}),
        }
        for slug, filter_label in FILTERS
    ]
    context = {
        "active_nav": "custodian",
        "filters": FILTERS,
        "filter_links": filter_links,
        "current": current,
        "query": query,
        "sort": sort,
        "sorts": SORTS,
        "ministry": ministry,
        "ministry_choices": ministry_choices,
        "filter_query": urlencode(filter_values),
        "page": page,
        "custodians": custodians,
        "selected_custodian": selected_custodian,
        "selected_current_assets": selected_current_assets[:3],
        "selected_past_assets": selected_past_assets[:3],
        "selected_returned_count": len(selected_past_assets),
        "total": total,
        "shown": len(custodians),
        "summary_total": summary_total,
        "summary_holding": summary_holding,
        "summary_assigned": summary_assigned,
        "preview_mode": preview_mode,
        "can_view_contact": show_contact,
        "can_add": can_edit_holder(request),
        "next_page": (
            page + 1
            if len(custodians) < total and page < MAX_PAGE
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

    preview_mode = sample_mode()
    show_contact = can_view_holder_contact(request.user)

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

        if not show_contact:
            holder["email"] = ""
            holder["phone"] = ""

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

        if show_contact:
            holder.phone = holder.contact_number
        else:
            holder.email = ""
            holder.phone = ""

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
                "model": asset.model or asset.name or asset.unit_number,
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
        "can_view_contact": show_contact,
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


def _delete_stored_file_safe(storage, name):
    if storage and name and storage.exists(name):
        storage.delete(name)


def can_edit_holder(request):
    user = request.user
    return user.is_authenticated and user.is_account_active and not user.is_viewer_only and (
        sample_mode() or user.is_superadmin or user.has_role(Role.ASSIGNMENT_OFFICER)
    )


@login_required
@require_safe
def custodian_photo(request, pk):
    holder = get_object_or_404(Holder, pk=pk)
    if not holder.photo or not holder.photo.storage.exists(holder.photo.name):
        raise Http404("Photo not found")
    guessed, _ = mimetypes.guess_type(holder.photo.name)
    content_type = (
        guessed if guessed and guessed.startswith("image/") else "application/octet-stream"
    )
    response = FileResponse(holder.photo.open("rb"), content_type=content_type)
    response["Cache-Control"] = "private, max-age=300"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = "inline"
    return response


def _custody_acting_role(user):
    roles = user._role_cache()
    by_name = {role.name: role for role in roles}
    return by_name.get(Role.ASSIGNMENT_OFFICER) or by_name.get(Role.SUPER_ADMIN)


def sample_records(request):
    edits = request.session.get("custodian_sample_edits", {})
    rows = PREVIEW_CUSTODIANS + request.session.get("custodian_sample_additions", [])
    return [dict(row, **edits.get(str(row["pk"]), {})) for row in rows]


@login_required
@require_http_methods(["GET", "POST"])
def custodian_add(request):
    if not can_edit_holder(request):
        raise PermissionDenied

    form = HolderCreateForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
    )
    ministries = (
        sorted({record["ministry"] for record in sample_records(request) if record["ministry"]})
        if sample_mode()
        else list(
            Holder.objects.order_by("ministry")
            .values_list("ministry", flat=True).distinct()
        )
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        if sample_mode() and data.get("photo"):
            form.add_error("photo", "Photo uploads are not saved in preview mode.")
        elif sample_mode():
            records = sample_records(request)
            pk = max((record["pk"] for record in records), default=0) + 1
            additions = request.session.get("custodian_sample_additions", [])
            additions.append({
                "pk": pk,
                "name": f'{data["first_name"]} {data["last_name"]}',
                "initials": (data["first_name"][:1] + data["last_name"][:1]).upper(),
                "first_name": data["first_name"],
                "last_name": data["last_name"],
                "email": data["email"],
                "ministry": data["ministry"],
                "phone": data["contact_number"],
                "asset_count": 0,
                "created_at": timezone.now().timestamp(),
            })
            request.session["custodian_sample_additions"] = additions
            return redirect("custody:custodian_detail", pk=pk)
        else:
            with transaction.atomic():
                holder = form.save()
                log_activity(
                    action="holder.create",
                    entity="holder",
                    entity_id=holder.pk,
                    user=request.user,
                    role=_custody_acting_role(request.user),
                    details={"has_photo": True} if holder.photo else {},
                )
            pk = holder.pk
            return redirect("custody:custodian_detail", pk=pk)

    return render(request, "custody/custodian_add.html", {
        "form": form,
        "active_nav": "custodian",
        "ministry_choices": ministries,
    })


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
    old_photo_name = holder.photo.name if (not demo and holder.photo) else ""
    old_storage = holder.photo.storage if old_photo_name else None
    form = HolderForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        instance=holder,
        ministries=ministries,
    )
    if request.method == "POST" and form.is_valid():
        new_file_uploaded = "photo" in request.FILES
        remove_photo = bool(form.cleaned_data.get("remove_photo"))
        if demo and new_file_uploaded:
            form.add_error("photo", "Photo uploads are not saved in preview mode.")
        elif demo:
            data = form.cleaned_data
            edits = request.session.get("custodian_sample_edits", {}).copy()
            edits[str(pk)] = dict(first_name=data["first_name"], last_name=data["last_name"],
                name=f'{data["first_name"]} {data["last_name"]}',
                initials=(data["first_name"][:1]+data["last_name"][:1]).upper(),
                email=data["email"], phone=data["contact_number"], ministry=data["ministry"])
            request.session["custodian_sample_edits"] = edits
            return redirect("custody:custodian_detail", pk=pk)
        else:
            update_fields = ["first_name", "last_name", "email", "contact_number", "ministry"]
            if new_file_uploaded:
                holder.photo = request.FILES["photo"]
                update_fields.append("photo")
            elif remove_photo and old_photo_name:
                holder.photo = ""
                update_fields.append("photo")
            with transaction.atomic():
                holder.save(update_fields=update_fields)
                if (
                    old_photo_name
                    and (new_file_uploaded or remove_photo)
                    and old_photo_name != (holder.photo.name or "")
                ):
                    transaction.on_commit(
                        lambda name=old_photo_name, storage=old_storage: _delete_stored_file_safe(
                            storage, name
                        )
                    )
                log_activity(
                    action="holder.update",
                    entity="holder",
                    entity_id=holder.pk,
                    user=request.user,
                    role=_custody_acting_role(request.user),
                    details={"photo_changed": "photo" in update_fields},
                )
            return redirect("custody:custodian_detail", pk=pk)
    return render(request, "custody/custodian_edit.html", {
        "form": form,
        "holder": holder,
        "holder_pk": pk,
        "active_nav": "custodian",
        "initials": (holder.first_name[:1]+holder.last_name[:1]).upper(),
    })
