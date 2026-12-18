from django.db.models import Count, Q
from django.urls import NoReverseMatch, reverse

from accounts.models import Role
from assets.models import Asset
from integrity.services import can_view_activity


def build_user_notifications(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return []

    cleared_ids = set(request.session.get("cleared_notification_ids", []))
    assets = (
        Asset.objects.filter(is_archived=False)
        .filter(Q(status="unusable") | Q(condition__in=("damaged", "needs_repair")))
        .only("id", "unit_number", "model", "status", "condition")
        .order_by("-created_at", "unit_number")[:5]
    )

    items = []
    for asset in assets:
        notif_id = f"asset-{asset.pk}"
        if notif_id in cleared_ids:
            continue
        reason = (asset.condition or asset.status or "attention").replace("_", " ").title()
        try:
            url = reverse("assets:asset_detail", args=[asset.unit_number])
        except NoReverseMatch:
            url = reverse("assets:inventory")
        items.append({
            "id": notif_id,
            "title": f"{asset.model} ({asset.unit_number}) needs attention",
            "time": reason,
            "url": url,
        })
    return items


def notifications_context(request):
    items = build_user_notifications(request)
    return {
        "notifications": items,
        "unread_notifications": len(items),
        "can_view_activity": can_view_activity(getattr(request, "user", None)),
    }


def menu_context(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {
            "menu_user_roles": [],
            "menu_primary_role": "",
            "can_manage_locations": False,
            "menu_locations": [],
        }

    roles = list(user.roles.all())
    if user.is_viewer_only or not roles:
        roles = [{"name": "Viewer", "slug": "viewer"}]
    first = roles[0]
    primary_role = first.name if hasattr(first, "name") else first["name"]

    can_manage_locations = (
        user.is_active
        and not user.is_viewer_only
        and (user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER))
    )

    location_rows = (
        Asset.objects.filter(is_archived=False)
        .values("location")
        .annotate(count=Count("pk"))
        .order_by("-count", "location")
    )
    menu_locations = [
        {
            "name": (r["location"] or "").strip() or "Unassigned location",
            "count": r["count"],
            "search": ((r["location"] or "").strip() or "unassigned location").lower(),
        }
        for r in location_rows
    ]

    return {
        "menu_user_roles": roles,
        "menu_primary_role": primary_role,
        "can_manage_locations": can_manage_locations,
        "menu_locations": menu_locations,
    }
