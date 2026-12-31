import csv
from datetime import date, datetime, timedelta

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from assets.models import Asset
from custody.models import Holder
from custody.services import can_view_holder_contact
from integrity.models import ActivityLog, ActivityReview
from integrity.services import (
    ADMIN_GOVERNANCE_ACTIONS,
    can_export_activity,
    can_view_account_activity,
    can_view_activity,
    log_activity,
)


ACTION_LABELS = {
    "auth.login": ("Log in", "Account"),
    "auth.login_failed": ("Failed login attempt", "Account"),
    "auth.logout": ("Log out", "Account"),
    "auth.password_reset": ("Password reset", "Account"),
    "auth.password_change": ("Password changed", "Account"),
    "admin_mode.enter": ("Entered Admin Mode", "Account"),
    "admin_mode.exit": ("Exited Admin Mode", "Account"),
    "account.profile.update": ("Updated profile", "Account"),
    "category.create": ("Created a category", "Asset"),
    "category.update": ("Updated a category", "Asset"),
    "category.delete": ("Deleted a category", "Asset"),
    "asset.register": ("Registered a new asset", "Asset"),
    "asset.create": ("Encoded a new asset", "Asset"),
    "asset.update": ("Updated asset", "Asset"),
    "asset.audit": ("Audited asset", "Audit"),
    "holder.create": ("Added a new custodian", "Custodian"),
    "holder.update": ("Updated custodian", "Custodian"),
    "custody.checkout": ("Checked out an asset", "Checkout"),
    "custody.checkin": ("Returned an asset", "Check-in"),
    "activity.review": ("Marked alert reviewed", "Audit"),
    "activity.unreview": ("Restored critical alert", "Audit"),
}


def _initials(name):
    parts = [p for p in (name or "").split() if p]
    if not parts:
        return "SB"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return f"{parts[0][0]}{parts[-1][0]}".upper()


def _thumb_kind(category_name):
    cat = (category_name or "").lower()
    if "camera" in cat or "photo" in cat or "video" in cat:
        return "camera"
    if "monitor" in cat or "display" in cat or "screen" in cat:
        return "monitor"
    return "photo"


def _status_chip(status):
    s = (status or "Available").strip()
    lower = s.lower()
    if "check" in lower or "out" in lower:
        return {"label": "Checked Out", "variant": "checked-out", "icon": "swap"}
    return {"label": s, "variant": "available", "icon": "check-light"}


def _condition_chip(condition):
    c = (condition or "Good").strip()
    lower = c.lower()
    if "repair" in lower or "damage" in lower or "attention" in lower:
        return {"label": c, "variant": "needs-repair", "icon": "wrench"}
    return {"label": c, "variant": "good", "icon": "check"}


def _asset_card_data(asset):
    subtitle = asset.unit_number
    if asset.location:
        subtitle = f"{asset.unit_number} · {asset.location}"
    return {
        "id": asset.pk,
        "name": asset.model,
        "unit_number": asset.unit_number,
        "subtitle": subtitle,
        "thumb": _thumb_kind(asset.category.name if asset.category_id else ""),
        "status_chip": _status_chip(asset.status),
        "condition_chip": _condition_chip(asset.condition),
    }


def _holder_card_data(holder, *, show_email=False, show_contact=False):
    full_name = f"{holder.first_name} {holder.last_name}".strip()
    if show_contact:
        contact = holder.email if show_email else holder.contact_number
        parts = [p for p in (holder.ministry, contact) if p]
        if show_email:
            parts = [p for p in (holder.email, holder.ministry) if p]
        email = holder.email
        contact_number = holder.contact_number
    else:
        parts = [holder.ministry] if holder.ministry else []
        email = ""
        contact_number = ""
    return {
        "id": holder.pk,
        "name": full_name,
        "initials": _initials(full_name),
        "subtitle": " · ".join(parts),
        "ministry": holder.ministry,
        "email": email,
        "contact_number": contact_number,
    }


