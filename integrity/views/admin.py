import csv
from datetime import date, datetime, timedelta

from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.decorators import admin_mode_required
from accounts.models import User
from assets.models import Asset
from custody.models import Holder
from integrity.models import ActivityLog, ActivityReview
from integrity.services import log_activity

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

ACTION_OPTIONS = (
    ("auth.login", "Signed in"),
    ("auth.login_failed", "Failed sign-in"),
    ("auth.lockout", "Account lockout"),
    ("auth.admin_login_lockout", "Admin login lockout"),
    ("auth.logout", "Signed out"),
    ("admin_mode.enter", "Entered admin mode"),
    ("admin_mode.failed", "Failed admin sign-in"),
    ("admin_mode.auth_failed", "Failed admin sign-in"),
    ("admin_mode.lockout", "Admin mode lockout"),
    ("admin_mode.exit", "Exited admin mode"),
    ("account.approve", "Approved account"),
    ("account.reject", "Rejected account"),
    ("account.ban", "Banned account"),
    ("account.activate", "Activated account"),
    ("account.roles.update", "Updated roles"),
    ("account.sessions.revoke", "Revoked sessions"),
    ("account.profile.update", "Updated profile"),
    ("asset.register", "Registered asset"),
    ("asset.create", "Encoded asset"),
    ("asset.update", "Updated asset"),
    ("asset.audit", "Audited asset"),
    ("asset.condition", "Updated condition"),
    ("asset.verify", "Verified asset"),
    ("custody.checkout", "Checked out asset"),
    ("custody.checkin", "Checked in asset"),
    ("holder.create", "Added custodian"),
    ("holder.update", "Updated custodian"),
    ("category.create", "Created category"),
    ("activity.review", "Reviewed anomaly"),
    ("activity.unreview", "Reopened anomaly"),
)

_ACTION_LABELS = dict(ACTION_OPTIONS)


def _admin_acting_role(user):
    roles = user._role_cache()
    for role in roles:
        if role.is_admin:
            return role
    return roles[0] if roles else None


def _full_name(user):
    if not user:
        return "System"
    name = (getattr(user, "full_name", "") or "").strip()
    if name:
        return name
    parts = [getattr(user, "first_name", ""), getattr(user, "last_name", "")]
    joined = " ".join(p.strip() for p in parts if p and p.strip())
    return joined or getattr(user, "email", "Staff")


def _short_name(user):
    if not user:
        return "System"
    first = (getattr(user, "first_name", "") or "").strip()
    last = (getattr(user, "last_name", "") or "").strip()
    if first and last:
        return f"{first} {last[0].upper()}."
    if first:
        return first
    full = _full_name(user)
    parts = full.split()
    if len(parts) >= 2:
        return f"{parts[0]} {parts[-1][0].upper()}."
    return full


def _initials(name):
    parts = [p for p in (name or "").split() if p]
    if not parts:
        return "SB"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return f"{parts[0][0]}{parts[-1][0]}".upper()


def _parse_selected_date(raw_value):
    if raw_value:
        try:
            return date.fromisoformat(raw_value.strip())
        except ValueError:
            pass
    return timezone.localdate()


def _format_time(dt):
    local_dt = timezone.localtime(dt)
    clock = local_dt.strftime("%I:%M").lstrip("0") or "12:00"
    return f"{clock} {local_dt.strftime('%p')}"


def _format_relative_timestamp(dt, today):
    local_dt = timezone.localtime(dt)
    local_d = local_dt.date()
    time_str = _format_time(dt)
    if local_d == today:
        return f"Today, {time_str}"
    if local_d == today - timedelta(days=1):
        return f"Yesterday, {time_str}"
    return f"{local_dt.strftime('%b')} {local_dt.day}, {time_str}"


def _format_day_heading(d):
    return f"{d.strftime('%A, %B')} {d.day}"


def _sanitize_csv_cell(value):
    text = "" if value is None else str(value)
    if text.startswith(_CSV_FORMULA_PREFIXES) or text.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def _collect_log_refs(logs):
    asset_ids = set()
    holder_ids = set()
    target_user_ids = set()
    for log in logs:
        details = log.details or {}
        if log.entity == "asset":
            asset_ids.add(log.entity_id)
        elif log.entity == "holder":
            holder_ids.add(log.entity_id)
        elif log.entity == "account":
            target_user_ids.add(log.entity_id)

        for aid in details.get("asset_ids", []):
            if aid:
                asset_ids.add(aid)
        if details.get("asset_id"):
            asset_ids.add(details["asset_id"])
        if log.holder_id:
            holder_ids.add(log.holder_id)
        if details.get("holder_id"):
            holder_ids.add(details["holder_id"])
        if details.get("target_user_id"):
            target_user_ids.add(details["target_user_id"])

    assets_by_id = {
        a.pk: a for a in Asset.objects.select_related("category").filter(pk__in=asset_ids)
    }
    holders_by_id = {
        h.pk: h for h in Holder.objects.filter(pk__in=holder_ids)
    }
    users_by_id = {
        u.pk: u for u in User.objects.filter(pk__in=target_user_ids)
    }
    return assets_by_id, holders_by_id, users_by_id


