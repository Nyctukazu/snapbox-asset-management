from datetime import datetime, timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.models import Role
from assets.models import Asset
from core.context_processors import build_user_notifications
from core.shell import is_mobile_shell
from core.views.admin import _sparkline_points
from custody.models import Holder
from custody.services import can_view_holder_contact
from integrity.models import ActivityLog


ROLE_KINDS = {
    "Inventory Manager": "inventory-manager",
    "Assignment Officer": "assignment-officer",
}

KNOWN_CHIPS = {"available", "checked_out", "needs_repair", "unusable", "damaged", "good"}

ACTION_LABELS = {
    "custody.checkout": "Checked out an asset",
    "custody.checkin": "Checked in an asset",
    "asset.verify": "Verified an asset in place",
    "asset.audit": "Audited an asset",
    "asset.update": "Updated asset details",
    "asset.register": "Registered a new asset",
    "asset.move": "Moved an asset",
}


def _role_chips(user):
    """Operational roles only. Admin roles stay hidden here and live behind
    Admin Mode. Everyone is at least a Viewer."""
    if user.is_viewer_only:
        return [{"label": "Viewer", "kind": "viewer"}]
    chips = [
        {"label": r.name, "kind": ROLE_KINDS.get(r.name, "viewer")}
        for r in user.roles.filter(is_admin=False)
    ]
    return chips or [{"label": "Viewer", "kind": "viewer"}]


def _greeting(now=None):
    hour = (now or timezone.localtime()).hour
    if hour < 12:
        return "Good morning"
    if hour < 18:
        return "Good afternoon"
    return "Good evening"


def _asset_icon(name):
    lower = (name or "").lower()
    for needle, icon in (
        ("tripod", "tripod"),
        ("camera", "camera"),
        ("dslr", "camera"),
        ("phone", "phone"),
        ("samsung", "phone"),
        ("iphone", "phone"),
        ("mic", "mic"),
        ("projector", "projector"),
        ("chair", "chair"),
        ("laptop", "laptop"),
        ("macbook", "laptop"),
        ("speaker", "speaker"),
        ("monitor", "monitor"),
        ("television", "monitor"),
    ):
        if needle in lower:
            return icon
    return "inventory"


def _format_asset_row(asset):
    return {
        "name": asset.model,
        "tag": asset.unit_number,
        "code": asset.unit_number,
        "icon": _asset_icon(asset.model),
        "location": asset.location or "",
        "chips": [c for c in (asset.status, asset.condition) if c in KNOWN_CHIPS],
    }


def _build_heatmap(now):
    """10 weeks x 7 days of verification/audit activity. Level 0-4."""
    today = timezone.localdate(now)
    start_day = today - timedelta(days=69)
    start_dt = timezone.make_aware(
        timezone.datetime.combine(start_day, timezone.datetime.min.time()),
        timezone.get_current_timezone(),
    )
    counts = {}
    for logged_at in ActivityLog.objects.filter(
        action__in=("asset.verify", "asset.audit"),
        logged_at__gte=start_dt,
    ).values_list("logged_at", flat=True):
        day = timezone.localdate(logged_at)
        counts[day] = counts.get(day, 0) + 1

    weeks = []
    for week_idx in range(10):
        week = []
        for day_idx in range(7):
            day = start_day + timedelta(days=week_idx * 7 + day_idx)
            n = counts.get(day, 0)
            level = 0 if n == 0 else 1 if n == 1 else 2 if n == 2 else 3 if n <= 4 else 4
            week.append(level)
        weeks.append(week)
    return weeks


def _build_utilization(now, total_assets, current_checked_out):
    """Last 6 months asset utilization bars backed by checkout logs + live state."""
    local_now = timezone.localtime(now)
    months = []
    year, month = local_now.year, local_now.month
    for offset in range(5, -1, -1):
        m = month - offset
        y = year
        while m <= 0:
            m += 12
            y -= 1
        months.append((y, m, timezone.datetime(y, m, 1).strftime("%b")))

    first_y, first_m, _ = months[0]
    start_dt = timezone.make_aware(
        timezone.datetime(first_y, first_m, 1),
        timezone.get_current_timezone(),
    )
    checkout_counts = {}
    for logged_at in ActivityLog.objects.filter(
        action="custody.checkout",
        logged_at__gte=start_dt,
    ).values_list("logged_at", flat=True):
        local_dt = timezone.localtime(logged_at)
        key = (local_dt.year, local_dt.month)
        checkout_counts[key] = checkout_counts.get(key, 0) + 1

    live_pct = round(current_checked_out / total_assets * 100) if total_assets else 0
    bars = []
    for i, (y, m, label) in enumerate(months):
        is_current = i == len(months) - 1
        if is_current:
            pct = live_pct
        elif total_assets:
            pct = min(100, round(checkout_counts.get((y, m), 0) / total_assets * 100))
        else:
            pct = 0
        bars.append({
            "month": label,
            "pct": pct,
            "height": max(8, round(pct * 1.2)) if pct > 0 else 4,
            "current": is_current,
        })

    avg = round(sum(b["pct"] for b in bars) / len(bars)) if bars else 0
    prev_pct = bars[-2]["pct"] if len(bars) >= 2 else 0
    diff = bars[-1]["pct"] - prev_pct
    prev_label = bars[-2]["month"] if len(bars) >= 2 else "last month"
    delta = f"{'+' if diff >= 0 else ''}{diff}% vs {prev_label}"
    return {"average": avg, "delta": delta, "bars": bars}