def _parse_selected_date(raw_value):
    if raw_value:
        try:
            return date.fromisoformat(raw_value.strip())
        except ValueError:
            pass
    return timezone.localdate()


def _format_date_label(d, today):
    formatted = f"{d.strftime('%a, %b')} {d.day}, {d.year}"
    if d == today:
        return f"Today · {d.strftime('%b')} {d.day}, {d.year}"
    return formatted


def _build_date_window(selected_date, radius=30):
    today = timezone.localdate()
    days = []
    for offset in range(-radius, radius + 1):
        d = selected_date + timedelta(days=offset)
        days.append({
            "iso": d.isoformat(),
            "weekday": d.strftime("%a"),
            "day": d.day,
            "month_name": d.strftime("%B"),
            "year_num": d.strftime("%Y"),
            "is_selected": d == selected_date,
            "is_today": d == today,
            "distance": min(abs(offset), 3),
            "full_label": _format_date_label(d, today),
        })
    return days


def _build_week_days(selected_date):
    return _build_date_window(selected_date)


def _activity_acting_role(user):
    roles = user._role_cache()
    for role in roles:
        if role.is_admin:
            return role
    return roles[0] if roles else None


def _serialize_real_logs(logs, *, show_contact=False, burst_ids=None):
    if not logs:
        return []

    asset_ids = set()
    holder_ids = set()
    for log in logs:
        details = log.details or {}
        if log.entity == "asset":
            asset_ids.add(log.entity_id)
        elif log.entity == "holder":
            holder_ids.add(log.entity_id)
        for aid in details.get("asset_ids", []):
            asset_ids.add(aid)
        if details.get("asset_id"):
            asset_ids.add(details["asset_id"])
        if log.holder_id:
            holder_ids.add(log.holder_id)
        if details.get("holder_id"):
            holder_ids.add(details["holder_id"])

    assets_by_id = {
        a.pk: a for a in Asset.objects.select_related("category").filter(pk__in=asset_ids)
    }
    holders_by_id = {
        h.pk: h for h in Holder.objects.filter(pk__in=holder_ids)
    }
    reviewed_pks = set(
        ActivityReview.objects.filter(
            activity_log_id__in=[log.pk for log in logs]
        ).values_list("activity_log_id", flat=True)
    )

    if burst_ids is None:
        audit_logs = [
            l for l in logs if l.action in ("asset.audit", "asset.condition", "asset.update")
        ]
        burst_ids = set()
        for log in audit_logs:
            window = [
                other for other in audit_logs
                if other.user_id == log.user_id
                and abs((other.logged_at - log.logged_at).total_seconds()) <= 120
            ]
            if len(window) >= 3:
                for item in window:
                    burst_ids.add(item.pk)

    events = []
    for log in logs:
        details = log.details or {}
        local_dt = timezone.localtime(log.logged_at)
        time_str = local_dt.strftime("%I:%M").lstrip("0") or "12:00"
        ampm = local_dt.strftime("%p")

        actor_name = (
            log.user.full_name or "Staff"
            if log.user_id
            else f"Holder #{log.holder_id}"
        )
        default_title, default_tag = ACTION_LABELS.get(
            log.action, (log.action.replace(".", " ").title(), log.entity.title())
        )
        title = details.get("title") or default_title
        tag = details.get("tag") or default_tag
        description = details.get("description") or f"{actor_name} performed {default_title.lower()}."

        linked_people = []
        linked_assets = []

        h_id = details.get("holder_id") or (log.entity_id if log.entity == "holder" else log.holder_id)
        if h_id and h_id in holders_by_id:
            linked_people.append(
                _holder_card_data(
                    holders_by_id[h_id],
                    show_email=(log.action == "holder.create"),
                    show_contact=show_contact,
                )
            )

        a_ids = list(details.get("asset_ids", []))
        if details.get("asset_id") and details["asset_id"] not in a_ids:
            a_ids.append(details["asset_id"])
        if log.entity == "asset" and log.entity_id not in a_ids:
            a_ids.append(log.entity_id)

        for aid in a_ids:
            if aid in assets_by_id:
                linked_assets.append(_asset_card_data(assets_by_id[aid]))

        off_hours = log.action == "custody.checkout" and (local_dt.hour < 8 or local_dt.hour >= 18)
        is_burst = log.pk in burst_ids
        is_critical = bool(details.get("critical")) or off_hours or is_burst

        alert_title = details.get("alert_title")
        alert_description = details.get("alert_description")
        alert_tags = details.get("alert_tags") or []

        if is_critical and not alert_title:
            if off_hours:
                alert_title = "Asset checked out before office hours"
                asset_label = linked_assets[0]["name"] if linked_assets else f"Asset #{log.entity_id}"
                person_label = linked_people[0]["name"] if linked_people else "custodian"
                alert_description = f"{asset_label} was assigned to {person_label} by {actor_name}."
                unit_tag = linked_assets[0]["unit_number"] if linked_assets else f"#{log.entity_id}"
                alert_tags = ["Checkout", unit_tag]
            elif is_burst:
                alert_title = "Multiple asset conditions changed"
                alert_description = "Multiple assets were audited in less than two minutes by the same account."
                alert_tags = ["Bulk audit", f"{len(linked_assets) or 3} assets"]
            else:
                alert_title = title
                alert_description = description
                alert_tags = [tag]

        events.append({
            "id": str(log.pk),
            "is_real": True,
            "is_reviewed": log.pk in reviewed_pks,
            "time_str": time_str,
            "ampm": ampm,
            "full_timestamp": local_dt.strftime("%b %d, %Y · %I:%M %p"),
            "title": title,
            "tag": tag,
            "description": description,
            "is_critical": is_critical,
            "actor_name": actor_name,
            "role_name": log.role.name if log.role_id else "System",
            "hash_short": log.entry_hash[:12],
            "prev_hash_short": log.prev_hash[:12],
            "alert_title": alert_title,
            "alert_description": alert_description,
            "alert_tags": alert_tags,
            "linked_people": linked_people,
            "linked_assets": linked_assets,
        })

    return events