def _primary_asset_for_log(log, assets_by_id):
    details = log.details or {}
    if log.entity == "asset" and log.entity_id in assets_by_id:
        return assets_by_id[log.entity_id]
    if details.get("asset_id") in assets_by_id:
        return assets_by_id[details["asset_id"]]
    for aid in details.get("asset_ids", []):
        if aid in assets_by_id:
            return assets_by_id[aid]
    return None


def _primary_holder_for_log(log, holders_by_id):
    details = log.details or {}
    hid = details.get("holder_id") or (log.entity_id if log.entity == "holder" else log.holder_id)
    if hid and hid in holders_by_id:
        return holders_by_id[hid]
    return None


def _primary_target_user(log, users_by_id):
    details = log.details or {}
    uid = details.get("target_user_id") or (log.entity_id if log.entity == "account" else None)
    if uid and uid in users_by_id:
        return users_by_id[uid]
    return None


def _detect_system_anomalies(logs, assets_by_id):
    """Detect system-wide security & operational anomalies across chronological logs.

    Expects `logs` ordered oldest-first (`logged_at`, `id`). Returns:
    - `anomalies_by_pk`: {log.pk: anomaly_meta} for logs that are open/reviewed anomaly records
    - `flagged_pks`: set of all log PKs that should render warning/error highlight
    """
    anomalies_by_pk = {}
    flagged_pks = set()

    # 1. Failed logins / admin logins: 3+ in 10 minutes for same user or target email
    failed_logs = [
        log
        for log in logs
        if log.action in ("auth.login_failed", "admin_mode.failed", "admin_mode.auth_failed")
    ]
    failed_buckets = {}
    for log in failed_logs:
        details = log.details or {}
        key = ("user", log.user_id) if log.user_id else ("email", (details.get("email") or "").lower())
        failed_buckets.setdefault(key, []).append(log)

    for bucket in failed_buckets.values():
        start = 0
        for idx, log in enumerate(bucket):
            while (log.logged_at - bucket[start].logged_at).total_seconds() > 600:
                start += 1
            cluster = bucket[start : idx + 1]
            if len(cluster) >= 3:
                for item in cluster:
                    flagged_pks.add(item.pk)
                is_admin_fail = any(
                    item.action in ("admin_mode.failed", "admin_mode.auth_failed")
                    for item in cluster
                )
                count = len(cluster)
                steps = [
                    {
                        "title": f"Wrong password, attempt {step_idx + 1}"
                        if step_idx + 1 < count
                        else f"Attempt {step_idx + 1}, anomaly flagged",
                        "time_display": _format_time(item.logged_at),
                        "icon_kind": "flag" if step_idx + 1 == count else "x",
                        "is_flagged_step": step_idx + 1 == count,
                    }
                    for step_idx, item in enumerate(cluster)
                ]
                actor = _short_name(log.user)
                anomalies_by_pk[log.pk] = {
                    "severity": "high",
                    "severity_label": "High",
                    "title": (
                        f"Failed admin logins ×{count}"
                        if is_admin_fail
                        else f"Failed logins ×{count}"
                    ),
                    "description": (
                        f"{count} wrong admin passwords in 10 minutes on {actor}'s account."
                        if is_admin_fail
                        else f"{count} failed sign-in attempts in 10 minutes on {actor}'s account."
                    ),
                    "detail_summary": (
                        f"{count} wrong admin passwords were entered in 10 minutes. Admin mode was not entered."
                        if is_admin_fail
                        else f"{count} failed sign-in attempts were recorded in 10 minutes."
                    ),
                    "rule": f"{count} failed attempts in 10 min",
                    "result": "Admin mode blocked" if is_admin_fail else "Sign-in blocked",
                    "tags": ["Admin login" if is_admin_fail else "Account login", f"{count} attempts"],
                    "timeline_steps": steps,
                }
                # Replace earlier cluster anomaly on same streak with latest trigger
                for earlier in cluster[:-1]:
                    anomalies_by_pk.pop(earlier.pk, None)

    # 2. Self-assigned asset: register/create followed by checkout by same actor within 10 min
    registrations_by_pair = {}
    for log in logs:
        asset = _primary_asset_for_log(log, assets_by_id)
        if not asset or not log.user_id:
            continue
        pair_key = (log.user_id, asset.pk)
        if log.action in ("asset.register", "asset.create"):
            registrations_by_pair[pair_key] = log
        elif log.action == "custody.checkout" and pair_key in registrations_by_pair:
            reg_log = registrations_by_pair[pair_key]
            delta = (log.logged_at - reg_log.logged_at).total_seconds()
            if 0 <= delta <= 600:
                flagged_pks.add(reg_log.pk)
                flagged_pks.add(log.pk)
                actor = _short_name(log.user)
                unit_tag = asset.unit_number or f"#{asset.pk}"
                anomalies_by_pk[log.pk] = {
                    "severity": "medium",
                    "severity_label": "Medium",
                    "title": "Self-assigned asset",
                    "description": (
                        f"{actor} registered {unit_tag} and assigned it within 10 minutes."
                    ),
                    "detail_summary": (
                        f"{actor} registered {asset.model or unit_tag} ({unit_tag}) and checked it out within 10 minutes."
                    ),
                    "rule": "Registered and assigned within 10 min",
                    "result": f"Assigned {unit_tag}",
                    "tags": ["Asset", unit_tag],
                    "related_log_pks": [reg_log.pk, log.pk],
                    "timeline_steps": [
                        {
                            "title": f"Registered asset {unit_tag}",
                            "time_display": _format_time(reg_log.logged_at),
                            "icon_kind": "activity",
                            "is_flagged_step": False,
                        },
                        {
                            "title": f"Checked out {unit_tag}, anomaly flagged",
                            "time_display": _format_time(log.logged_at),
                            "icon_kind": "flag",
                            "is_flagged_step": True,
                        },
                    ],
                }

    # 3. Off-hours checkout (if not already matched as self-assigned)
    for log in logs:
        if log.action != "custody.checkout":
            continue
        local_dt = timezone.localtime(log.logged_at)
        if local_dt.hour < 8 or local_dt.hour >= 18:
            flagged_pks.add(log.pk)
            if log.pk not in anomalies_by_pk:
                asset = _primary_asset_for_log(log, assets_by_id)
                unit_tag = asset.unit_number if asset else f"#{log.entity_id}"
                actor = _short_name(log.user)
                anomalies_by_pk[log.pk] = {
                    "severity": "medium",
                    "severity_label": "Medium",
                    "title": "After-hours checkout",
                    "description": f"{unit_tag} was checked out outside office hours by {actor}.",
                    "detail_summary": f"{unit_tag} was checked out at {_format_time(log.logged_at)} outside office hours (08:00-18:00).",
                    "rule": "Checkout outside 08:00-18:00",
                    "result": "Checkout recorded",
                    "tags": ["Checkout", unit_tag],
                    "timeline_steps": [
                        {
                            "title": f"Checked out {unit_tag}, anomaly flagged",
                            "time_display": _format_time(log.logged_at),
                            "icon_kind": "flag",
                            "is_flagged_step": True,
                        }
                    ],
                }

    # 4. Rapid bulk audit/condition changes (3+ in 120 seconds by same user)
    audit_logs = [
        log for log in logs if log.action in ("asset.audit", "asset.condition", "asset.update")
    ]
    for idx, log in enumerate(audit_logs):
        window = [
            other for other in audit_logs
            if other.user_id == log.user_id
            and abs((other.logged_at - log.logged_at).total_seconds()) <= 120
        ]
        if len(window) >= 3:
            for item in window:
                flagged_pks.add(item.pk)
            if all(item.pk not in anomalies_by_pk for item in window):
                actor = _short_name(log.user)
                anomalies_by_pk[log.pk] = {
                    "severity": "medium",
                    "severity_label": "Medium",
                    "title": "Rapid bulk asset changes",
                    "description": f"{actor} modified {len(window)} assets in less than two minutes.",
                    "detail_summary": f"{len(window)} asset condition or audit updates were recorded in under 2 minutes.",
                    "rule": "3+ asset updates in 2 min",
                    "result": f"{len(window)} assets updated",
                    "tags": ["Bulk audit", f"{len(window)} assets"],
                    "timeline_steps": [
                        {
                            "title": _ACTION_LABELS.get(item.action, item.action),
                            "time_display": _format_time(item.logged_at),
                            "icon_kind": "flag" if item.pk == log.pk else "activity",
                            "is_flagged_step": item.pk == log.pk,
                        }
                        for item in window
                    ],
                }

    # 5. Explicit critical flags and lockout triggers
    lockout_actions = ("auth.lockout", "auth.admin_login_lockout", "admin_mode.lockout")
    for log in logs:
        details = log.details or {}
        if details.get("critical") or log.action in lockout_actions:
            flagged_pks.add(log.pk)
            if log.pk not in anomalies_by_pk:
                is_lockout = log.action in lockout_actions
                anomalies_by_pk[log.pk] = {
                    "severity": "high",
                    "severity_label": "High",
                    "title": details.get("alert_title") or _ACTION_LABELS.get(log.action, log.action),
                    "description": details.get("alert_description") or details.get("description") or (
                        "Repeated failed attempts triggered a security lockout."
                        if is_lockout
                        else "Flagged critical activity."
                    ),
                    "detail_summary": details.get("alert_description") or details.get("description") or (
                        "Repeated failed attempts triggered a security lockout."
                        if is_lockout
                        else "Flagged critical activity."
                    ),
                    "rule": details.get("rule") or ("Rate-limit lockout" if is_lockout else "Critical event rule"),
                    "result": details.get("result") or ("Access temporarily locked" if is_lockout else "Flagged for review"),
                    "tags": details.get("alert_tags") or (["Security", "Lockout"] if is_lockout else [log.entity.title()]),
                    "timeline_steps": [
                        {
                            "title": details.get("title") or _ACTION_LABELS.get(log.action, log.action),
                            "time_display": _format_time(log.logged_at),
                            "icon_kind": "flag",
                            "is_flagged_step": True,
                        }
                    ],
                }

    return anomalies_by_pk, flagged_pks