def _status_breakdown(available, checked_out, attention, total):
    pct = lambda n: round(n / total * 100) if total else 0  # noqa: E731
    p1 = pct(available)
    p2 = min(100, p1 + pct(checked_out))
    return {
        "total": total,
        "rows": [
            {"key": "available", "label": "Available", "count": available, "pct": p1},
            {"key": "checked-out", "label": "Checked out", "count": checked_out, "pct": pct(checked_out)},
            {"key": "attention", "label": "Attention", "count": attention, "pct": pct(attention)},
        ],
        "stop1": p1,
        "stop2": p2,
    }


def _build_activity_entries(logs, *, show_contact=False):
    logs = list(logs)
    asset_ids = {log.entity_id for log in logs if log.entity == "asset"}
    holder_ids = {
        log.details.get("holder_id") or log.holder_id
        for log in logs
        if (log.details or {}).get("holder_id") or log.holder_id
    }
    assets_by_pk = Asset.objects.in_bulk(asset_ids)
    holders_by_pk = Holder.objects.in_bulk(holder_ids)

    entries = []
    for log in logs:
        details = log.details or {}
        holder_id = details.get("holder_id") or log.holder_id
        holder = holders_by_pk.get(holder_id)
        asset = assets_by_pk.get(log.entity_id) if log.entity == "asset" else None

        custodian = None
        if holder is not None:
            full_name = f"{holder.first_name} {holder.last_name}".strip()
            initials = f"{holder.first_name[:1]}{holder.last_name[:1]}".upper() or "SB"
            if show_contact:
                meta_parts = [p for p in (holder.ministry, holder.contact_number) if p]
                email = holder.email
            else:
                meta_parts = [holder.ministry] if holder.ministry else []
                email = ""
            custodian = {
                "initials": initials,
                "name": full_name,
                "email": email,
                "meta": " · ".join(meta_parts),
            }

        actor_name = ""
        if log.user_id and log.user is not None:
            actor_name = log.user.full_name or "Staff"
        base_title = ACTION_LABELS.get(
            log.action, log.action.replace(".", " ").replace("_", " ").capitalize()
        )
        if custodian and log.action in ("custody.checkout", "custody.checkin"):
            title = f"{base_title} ({custodian['name']})"
        elif actor_name:
            title = f"{actor_name}: {base_title}"
        else:
            title = base_title

        local_dt = timezone.localtime(log.logged_at)
        entries.append({
            "time": local_dt.strftime("%b %d · %I:%M %p").lstrip("0"),
            "title": title,
            "custodian": custodian,
            "assets": [_format_asset_row(asset)] if asset is not None else [],
        })
    return entries