def _build_real_events(
    selected_date=None,
    *,
    include_account_events=False,
    show_contact=False,
    actor_user=None,
):
    qs = ActivityLog.objects.select_related("user", "role")
    if actor_user is not None:
        qs = qs.filter(user=actor_user)
    if not include_account_events:
        qs = qs.exclude(action__in=ADMIN_GOVERNANCE_ACTIONS).exclude(
            action__startswith="admin_mode."
        )
    if selected_date is not None:
        tz = timezone.get_current_timezone()
        day_start = timezone.make_aware(datetime.combine(selected_date, datetime.min.time()), tz)
        day_end = timezone.make_aware(
            datetime.combine(selected_date + timedelta(days=1), datetime.min.time()),
            tz,
        )
        qs = qs.filter(logged_at__gte=day_start, logged_at__lt=day_end)
    logs = list(qs.order_by("-logged_at", "-id")[:100])
    return _serialize_real_logs(logs, show_contact=show_contact)


def _demo_assets_and_people(show_contact=False):
    samsung_a53 = {
        "id": "sam-00012",
        "name": "Samsung A53",
        "unit_number": "SAM-00012",
        "subtitle": "SAM-00012",
        "thumb": "photo",
        "status_chip": {"label": "Available", "variant": "available", "icon": "check-light"},
        "condition_chip": {"label": "Good", "variant": "good", "icon": "check"},
    }
    samsung_a53_out = {
        **samsung_a53,
        "status_chip": {"label": "Checked Out", "variant": "checked-out", "icon": "swap"},
    }
    flora_email = {
        "id": "flora-sakura",
        "name": "Flora Mayumi Sakura",
        "initials": "FS",
        "subtitle": "floramsakura@gmail.com · Media Ministry" if show_contact else "Media Ministry",
        "ministry": "Media Ministry",
        "email": "floramsakura@gmail.com" if show_contact else "",
        "contact_number": "0917 123 4567" if show_contact else "",
    }
    flora_phone = {
        **flora_email,
        "subtitle": "Media Ministry · 0917 123 4567" if show_contact else "Media Ministry",
    }
    hp_camera = {
        "id": "sam-00531",
        "name": "HP Camera",
        "unit_number": "SAM-00531",
        "subtitle": "SAM-00531 · Media Room",
        "thumb": "camera",
        "status_chip": {"label": "Checked Out", "variant": "checked-out", "icon": "swap"},
        "condition_chip": {"label": "Good", "variant": "good", "icon": "check"},
    }
    dell_monitor = {
        "id": "sam-00532",
        "name": "Dell Monitor",
        "unit_number": "SAM-00532",
        "subtitle": "SAM-00532",
        "thumb": "monitor",
        "status_chip": {"label": "Available", "variant": "available", "icon": "check-light"},
        "condition_chip": {"label": "Needs repair", "variant": "needs-repair", "icon": "wrench"},
    }
    sony_monitor = {
        "id": "sam-00533",
        "name": "Sony Monitor",
        "unit_number": "SAM-00533",
        "subtitle": "SAM-00533",
        "thumb": "monitor",
        "status_chip": {"label": "Available", "variant": "available", "icon": "check-light"},
        "condition_chip": {"label": "Good", "variant": "good", "icon": "check"},
    }
    return {
        "samsung_a53": samsung_a53,
        "samsung_a53_out": samsung_a53_out,
        "flora_email": flora_email,
        "flora_phone": flora_phone,
        "hp_camera": hp_camera,
        "dell_monitor": dell_monitor,
        "sony_monitor": sony_monitor,
    }