def _build_event_presentation(log, *, today, assets_by_id, holders_by_id, users_by_id, anomalies_by_pk, flagged_pks):
    details = log.details or {}
    local_dt = timezone.localtime(log.logged_at)
    local_d = local_dt.date()
    asset = _primary_asset_for_log(log, assets_by_id)
    holder = _primary_holder_for_log(log, holders_by_id)
    target_user = _primary_target_user(log, users_by_id)
    actor_short = _short_name(log.user)
    actor_full = _full_name(log.user)
    action = log.action
    subject = None

    # Default classification
    if action.startswith(("admin_mode.", "account.approve", "account.reject", "account.ban", "account.activate", "account.roles", "account.sessions")):
        category = "Admin"
        category_variant = "admin"
        tab_bucket = "accounts"
    elif action.startswith(("auth.", "account.")) or log.entity == "account":
        category = "Account"
        category_variant = "default"
        tab_bucket = "accounts"
    else:
        category = "Asset"
        category_variant = "default"
        tab_bucket = "assets"

    # Concise title & description matching Figma System Activities cards
    unit_code = asset.unit_number if asset else details.get("unit_number") or ""
    if action == "custody.checkout":
        holder_short = (
            f"{holder.first_name} {holder.last_name[0].upper()}."
            if holder and holder.last_name
            else (f"{holder.first_name}".strip() if holder else details.get("holder_name") or "custodian")
        )
        title = f"Assigned {unit_code or 'asset'} to {holder_short}".strip()
        description = details.get("description") or "The asset was checked out to a custodian."
    elif action in ("asset.register", "asset.create"):
        title = f"Registered asset {unit_code}".strip()
        description = details.get("description") or "A new asset record was added to the registry."
    elif action == "custody.checkin":
        title = f"Returned asset {unit_code}".strip()
        description = details.get("description") or "The asset was checked back into inventory."
    elif action in ("asset.audit", "asset.verify"):
        title = f"Verified asset {unit_code}".strip()
        description = details.get("description") or "Asset condition and custody were verified."
    elif action == "asset.update":
        title = f"Updated asset {unit_code}".strip()
        description = details.get("description") or "Asset details were updated."
    elif action in ("admin_mode.failed", "admin_mode.auth_failed"):
        title = "Failed admin sign-in"
        description = details.get("description") or "Wrong admin password. Admin mode was not entered."
    elif action == "admin_mode.lockout":
        title = "Admin mode lockout"
        description = details.get("description") or "Repeated failed admin sign-ins triggered a temporary lockout."
    elif action in ("auth.lockout", "auth.admin_login_lockout"):
        title = _ACTION_LABELS.get(action, "Account lockout")
        description = details.get("description") or "Repeated failed sign-in attempts triggered a temporary lockout."
    elif action == "admin_mode.enter":
        title = "Entered admin mode"
        description = details.get("description") or "Admin mode was unlocked for this session."
    elif action == "admin_mode.exit":
        title = "Exited admin mode"
        description = details.get("description") or "Admin mode session was closed."
    elif action == "auth.login_failed":
        title = "Failed sign-in"
        description = details.get("description") or "Wrong password. Sign-in was blocked."
    elif action == "auth.login":
        title = "Signed in"
        description = details.get("description") or "Signed in from a recognized device."
    elif action == "auth.logout":
        title = "Signed out"
        description = details.get("description") or "User ended the active session."
    elif action == "account.approve":
        target_short = _short_name(target_user) if target_user else details.get("email") or f"User #{log.entity_id}"
        title = f"Approved account: {target_short}"
        description = details.get("description") or "The account can now sign in."
        if target_user:
            subject = {
                "initials": _initials(_full_name(target_user)),
                "name": target_short,
                "subtitle": "Account approved",
                "role_badge": "",
                "href": reverse("accounts:admin_user_detail", args=[target_user.pk]),
            }
    elif action == "account.roles.update":
        role_name = details.get("role_name") or (
            ", ".join(details.get("added_roles", []))
            or ", ".join(details.get("roles", []))
            or "Permissions"
        )
        title = f"Added role: {role_name}" if details.get("added_roles") or details.get("role_name") else "Updated account roles"
        description = details.get("description") or "Account role permissions were updated."
        if target_user:
            subject = {
                "initials": _initials(_full_name(target_user)),
                "name": _short_name(target_user),
                "subtitle": "" if role_name else "Roles updated",
                "role_badge": role_name,
                "href": reverse("accounts:admin_user_detail", args=[target_user.pk]),
            }
    elif action in ("account.reject", "account.ban", "account.activate", "account.sessions.revoke"):
        label = _ACTION_LABELS.get(action, action.replace(".", " ").title())
        target_short = _short_name(target_user) if target_user else details.get("email") or f"User #{log.entity_id}"
        title = f"{label}: {target_short}"
        description = details.get("description") or f"{label} was applied to this account."
        if target_user:
            subject = {
                "initials": _initials(_full_name(target_user)),
                "name": target_short,
                "subtitle": label,
                "role_badge": "",
                "href": reverse("accounts:admin_user_detail", args=[target_user.pk]),
            }
    else:
        title = details.get("title") or _ACTION_LABELS.get(action, action.replace(".", " ").title())
        description = details.get("description") or f"{actor_short} performed {title.lower()}."

    is_failed = action in (
        "auth.login_failed",
        "auth.lockout",
        "auth.admin_login_lockout",
        "admin_mode.failed",
        "admin_mode.auth_failed",
        "admin_mode.lockout",
    )
    is_flagged = log.pk in flagged_pks and not is_failed
    anomaly_meta = anomalies_by_pk.get(log.pk)

    if is_failed:
        category = "Critical"
        category_variant = "critical"
        status_label = "Failed"
        status_variant = "failed"
        card_severity = "error"
    elif is_flagged:
        status_label = "Flagged"
        status_variant = "flagged"
        card_severity = "warn"
    else:
        status_label = "OK"
        status_variant = "ok"
        card_severity = "normal"

    # Cross-event specific copy for self-assigned anomaly
    if anomaly_meta and anomaly_meta.get("title") == "Self-assigned asset":
        description = "The asset was assigned within 10 minutes of being registered."

    review_obj = getattr(log, "review", None)
    is_reviewed = review_obj is not None
    review_data = (
        {
            "reviewed_by_name": _full_name(review_obj.reviewed_by),
            "reviewed_at_display": _format_relative_timestamp(review_obj.reviewed_at, today),
            "note": review_obj.note,
        }
        if review_obj
        else None
    )

    is_anomaly = anomaly_meta is not None
    if not anomaly_meta and (is_failed or is_flagged):
        # Allow clicking detail even for an auxiliary flagged/failed step
        anomaly_meta = {
            "severity": "high" if is_failed else "medium",
            "severity_label": "High" if is_failed else "Medium",
            "title": title,
            "description": description,
            "detail_summary": description,
            "rule": "Audit rule triggered",
            "result": "Flagged for review",
            "tags": [category, unit_code or actor_short],
            "timeline_steps": [
                {
                    "title": title,
                    "time_display": _format_time(log.logged_at),
                    "icon_kind": "x" if is_failed else "flag",
                    "is_flagged_step": True,
                }
            ],
        }

    return {
        "id": log.pk,
        "action": action,
        "action_label": _ACTION_LABELS.get(action, action.replace(".", " ").title()),
        "logged_at": log.logged_at,
        "local_date": local_d,
        "local_date_iso": local_d.isoformat(),
        "date_heading": _format_day_heading(local_d),
        "time_display": _format_time(log.logged_at),
        "relative_timestamp": _format_relative_timestamp(log.logged_at, today),
        "category": category,
        "category_variant": category_variant,
        "tab_bucket": tab_bucket,
        "title": title,
        "description": description,
        "status_label": status_label,
        "status_variant": status_variant,
        "card_severity": card_severity,
        "actor_id": log.user_id,
        "actor_name": actor_short,
        "actor_full_name": actor_full,
        "role_name": log.role.name if log.role_id else "System",
        "subject": subject,
        "asset": asset,
        "holder": holder,
        "target_user": target_user,
        "is_anomaly": is_anomaly,
        "is_flagged": is_flagged or is_failed,
        "is_reviewed": is_reviewed,
        "review": review_data,
        "anomaly": anomaly_meta,
        "detail_url": reverse("integrity:admin_anomaly_detail", args=[log.pk]),
    }


