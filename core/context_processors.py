from django.db.models import Count, Q
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.functional import SimpleLazyObject

from accounts.models import Role, User
from assets.models import Asset
from assets.services import list_categories_with_counts, list_locations_with_counts
from core.models import NavSeenCursor
from core.shell import SHELL_DESKTOP, SHELL_MOBILE, is_htmx_page_swap, is_mobile_shell
from integrity.services import (
    can_view_activity,
    count_activity_updates_since,
    count_unreviewed_system_anomalies,
    count_unreviewed_user_suspicious,
)

VIEW_TO_SEEN_NAV_KEY = {
    "core:home": ("home",),
    "assets:inventory": ("inventory",),
    "assets:asset_detail": ("inventory",),
    "assets:asset_create": ("inventory",),
    "custody:custodian": ("custodians",),
    "custody:custodian_add": ("custodians",),
    "operations:field_custody": ("inventory", "custodians"),
    "core:menu": ("menu",),
    "core:admin_dashboard": ("admin_dashboard",),
}

_INVENTORY_BADGE_ACTIONS = (
    "asset.register",
    "asset.create",
    "asset.update",
    "asset.audit",
    "asset.condition",
    "asset.verify",
    "custody.checkout",
    "custody.checkin",
    "category.create",
)

_CUSTODIAN_BADGE_ACTIONS = (
    "holder.create",
    "holder.update",
    "custody.checkout",
    "custody.checkin",
)

_MENU_BADGE_ACTIONS = ("category.create", "category.update", "category.delete")


def _format_badge(count: int) -> str:
    if count <= 0:
        return ""
    if count > 99:
        return "99+"
    return str(count)


def _is_admin_route(request, view_name: str) -> bool:
    if getattr(request, "admin_session", None) is not None:
        return True
    if view_name in (
        "core:admin_dashboard",
        "accounts:admin_users",
        "accounts:admin_user_detail",
        "integrity:admin_system_activity",
        "integrity:admin_anomaly_detail",
    ):
        return True
    path = getattr(request, "path", "") or ""
    return path.startswith(("/admin", "/accounts/admin/", "/integrity/admin/"))


def nav_badges_context(request):
    """Compute numeric navigation badges (seen-dismissible vs resolution-gated)."""
    empty_badges = {
        "home": 0,
        "inventory": 0,
        "custodians": 0,
        "inventory_mobile": 0,
        "activity": 0,
        "menu": 0,
        "admin_dashboard": 0,
        "admin_users": 0,
        "admin_activity": 0,
        "field_alerts": 0,
    }
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return {
            "nav_badges": empty_badges,
            "nav_badge_labels": {k: "" for k in empty_badges},
        }

    resolver_match = getattr(request, "resolver_match", None)
    view_name = getattr(resolver_match, "view_name", "") or ""
    if view_name == "accounts:admin_session_status":
        return {
            "nav_badges": empty_badges,
            "nav_badge_labels": {k: "" for k in empty_badges},
        }

    is_htmx_fragment = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Boosted") != "true"
    )
    now_dt = timezone.now()
    seen_keys = VIEW_TO_SEEN_NAV_KEY.get(view_name, ())

    if is_htmx_fragment:
        # Advance seen cursors on top-level HTMX tab swaps (e.g. mobile Field/Custody/Menu)
        # so badges clear cleanly without paying for full-nav badge queries.
        if request.method == "GET" and seen_keys and is_htmx_page_swap(request):
            NavSeenCursor.objects.bulk_create(
                [
                    NavSeenCursor(user=user, nav_key=key, seen_at=now_dt)
                    for key in seen_keys
                ],
                update_conflicts=True,
                unique_fields=["user", "nav_key"],
                update_fields=["seen_at"],
            )
        # Keep the mobile Field Home "Admin Alerts" status card accurate on HTMX swaps.
        if (
            view_name == "core:home"
            and is_htmx_page_swap(request)
            and is_mobile_shell(request)
            and user.can_enter_admin_mode
        ):
            badges = dict(empty_badges)
            badges["field_alerts"] = count_unreviewed_system_anomalies()
            return {
                "nav_badges": badges,
                "nav_badge_labels": {k: _format_badge(v) for k, v in badges.items()},
            }
        return {
            "nav_badges": empty_badges,
            "nav_badge_labels": {k: "" for k in empty_badges},
        }

    if request.method == "GET" and seen_keys:
        NavSeenCursor.objects.bulk_create(
            [
                NavSeenCursor(user=user, nav_key=key, seen_at=now_dt)
                for key in seen_keys
            ],
            update_conflicts=True,
            unique_fields=["user", "nav_key"],
            update_fields=["seen_at"],
        )

    cursors = dict(
        NavSeenCursor.objects.filter(user=user).values_list("nav_key", "seen_at")
    )
    default_since = user.last_login or user.created_at
    include_account = user.can_enter_admin_mode

    home_count = count_activity_updates_since(
        cursors.get("home") or default_since,
        exclude_prefixes=("auth.", "admin_mode.", "activity."),
        include_account_events=include_account,
    )
    inventory_count = count_activity_updates_since(
        cursors.get("inventory") or default_since,
        actions=_INVENTORY_BADGE_ACTIONS,
    )
    custodians_count = count_activity_updates_since(
        cursors.get("custodians") or default_since,
        actions=_CUSTODIAN_BADGE_ACTIONS,
    )
    mobile_shell = is_mobile_shell(request)
    menu_count = (
        0
        if mobile_shell
        else count_activity_updates_since(
            cursors.get("menu") or default_since,
            actions=_MENU_BADGE_ACTIONS,
        )
    )
    # On mobile shell, admin roles see the read-only Alerts tab instead of Activity.
    skip_user_activity_badge = mobile_shell and user.can_enter_admin_mode
    activity_count = (
        count_unreviewed_user_suspicious(user)
        if (can_view_activity(user) and not skip_user_activity_badge)
        else 0
    )

    admin_dashboard_count = 0
    admin_users_count = 0
    admin_activity_count = 0
    if user.can_enter_admin_mode and _is_admin_route(request, view_name):
        admin_dashboard_count = count_activity_updates_since(
            cursors.get("admin_dashboard") or default_since,
            exclude_prefixes=("auth.login", "auth.logout", "admin_mode.enter", "admin_mode.exit"),
        )
        admin_users_count = User.objects.filter(
            account_status=User.STATUS_PENDING, email_verified=True
        ).count()
        admin_activity_count = count_unreviewed_system_anomalies()

    # Mobile field shell: admin roles get a read-only alerts badge (presentation only;
    # the alerts view re-checks the admin role server-side).
    field_alerts_count = 0
    if user.can_enter_admin_mode and mobile_shell:
        field_alerts_count = (
            admin_activity_count
            if admin_activity_count
            else count_unreviewed_system_anomalies()
        )

    badges = {
        "home": home_count,
        "inventory": inventory_count,
        "custodians": custodians_count,
        "inventory_mobile": inventory_count + custodians_count,
        "activity": activity_count,
        "menu": menu_count,
        "admin_dashboard": admin_dashboard_count,
        "admin_users": admin_users_count,
        "admin_activity": admin_activity_count,
        "field_alerts": field_alerts_count,
    }
    return {
        "nav_badges": badges,
        "nav_badge_labels": {k: _format_badge(v) for k, v in badges.items()},
    }