def _demo_today_events(show_contact=False):
    d = _demo_assets_and_people(show_contact=show_contact)
    return [
        {
            "id": "demo-1",
            "is_real": False,
            "time_str": "5:31",
            "ampm": "AM",
            "full_timestamp": "Today · 5:31 AM",
            "title": "Log in",
            "tag": "Account",
            "description": "Cruz logged in from a recognized device.",
            "is_critical": False,
            "actor_name": "Cruz",
            "role_name": "Inventory officer",
            "hash_short": "8a4f91c2e014",
            "prev_hash_short": "000000000000",
            "alert_title": "",
            "alert_description": "",
            "alert_tags": [],
            "linked_people": [],
            "linked_assets": [],
        },
        {
            "id": "demo-2",
            "is_real": False,
            "time_str": "6:31",
            "ampm": "AM",
            "full_timestamp": "Today · 6:31 AM",
            "title": "Encoded a new asset",
            "tag": "Asset",
            "description": "A new mobile device was added to inventory by Cruz.",
            "is_critical": False,
            "actor_name": "Cruz",
            "role_name": "Inventory officer",
            "hash_short": "3c71b0d48f22",
            "prev_hash_short": "8a4f91c2e014",
            "alert_title": "",
            "alert_description": "",
            "alert_tags": [],
            "linked_people": [],
            "linked_assets": [d["samsung_a53"]],
        },
        {
            "id": "demo-3",
            "is_real": False,
            "time_str": "6:32",
            "ampm": "AM",
            "full_timestamp": "Today · 6:32 AM",
            "title": "Added a new custodian",
            "tag": "Custodian",
            "description": "",
            "is_critical": False,
            "actor_name": "Cruz",
            "role_name": "Inventory officer",
            "hash_short": "9d12e5a77b31",
            "prev_hash_short": "3c71b0d48f22",
            "alert_title": "",
            "alert_description": "",
            "alert_tags": [],
            "linked_people": [d["flora_email"]],
            "linked_assets": [],
        },
        {
            "id": "demo-4",
            "is_real": False,
            "time_str": "6:35",
            "ampm": "AM",
            "full_timestamp": "Today · 6:35 AM",
            "title": "Checked out an asset to Flora Mayumi Sakura",
            "tag": "Critical",
            "description": "Flagged because the checkout happened outside normal office hours.",
            "is_critical": True,
            "actor_name": "Jewel D.",
            "role_name": "Assignment Officer",
            "hash_short": "f219c8e104ab",
            "prev_hash_short": "9d12e5a77b31",
            "alert_title": "Asset checked out before office hours",
            "alert_description": "Samsung A53 was assigned to Flora Mayumi Sakura by Jewel D.",
            "alert_tags": ["Checkout", "SAM-00012"],
            "linked_people": [d["flora_phone"]],
            "linked_assets": [d["samsung_a53_out"]],
        },
        {
            "id": "demo-5",
            "is_real": False,
            "time_str": "7:01",
            "ampm": "AM",
            "full_timestamp": "Today · 7:01 AM",
            "title": "Audited 3 assets",
            "tag": "Critical",
            "description": "Three condition records were updated in less than two minutes.",
            "is_critical": True,
            "actor_name": "Cruz",
            "role_name": "Inventory officer",
            "hash_short": "7e84a2b319c0",
            "prev_hash_short": "f219c8e104ab",
            "alert_title": "Multiple asset conditions changed",
            "alert_description": "Three assets were audited in less than two minutes by the same account.",
            "alert_tags": ["Bulk audit", "3 assets"],
            "linked_people": [],
            "linked_assets": [d["hp_camera"], d["dell_monitor"], d["sony_monitor"]],
        },
        {
            "id": "demo-6",
            "is_real": False,
            "time_str": "7:05",
            "ampm": "AM",
            "full_timestamp": "Today · 7:05 AM",
            "title": "Log out",
            "tag": "Account",
            "description": "Cruz ended the active session.",
            "is_critical": False,
            "actor_name": "Cruz",
            "role_name": "Inventory officer",
            "hash_short": "4b05d9e822f7",
            "prev_hash_short": "7e84a2b319c0",
            "alert_title": "",
            "alert_description": "",
            "alert_tags": [],
            "linked_people": [],
            "linked_assets": [],
        },
    ]