def _load_system_events(selected_date=None):
    today = timezone.localdate()
    qs = ActivityLog.objects.select_related("user", "role", "review", "review__reviewed_by")
    if selected_date is not None:
        end_dt = timezone.make_aware(
            datetime.combine(selected_date, datetime.max.time()),
            timezone.get_current_timezone(),
        )
        qs = qs.filter(logged_at__lte=end_dt)

    # Chronological order (oldest first) for anomaly detection, capped safely
    logs = list(qs.order_by("-logged_at", "-id")[:1000])
    logs.reverse()

    assets_by_id, holders_by_id, users_by_id = _collect_log_refs(logs)
    anomalies_by_pk, flagged_pks = _detect_system_anomalies(logs, assets_by_id)

    events = [
        _build_event_presentation(
            log,
            today=today,
            assets_by_id=assets_by_id,
            holders_by_id=holders_by_id,
            users_by_id=users_by_id,
            anomalies_by_pk=anomalies_by_pk,
            flagged_pks=flagged_pks,
        )
        for log in reversed(logs)
    ]
    return events


def _build_date_strip(selected_date, today):
    days = []
    for offset in range(-3, 4):
        d = selected_date + timedelta(days=offset)
        days.append(
            {
                "iso": d.isoformat(),
                "weekday": d.strftime("%a"),
                "day": d.day,
                "is_selected": d == selected_date,
                "is_future": d > today,
                "full_label": f"{d.strftime('%A, %B')} {d.day}",
            }
        )
    return days