@login_required
def home(request):
    user = request.user
    now = timezone.now()

    active_assets = Asset.objects.filter(is_archived=False)
    total = active_assets.count()
    available = active_assets.filter(status="available").count()
    checked_out = active_assets.filter(status="checked_out").count()
    attention_qs = active_assets.filter(
        Q(status="unusable") | Q(condition__in=("damaged", "needs_repair"))
    )
    attention = attention_qs.count()

    # Lean mobile field companion: skip heavy heatmap/utilization/sparkline/activity queries.
    if is_mobile_shell(request):
        can_act = user.is_active and not user.is_viewer_only
        return render(
            request,
            "core/home_mobile.html",
            {
                "active_nav": "home",
                "greeting": _greeting(now),
                "display_name": user.first_name or user.email,
                "roles": _role_chips(user),
                "can_use_admin_mode": user.can_enter_admin_mode,
                "can_checkout_checkin_ui": can_act
                and (user.is_superadmin or user.has_role(Role.ASSIGNMENT_OFFICER)),
                "can_verify_ui": can_act
                and (user.is_superadmin or user.has_role(Role.INVENTORY_MANAGER)),
                "kpis": {
                    "total": total,
                    "available": available,
                    "checked_out": checked_out,
                    "attention": attention,
                },
            },
        )

    stored = active_assets.filter(status="stored").count()
    damaged_count = active_assets.filter(condition="damaged").count()
    repair_count = active_assets.filter(condition="needs_repair").count()
    new_assets_7d = active_assets.filter(created_at__gte=now - timedelta(days=7)).count()
    active_holders_count = (
        Holder.objects.filter(
            assignments__returned_at__isnull=True,
            assignments__asset__is_archived=False,
        )
        .distinct()
        .count()
    )

    local_today = timezone.localdate(now)
    day_dates = [local_today - timedelta(days=offset) for offset in range(6, -1, -1)]
    start_7d = timezone.make_aware(
        datetime.combine(day_dates[0], datetime.min.time()),
        timezone.get_current_timezone(),
    )
    asset_created_dates = [
        timezone.localdate(ts) for ts in active_assets.values_list("created_at", flat=True)
    ]
    total_series = [
        sum(1 for created_day in asset_created_dates if created_day <= d)
        for d in day_dates
    ]

    daily_events = {d: {"available_in": 0, "checkout": 0, "problem": 0} for d in day_dates}
    for action, logged_at in ActivityLog.objects.filter(
        action__in=("custody.checkin", "label.encode", "custody.checkout", "asset.report_problem"),
        logged_at__gte=start_7d,
    ).values_list("action", "logged_at"):
        day = timezone.localdate(logged_at)
        if day not in daily_events:
            continue
        if action in ("custody.checkin", "label.encode"):
            daily_events[day]["available_in"] += 1
        elif action == "custody.checkout":
            daily_events[day]["checkout"] += 1
        elif action == "asset.report_problem":
            daily_events[day]["problem"] += 1

    available_series = [
        available if d == local_today else daily_events[d]["available_in"]
        for d in day_dates
    ]
    checkout_series = [daily_events[d]["checkout"] for d in day_dates]
    if checked_out > 0 and max(checkout_series) == 0:
        checkout_series = [checked_out] * len(day_dates)
    attention_series = [daily_events[d]["problem"] for d in day_dates]
    if attention > 0 and max(attention_series) == 0:
        attention_series = [attention] * len(day_dates)

    if new_assets_7d and stored:
        total_meta = f"+{new_assets_7d} this week · {stored} stored"
    elif new_assets_7d:
        total_meta = f"+{new_assets_7d} added this week"
    elif stored:
        total_meta = f"{stored} stored · {available + checked_out} deployed"
    elif total:
        total_meta = "All assets deployed"
    else:
        total_meta = "No assets registered"

    avail_pct = round(available / total * 100) if total else 0
    if available:
        avail_meta = f"{avail_pct}% ready for checkout"
    elif stored:
        avail_meta = f"None ready · {stored} stored"
    else:
        avail_meta = "None ready for checkout"

    if checked_out == 0:
        checkout_meta = "No active checkouts"
    elif active_holders_count:
        checkout_meta = f"With {active_holders_count} custodian{'s' if active_holders_count != 1 else ''}"
    else:
        checkout_meta = f"{round(checked_out / total * 100)}% of inventory" if total else "Checked out"

    if attention == 0:
        attention_meta, attention_tone = "All assets in good shape", "pass"
    elif damaged_count and repair_count:
        attention_meta, attention_tone = f"{repair_count} repair · {damaged_count} damaged", "error"
    elif damaged_count:
        attention_meta, attention_tone = f"{damaged_count} damaged beyond repair", "error"
    elif repair_count:
        attention_meta, attention_tone = f"{repair_count} need{'s' if repair_count == 1 else ''} repair", "warn"
    else:
        attention_meta, attention_tone = f"{attention} marked unusable", "warn"

    inventory_url = reverse("assets:inventory")
    kpi_cards = [
        {
            "key": "total",
            "value": total,
            "label": "Total Assets",
            "meta": total_meta,
            "meta_tone": "pass" if new_assets_7d else "muted",
            "sparkline_points": _sparkline_points(total_series),
            "href": inventory_url,
            "has_warning": False,
        },
        {
            "key": "available",
            "value": available,
            "label": "Available",
            "meta": avail_meta,
            "meta_tone": "pass" if available else "muted",
            "sparkline_points": _sparkline_points(available_series),
            "href": f"{inventory_url}?status=available",
            "has_warning": False,
        },
        {
            "key": "checked_out",
            "value": checked_out,
            "label": "Checked Out",
            "meta": checkout_meta,
            "meta_tone": "warn" if checked_out else "muted",
            "sparkline_points": _sparkline_points(checkout_series),
            "href": f"{inventory_url}?status=checked_out",
            "has_warning": False,
        },
        {
            "key": "attention",
            "value": attention,
            "label": "Needs Attention",
            "meta": attention_meta,
            "meta_tone": attention_tone,
            "sparkline_points": _sparkline_points(attention_series),
            "href": f"{inventory_url}?condition=needs_repair",
            "has_warning": attention > 0,
        },
    ]

    kpis = {
        "total": total,
        "available": available,
        "checked_out": checked_out,
        "attention": attention,
    }
    health_pct = round((total - attention) / total * 100) if total else 100

    verified_cutoff = now - timedelta(days=90)
    audit_covered = active_assets.filter(last_verified_at__gte=verified_cutoff).count()
    audit_pct = round(audit_covered / total * 100) if total else 0

    due_cutoff = now - timedelta(days=60)
    due_qs = active_assets.filter(
        Q(last_verified_at__isnull=True) | Q(last_verified_at__lt=due_cutoff)
    )
    verification_total = due_qs.count()
    room_rows = list(
        due_qs.values("location")
        .annotate(count=Count("pk"))
        .order_by("-count", "location")[:4]
    )
    top_room_count = max((r["count"] for r in room_rows), default=0)
    verification_due = [
        {
            "name": (r["location"] or "").strip() or "Unassigned location",
            "count": r["count"],
            "width": round(r["count"] / top_room_count * 100) if top_room_count else 0,
        }
        for r in room_rows
    ]

    needs_attention = [
        _format_asset_row(a)
        for a in attention_qs.order_by("-created_at", "unit_number")[:5]
    ]

    recent_logs = (
        ActivityLog.objects.select_related("user")
        .exclude(
            Q(entity="account")
            | Q(action__startswith="account.")
            | Q(action__startswith="auth.")
        )
        .order_by("-logged_at", "-pk")[:5]
    )
    audit_logs = (
        ActivityLog.objects.select_related("user")
        .filter(action__in=("asset.verify", "asset.audit"))
        .order_by("-logged_at", "-pk")[:5]
    )
    show_contact = can_view_holder_contact(user)

    context = {
        "active_nav": "home",
        "greeting": _greeting(now),
        "display_name": user.first_name or user.email,
        "roles": _role_chips(user),
        # Admin Mode itself re-checks this and requires email verification.
        "can_use_admin_mode": user.can_enter_admin_mode,
        "kpis": kpis,
        "kpi_cards": kpi_cards,
        "health_pct": health_pct,
        "audit": {
            "percent": audit_pct,
            "covered": audit_covered,
            "days": 90,
            "heatmap": _build_heatmap(now),
        },
        "status": _status_breakdown(available, checked_out, attention, total),
        "utilization": _build_utilization(now, total, checked_out),
        "verification_due": verification_due,
        "verification_total": verification_total,
        "needs_attention": needs_attention,
        "recent_activity": _build_activity_entries(recent_logs, show_contact=show_contact),
        "audit_activity": _build_activity_entries(audit_logs, show_contact=show_contact),
    }
    return render(request, "core/home.html", context)