def _demo_prev_day_events(show_contact=False):
    d = _demo_assets_and_people(show_contact=show_contact)
    yesterday = timezone.localdate() - timedelta(days=1)
    day_label = f"{yesterday.strftime('%b')} {yesterday.day}"
    return [
        {
            "id": "demo-prev-1",
            "is_real": False,
            "time_str": "2:15",
            "ampm": "PM",
            "full_timestamp": f"{day_label} · 2:15 PM",
            "title": "Returned an asset from Media Room",
            "tag": "Check-in",
            "description": "HP Camera was inspected and checked back into inventory by Cruz.",
            "is_critical": False,
            "actor_name": "Cruz",
            "role_name": "Inventory officer",
            "hash_short": "1a92c4d01e88",
            "prev_hash_short": "000000000000",
            "alert_title": "",
            "alert_description": "",
            "alert_tags": [],
            "linked_people": [d["flora_phone"]],
            "linked_assets": [d["hp_camera"]],
        },
        {
            "id": "demo-prev-2",
            "is_real": False,
            "time_str": "8:45",
            "ampm": "PM",
            "full_timestamp": f"{day_label} · 8:45 PM",
            "title": "Flagged Dell Monitor for repair",
            "tag": "Critical",
            "description": "Condition changed to Needs repair outside regular audit window.",
            "is_critical": True,
            "actor_name": "Jewel D.",
            "role_name": "Assignment Officer",
            "hash_short": "5d29a1f773c4",
            "prev_hash_short": "1a92c4d01e88",
            "alert_title": "Monitor flagged for repair after hours",
            "alert_description": "Dell Monitor (SAM-00532) condition updated to Needs repair at 8:45 PM.",
            "alert_tags": ["Repair", "SAM-00532"],
            "linked_people": [],
            "linked_assets": [d["dell_monitor"]],
        },
    ]