def _build_user_and_action_options():
    actor_ids = (
        ActivityLog.objects.filter(user_id__isnull=False)
        .values_list("user_id", flat=True)
        .distinct()
    )
    users = User.objects.filter(pk__in=actor_ids).order_by("first_name", "last_name", "email")
    user_options = [
        {"id": str(u.pk), "label": _short_name(u)} for u in users
    ]
    present_actions = set(
        ActivityLog.objects.values_list("action", flat=True).distinct()
    )
    action_options = [
        {"value": code, "label": label}
        for code, label in ACTION_OPTIONS
        if not present_actions or code in present_actions
    ]
    known_codes = {code for code, _ in ACTION_OPTIONS}
    for extra in sorted(present_actions - known_codes):
        action_options.append(
            {"value": extra, "label": extra.replace(".", " ").title()}
        )
    return user_options, action_options


def _matches_system_filters(event, *, tab, anomaly_status, user_filter, action_filter, query):
    if tab == "anomalies" and not (event["is_anomaly"] or event["is_flagged"]):
        return False
    if tab == "accounts" and event["tab_bucket"] != "accounts":
        return False
    if tab == "assets" and event["tab_bucket"] != "assets":
        return False

    if anomaly_status == "open" and not (event["is_anomaly"] and not event["is_reviewed"]):
        return False
    if anomaly_status == "reviewed" and not (event["is_anomaly"] and event["is_reviewed"]):
        return False

    if user_filter:
        matches_actor = str(event["actor_id"] or "") == user_filter
        matches_target = bool(event["target_user"] and str(event["target_user"].pk) == user_filter)
        if not (matches_actor or matches_target):
            return False

    if action_filter and event["action"] != action_filter:
        return False

    if query:
        q = query.lower()
        haystack = [
            event["title"],
            event["description"],
            event["category"],
            event["actor_name"],
            event["actor_full_name"],
            event["action_label"],
            event["asset"].unit_number if event["asset"] else "",
            event["asset"].model if event["asset"] else "",
            event["subject"]["name"] if event["subject"] else "",
        ]
        if not any(q in (item or "").lower() for item in haystack):
            return False

    return True