@login_required
def menu(request):
    """Mobile menu page. On desktop the same menu is the sidebar (see base layout)."""
    user_roles = list(request.user.roles.all())
    if request.user.is_viewer_only or not user_roles:
        user_roles = [{"name": "Viewer", "slug": "viewer"}]
    return render(
        request,
        "core/menu.html",
        {"active_nav": "menu", "user_roles": user_roles},
    )


_MOBILE_MENU_SUBVIEWS = {
    "profile": "core/partials/menu/profile_view.html",
    "security": "core/partials/menu/security_view.html",
    "notifications": "core/partials/menu/notifications_view.html",
    "about": "core/partials/menu/about_view.html",
    "privacy": "core/partials/menu/privacy_policy_view.html",
    "help": "core/partials/menu/help_center_view.html",
}


@login_required
@require_GET
def menu_subview(request, section):
    """On-demand HTMX partial for mobile Account & Support menu subviews."""
    template_name = _MOBILE_MENU_SUBVIEWS.get((section or "").strip().lower())
    if not template_name:
        raise Http404("Menu section not found.")
    user_roles = list(request.user.roles.all())
    if request.user.is_viewer_only or not user_roles:
        user_roles = [{"name": "Viewer", "slug": "viewer"}]
    return render(
        request,
        template_name,
        {"user_roles": user_roles},
    )


@login_required
@require_POST
def mark_notifications_seen(request):
    seen = set(request.session.get("seen_notification_ids", []))
    single_id = (request.POST.get("notification_id") or "").strip()
    if single_id:
        seen.add(single_id)
    else:
        seen.update(item["id"] for item in build_user_notifications(request))
    request.session["seen_notification_ids"] = sorted(seen)
    return HttpResponse(status=204)


@login_required
@require_POST
def clear_notifications(request):
    current_ids = [item["id"] for item in build_user_notifications(request)]
    cleared = set(request.session.get("cleared_notification_ids", []))
    seen = set(request.session.get("seen_notification_ids", []))
    cleared.update(current_ids)
    seen.update(current_ids)
    request.session["cleared_notification_ids"] = sorted(cleared)
    request.session["seen_notification_ids"] = sorted(seen)
    return HttpResponse(status=204)