def _demo_two_days_ago_events(show_contact=False):
    d = _demo_assets_and_people(show_contact=show_contact)
    two_days_ago = timezone.localdate() - timedelta(days=2)
    day_label = f"{two_days_ago.strftime('%b')} {two_days_ago.day}"
    return [
        {
            "id": "demo-prev2-1",
            "is_real": False,
            "time_str": "10:20",
            "ampm": "AM",
            "full_timestamp": f"{day_label} · 10:20 AM",
            "title": "Verified studio display inventory",
            "tag": "Audit",
            "description": "Sony Monitor passed routine condition verification.",
            "is_critical": False,
            "actor_name": "Cruz",
            "role_name": "Inventory officer",
            "hash_short": "9c04e3a621b5",
            "prev_hash_short": "000000000000",
            "alert_title": "",
            "alert_description": "",
            "alert_tags": [],
            "linked_people": [],
            "linked_assets": [d["sony_monitor"]],
        },
    ]


def _build_demo_events(selected_date=None, *, show_contact=False):
    """Fallback timeline matching the Figma Activity wireframe when ActivityLog is empty."""
    today = timezone.localdate()
    target = selected_date or today
    offset = (target - today).days
    if offset == 0:
        return list(reversed(_demo_today_events(show_contact=show_contact)))
    if offset == -1:
        return list(reversed(_demo_prev_day_events(show_contact=show_contact)))
    if offset == -2:
        return list(reversed(_demo_two_days_ago_events(show_contact=show_contact)))
    return []


def _get_all_demo_events_by_id(*, show_contact=False):
    events = {}
    for ev in (
        _demo_today_events(show_contact=show_contact)
        + _demo_prev_day_events(show_contact=show_contact)
        + _demo_two_days_ago_events(show_contact=show_contact)
    ):
        events[ev["id"]] = ev
    return events


def _matches_query(event, query):
    if not query:
        return True
    q = query.lower()
    haystack = [
        event["title"],
        event["description"],
        event["tag"],
        event["actor_name"],
        event["alert_title"],
        event["alert_description"],
        *event["alert_tags"],
    ]
    for p in event["linked_people"]:
        haystack.extend([p["name"], p["subtitle"], p["ministry"], p["email"]])
    for a in event["linked_assets"]:
        haystack.extend([a["name"], a["unit_number"], a["subtitle"]])
    return any(q in (item or "").lower() for item in haystack)


def _matches_filter(event, filter_mode):
    if filter_mode == "critical":
        return bool(event["is_critical"])
    if filter_mode == "assets":
        return bool(event["linked_assets"]) or (event["tag"] or "").lower() in (
            "asset", "audit", "checkout", "check-in",
        )
    if filter_mode == "accounts":
        return (event["tag"] or "").lower() in ("account", "custodian")
    return True