def _export_system_csv(events, selected_date):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = (
        f'attachment; filename="system-activities-{selected_date.isoformat()}.csv"'
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    writer = csv.writer(response)
    writer.writerow(
        ["Timestamp", "Title", "Category", "Status", "Actor", "Role", "Anomaly", "Description"]
    )
    for ev in events:
        writer.writerow(
            [
                _sanitize_csv_cell(ev["relative_timestamp"]),
                _sanitize_csv_cell(ev["title"]),
                _sanitize_csv_cell(ev["category"]),
                _sanitize_csv_cell(ev["status_label"]),
                _sanitize_csv_cell(ev["actor_full_name"]),
                _sanitize_csv_cell(ev["role_name"]),
                _sanitize_csv_cell(
                    ev["anomaly"]["title"] if ev["is_anomaly"] and ev["anomaly"] else "No"
                ),
                _sanitize_csv_cell(ev["description"]),
            ]
        )
    return response


@admin_mode_required
def system_activity(request):
    today = timezone.localdate()
    selected_date = _parse_selected_date(request.GET.get("date"))
    tab = (request.GET.get("tab") or "all").strip().lower()
    if tab not in ("all", "anomalies", "accounts", "assets"):
        tab = "all"

    anomaly_status = (request.GET.get("anomaly_status") or "").strip().lower()
    if anomaly_status not in ("", "open", "reviewed"):
        anomaly_status = ""

    user_filter = (request.GET.get("user") or "").strip()
    action_filter = (request.GET.get("action") or "").strip()
    query = (request.GET.get("q") or "").strip()
    show_all_open = request.GET.get("show_all_open") == "1"

    try:
        limit = max(1, min(500, int(request.GET.get("limit") or 20)))
    except ValueError:
        limit = 20

    all_events = _load_system_events(selected_date=selected_date)

    open_anomalies = [
        ev for ev in all_events if ev["is_anomaly"] and not ev["is_reviewed"]
    ]
    reviewed_anomalies = [
        ev for ev in all_events if ev["is_anomaly"] and ev["is_reviewed"]
    ]

    filtered_events = [
        ev
        for ev in all_events
        if _matches_system_filters(
            ev,
            tab=tab,
            anomaly_status=anomaly_status,
            user_filter=user_filter,
            action_filter=action_filter,
            query=query,
        )
    ]

    if request.GET.get("export") == "csv":
        return _export_system_csv(filtered_events, selected_date)

    total_count = len(filtered_events)
    visible_events = filtered_events[:limit]
    has_more = total_count > len(visible_events)

    day_groups = []
    groups_map = {}
    for ev in visible_events:
        iso = ev["local_date_iso"]
        if iso not in groups_map:
            group = {
                "date_iso": iso,
                "date_heading": ev["date_heading"],
                "events": [],
            }
            groups_map[iso] = group
            day_groups.append(group)
        groups_map[iso]["events"].append(ev)

    for group in day_groups:
        group["event_count"] = len(group["events"])

    selected_day_count = sum(
        1 for ev in filtered_events if ev["local_date"] == selected_date
    )
    user_options, action_options = _build_user_and_action_options()
    preview_anomalies = open_anomalies if show_all_open else open_anomalies[:2]

    context = {
        "active_nav": "admin_activity",
        "selected_date": selected_date,
        "selected_date_iso": selected_date.isoformat(),
        "selected_date_heading": _format_day_heading(selected_date),
        "selected_day_count": selected_day_count,
        "month_name": selected_date.strftime("%B").upper(),
        "year_num": selected_date.strftime("%Y"),
        "date_strip": _build_date_strip(selected_date, today),
        "prev_week_iso": (selected_date - timedelta(days=7)).isoformat(),
        "next_week_iso": (selected_date + timedelta(days=7)).isoformat(),
        "today_iso": today.isoformat(),
        "tab": tab,
        "anomaly_status": anomaly_status,
        "user_filter": user_filter,
        "action_filter": action_filter,
        "query": query,
        "user_options": user_options,
        "action_options": action_options,
        "open_anomalies": preview_anomalies,
        "open_anomalies_count": len(open_anomalies),
        "reviewed_anomalies_count": len(reviewed_anomalies),
        "show_all_open": show_all_open,
        "day_groups": day_groups,
        "shown_count": len(visible_events),
        "total_count": total_count,
        "has_more": has_more,
        "next_limit": limit + 20,
        "limit": limit,
    }

    if request.headers.get("HX-Request") == "true":
        return render(
            request,
            "integrity/admin/partials/system_activity_content.html",
            context,
        )
    return render(request, "integrity/admin/system_activity.html", context)


@admin_mode_required
@require_http_methods(["GET", "POST"])
def anomaly_detail(request, log_id):
    log_obj = (
        ActivityLog.objects.select_related("user", "role", "review", "review__reviewed_by")
        .filter(pk=log_id)
        .first()
    )
    if log_obj is None:
        raise Http404("Activity event not found.")

    all_events = _load_system_events(selected_date=None)
    event = next((ev for ev in all_events if ev["id"] == log_id), None)
    if event is None:
        event_date = timezone.localdate(log_obj.logged_at)
        dated_events = _load_system_events(selected_date=event_date)
        event = next((ev for ev in dated_events if ev["id"] == log_id), None)
    if event is None:
        raise Http404("Activity event not found.")

    review_error = ""
    if request.method == "POST":
        action_type = (request.POST.get("action") or "review").strip().lower()
        if action_type == "unreview":
            with transaction.atomic():
                deleted, _ = ActivityReview.objects.filter(activity_log=log_obj).delete()
                if deleted:
                    log_activity(
                        action="activity.unreview",
                        entity="activity_log",
                        entity_id=log_obj.pk,
                        user=request.user,
                        role=_admin_acting_role(request.user),
                        details={},
                    )
            return redirect("integrity:admin_anomaly_detail", log_id=log_obj.pk)

        note = (request.POST.get("note") or "").strip()
        if not note:
            review_error = "Please write a note before marking this anomaly as reviewed."
        else:
            with transaction.atomic():
                ActivityReview.objects.update_or_create(
                    activity_log=log_obj,
                    defaults={
                        "reviewed_by": request.user,
                        "reviewed_at": timezone.now(),
                        "note": note,
                    },
                )
                log_activity(
                    action="activity.review",
                    entity="activity_log",
                    entity_id=log_obj.pk,
                    user=request.user,
                    role=_admin_acting_role(request.user),
                    details={"note": note},
                )
            return redirect("integrity:admin_anomaly_detail", log_id=log_obj.pk)

    anomaly_meta = event["anomaly"] or {
        "severity": "medium",
        "severity_label": "Medium",
        "title": event["title"],
        "description": event["description"],
        "detail_summary": event["description"],
        "rule": "System audit event",
        "result": event["status_label"],
        "tags": [event["category"]],
        "timeline_steps": [
            {
                "title": event["title"],
                "time_display": event["time_display"],
                "icon_kind": "flag" if event["is_flagged"] else "activity",
                "is_flagged_step": event["is_flagged"],
            }
        ],
    }

    details = log_obj.details or {}
    device_val = details.get("device") or details.get("user_agent") or "Not recorded"
    network_val = details.get("network") or details.get("ip_address") or "Not recorded"
    result_val = details.get("result") or anomaly_meta.get("result") or event["status_label"]

    what_happened_rows = [
        {"label": "Account", "value": event["actor_full_name"]},
        {"label": "Rule", "value": anomaly_meta.get("rule") or "Audit rule"},
        {"label": "Device", "value": device_val},
        {"label": "Network", "value": network_val},
        {"label": "Result", "value": result_val},
    ]

    related_links = []
    if log_obj.user_id and log_obj.user:
        related_links.append(
            {
                "icon": "users",
                "label": f"View {event['actor_full_name']}",
                "href": reverse("accounts:admin_user_detail", args=[log_obj.user_id]),
            }
        )
        related_links.append(
            {
                "icon": "clock",
                "label": "See this user's activity in the log",
                "href": f"{reverse('integrity:admin_system_activity')}?user={log_obj.user_id}",
            }
        )
    if event["asset"]:
        related_links.append(
            {
                "icon": "box",
                "label": f"View {event['asset'].unit_number} in Inventory",
                "href": f"{reverse('assets:inventory')}?q={event['asset'].unit_number}",
            }
        )

    back_date = (request.GET.get("date") or "").strip()
    back_url = reverse("integrity:admin_system_activity")
    if back_date:
        back_url = f"{back_url}?date={back_date}"

    context = {
        "active_nav": "admin_activity",
        "event": event,
        "anomaly": anomaly_meta,
        "what_happened_rows": what_happened_rows,
        "timeline_steps": anomaly_meta.get("timeline_steps", []),
        "related_links": related_links,
        "back_url": back_url,
        "review_error": review_error,
        "draft_note": (request.POST.get("note") or "").strip() if request.method == "POST" else "",
    }
    status_code = 400 if review_error else 200
    return render(
        request,
        "integrity/admin/anomaly_detail.html",
        context,
        status=status_code,
    )