def build_user_notifications(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return []

    cleared_ids = set(request.session.get("cleared_notification_ids", []))
    cleared_asset_pks = [
        int(cid[6:])
        for cid in cleared_ids
        if isinstance(cid, str) and cid.startswith("asset-") and cid[6:].isdigit()
    ]
    seen_ids = set(request.session.get("seen_notification_ids", []))
    assets_qs = (
        Asset.objects.filter(is_archived=False)
        .filter(Q(status="unusable") | Q(condition__in=("damaged", "needs_repair")))
        .only("id", "unit_number", "model", "status", "condition")
        .order_by("-created_at", "unit_number")
    )
    if cleared_asset_pks:
        assets_qs = assets_qs.exclude(pk__in=cleared_asset_pks)
    assets = assets_qs[:5]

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
            "is_read": notif_id in seen_ids,
        })
    return items


def notifications_context(request):
    is_htmx_fragment = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Boosted") != "true"
    )
    if is_htmx_fragment:
        return {
            "notifications": [],
            "unread_notifications": 0,
            "can_view_activity": can_view_activity(getattr(request, "user", None)),
        }
    items = build_user_notifications(request)
    return {
        "notifications": items,
        "unread_notifications": sum(1 for item in items if not item["is_read"]),
        "can_view_activity": can_view_activity(getattr(request, "user", None)),
    }


def menu_context(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {
            "menu_user_roles": [],
            "menu_primary_role": "",
            "can_manage_locations": False,
            "can_manage_categories": False,
            "menu_locations": [],
            "menu_categories": [],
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

    return {
        "menu_user_roles": roles,
        "menu_primary_role": primary_role,
        "can_manage_locations": can_manage_locations,
        "can_manage_categories": can_manage_locations,
        # Lazy: only queried when a template actually renders master-data tables
        # (desktop sidebar panels / full menu). The lean mobile shell never pays for them.
        "menu_locations": SimpleLazyObject(list_locations_with_counts),
        "menu_categories": SimpleLazyObject(list_categories_with_counts),
    }


def client_shell_context(request):
    """Expose the presentation shell to templates. NEVER use it for authorization."""
    shell = getattr(request, "client_shell", SHELL_DESKTOP)
    page_swap = is_htmx_page_swap(request)
    return {
        "client_shell": shell,
        "is_mobile_shell": shell == SHELL_MOBILE,
        "is_htmx_page_swap": page_swap,
        "app_base_template": (
            "htmx_fragment_base.html" if page_swap else "base.html"
        ),
    }