def _get_activity_context(request, selected_date=None):
    today = timezone.localdate()
    selected_date = selected_date or _parse_selected_date(request.GET.get("date"))
    include_account_events = can_view_account_activity(request.user)
    can_export = can_export_activity(request.user)
    show_contact = can_view_holder_contact(request.user)

    # User-facing Activity page always shows only the signed-in user's own events.
    # Admins view system-wide logs in Admin Mode (integrity:admin_system_activity).
    only_own_events = True
    has_real_logs = ActivityLog.objects.exists()
    using_demo = not has_real_logs
    if using_demo:
        all_events = _build_demo_events(selected_date, show_contact=show_contact)
        if not include_account_events:
            all_events = [ev for ev in all_events if (ev["tag"] or "").lower() != "account"]
        reviewed_ids = set(request.session.get("activity_reviewed_ids", []))
        for ev in all_events:
            ev["is_reviewed"] = ev["id"] in reviewed_ids
    else:
        all_events = _build_real_events(
            selected_date,
            include_account_events=include_account_events,
            show_contact=show_contact,
            actor_user=request.user,
        )

    q = (request.GET.get("q") or request.POST.get("q") or "").strip()
    filter_mode = (request.GET.get("filter") or request.POST.get("filter") or "all").strip().lower()
    allowed_filters = ("all", "critical", "assets", "accounts") if include_account_events else ("all", "critical", "assets")
    if filter_mode not in allowed_filters:
        filter_mode = "all"

    critical_events = [
        ev for ev in all_events
        if ev["is_critical"] and not ev["is_reviewed"]
    ]

    filtered_events = [
        ev for ev in all_events
        if _matches_filter(ev, filter_mode)
        and _matches_query(ev, q)
    ]

    filtered_critical = [
        ev for ev in critical_events
        if _matches_query(ev, q)
    ]

    user = request.user
    display_name = user.first_name or user.full_name or user.email
    role_obj = user.roles.filter(is_admin=False).first() if hasattr(user, "roles") else None
    role_label = role_obj.name if role_obj else ("Admin" if getattr(user, "can_enter_admin_mode", False) else "Viewer")

    return {
        "active_nav": "activity",
        "using_demo": using_demo,
        "query": q,
        "filter_mode": filter_mode,
        "selected_date": selected_date,
        "selected_date_iso": selected_date.isoformat(),
        "selected_date_label": _format_date_label(selected_date, today),
        "selected_date_long": f"{selected_date.strftime('%A, %B')} {selected_date.day}",
        "month_name": selected_date.strftime("%B"),
        "year_num": selected_date.strftime("%Y"),
        "week_days": _build_week_days(selected_date),
        "prev_week_iso": (selected_date - timedelta(days=7)).isoformat(),
        "next_week_iso": (selected_date + timedelta(days=7)).isoformat(),
        "today_iso": today.isoformat(),
        "is_today": selected_date == today,
        "events": filtered_events,
        "event_count": len(filtered_events),
        "critical_events": filtered_critical,
        "critical_count": len(critical_events),
        "nav_user_name": display_name,
        "nav_user_initials": _initials(user.full_name or display_name),
        "nav_user_role": role_label,
        "can_view_account_activity": include_account_events,
        "can_export_activity": can_export,
        "only_own_events": only_own_events,
    }


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value):
    text = "" if value is None else str(value)
    if text.startswith(_CSV_FORMULA_PREFIXES) or text.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def _export_activity_csv(context):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = (
        f'attachment; filename="activity-{context["selected_date_iso"]}.csv"'
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    writer = csv.writer(response)
    writer.writerow(["Timestamp", "Title", "Tag", "Actor", "Role", "Critical", "Description"])
    for ev in context["events"]:
        writer.writerow([
            _sanitize_csv_cell(ev["full_timestamp"]),
            _sanitize_csv_cell(ev["title"]),
            _sanitize_csv_cell(ev["tag"]),
            _sanitize_csv_cell(ev["actor_name"]),
            _sanitize_csv_cell(ev["role_name"]),
            _sanitize_csv_cell("Yes" if ev["is_critical"] else "No"),
            _sanitize_csv_cell(ev["description"]),
        ])
    return response


@login_required
def activity(request):
    if not can_view_activity(request.user):
        raise PermissionDenied("You do not have permission to view the activity log.")
    if request.GET.get("export") == "csv":
        if not can_export_activity(request.user):
            raise PermissionDenied("Only administrators can export the activity log.")
        return _export_activity_csv(_get_activity_context(request))
    context = _get_activity_context(request)
    if (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Target") != "sb-page-content"
        and request.headers.get("HX-History-Restore-Request") != "true"
    ):
        if request.GET.get("swap_week") == "1":
            return render(request, "integrity/partials/date_and_feed.html", context)
        return render(request, "integrity/partials/activity_feed.html", context)
    return render(request, "integrity/activity.html", context)


@login_required
@require_http_methods(["GET", "POST"])
def activity_review(request, event_id):
    if not can_view_activity(request.user):
        raise PermissionDenied("You do not have permission to review activity logs.")
    raw_date = request.POST.get("date") or request.GET.get("date")
    selected_date = _parse_selected_date(raw_date)
    include_account_events = can_view_account_activity(request.user)
    show_contact = can_view_holder_contact(request.user)

    has_real_logs = ActivityLog.objects.exists()
    if has_real_logs:
        try:
            log_pk = int(event_id)
        except (TypeError, ValueError) as exc:
            raise Http404("Activity event not found.") from exc
        qs = ActivityLog.objects.select_related("user", "role").filter(user=request.user)
        if not include_account_events:
            qs = qs.exclude(action__in=ADMIN_GOVERNANCE_ACTIONS).exclude(
                action__startswith="admin_mode."
            )
        log_obj = qs.filter(pk=log_pk).first()
        if log_obj is None:
            raise Http404("Activity event not found.")

        burst_ids = set()
        if log_obj.action in ("asset.audit", "asset.condition", "asset.update"):
            nearby_count = ActivityLog.objects.filter(
                user_id=log_obj.user_id,
                action__in=("asset.audit", "asset.condition", "asset.update"),
                logged_at__range=(
                    log_obj.logged_at - timedelta(seconds=120),
                    log_obj.logged_at + timedelta(seconds=120),
                ),
            ).count()
            if nearby_count >= 3:
                burst_ids.add(log_obj.pk)

        event = _serialize_real_logs([log_obj], show_contact=show_contact, burst_ids=burst_ids)[0]

        if request.method == "POST":
            action_type = request.POST.get("action", "review")
            with transaction.atomic():
                if action_type == "unreview":
                    deleted, _ = ActivityReview.objects.filter(activity_log=log_obj).delete()
                    if deleted:
                        log_activity(
                            action="activity.unreview",
                            entity="activity_log",
                            entity_id=log_obj.pk,
                            user=request.user,
                            role=_activity_acting_role(request.user),
                            details={},
                        )
                    event["is_reviewed"] = False
                else:
                    ActivityReview.objects.update_or_create(
                        activity_log=log_obj,
                        defaults={"reviewed_by": request.user, "reviewed_at": timezone.now()},
                    )
                    log_activity(
                        action="activity.review",
                        entity="activity_log",
                        entity_id=log_obj.pk,
                        user=request.user,
                        role=_activity_acting_role(request.user),
                        details={},
                    )
                    event["is_reviewed"] = True

            context = _get_activity_context(request, selected_date=selected_date)
            if request.headers.get("HX-Request") == "true":
                return render(request, "integrity/partials/activity_feed.html", context)

        return render(
            request,
            "integrity/partials/review_modal.html",
            {
                "event": event,
                "selected_date_iso": selected_date.isoformat(),
                "filter_mode": request.POST.get("filter") or request.GET.get("filter") or "all",
                "query": request.POST.get("q") or request.GET.get("q") or "",
            },
        )

    event = _get_all_demo_events_by_id(show_contact=show_contact).get(event_id)
    if event is not None and not include_account_events and (event["tag"] or "").lower() == "account":
        event = None

    if event is None:
        raise Http404("Activity event not found.")

    reviewed_ids = list(request.session.get("activity_reviewed_ids", []))
    if request.method == "POST":
        action_type = request.POST.get("action", "review")
        if action_type == "unreview":
            reviewed_ids = [rid for rid in reviewed_ids if rid != event_id]
        elif event_id not in reviewed_ids:
            reviewed_ids.append(event_id)
        request.session["activity_reviewed_ids"] = reviewed_ids
        request.session.modified = True

        context = _get_activity_context(request, selected_date=selected_date)
        if request.headers.get("HX-Request") == "true":
            return render(request, "integrity/partials/activity_feed.html", context)

    event["is_reviewed"] = event["id"] in reviewed_ids
    return render(
        request,
        "integrity/partials/review_modal.html",
        {
            "event": event,
            "selected_date_iso": selected_date.isoformat(),
            "filter_mode": request.POST.get("filter") or request.GET.get("filter") or "all",
            "query": request.POST.get("q") or request.GET.get("q") or "",
        },
    )
