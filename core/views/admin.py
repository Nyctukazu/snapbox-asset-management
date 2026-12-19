from datetime import datetime, timedelta
import shutil

from django.conf import settings
from django.db.models import Count, F, Q
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.timesince import timesince

from accounts.admin_mode import ADMIN_MODE_EXPIRES
from accounts.decorators import admin_mode_required
from accounts.models import AdminSession, Role, User, UserSession
from assets.models import Asset
from integrity.models import ActivityLog

ADMIN_ROLE_KINDS = {
    "Super Admin": "super-admin",
    "User Admin": "user-admin",
    "Role Admin": "role-admin",
}

MANAGED_ROLE_ORDER = (
    Role.INVENTORY_MANAGER,
    Role.ASSIGNMENT_OFFICER,
    Role.ROLE_ADMIN,
    Role.USER_ADMIN,
    Role.SUPER_ADMIN,
)


def _admin_role_chips(user):
    chips = [
        {"label": r.name, "kind": ADMIN_ROLE_KINDS.get(r.name, "super-admin")}
        for r in user.roles.filter(is_admin=True)
    ]
    return chips or [{"label": "Super Admin", "kind": "super-admin"}]


def _safe_url(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return "#"


def _format_remaining(expires_ts):
    remaining = max(0, int(expires_ts - timezone.now().timestamp()))
    minutes, seconds = divmod(remaining, 60)
    return f"{minutes:02d}:{seconds:02d}"


def _active_admin_session_count(now):
    count = AdminSession.objects.filter(
        is_active=True,
        ended_at__isnull=True,
        expires_at__gt=now,
        session_version=F("user__session_version"),
    ).count()
    return max(1, count)


def _recent_activity_meta(log):
    action = log.action
    if action in ("account.approve", "account.reject"):
        category = "approvals"
        icon = "core/img/admin/icon-check.svg"
    elif action == "account.roles.update":
        category = "roles"
        icon = "core/img/admin/icon-users.svg"
    elif action.startswith(("auth.", "admin_mode.")) or action in (
        "account.ban",
        "account.activate",
        "account.sessions.revoke",
    ):
        category = "security"
        icon = "core/img/admin/icon-lock.svg"
    else:
        category = "assets"
        icon = "core/img/admin/icon-box-activity.svg"

    actor = (log.user.full_name or "Staff") if log.user_id and log.user else "System"
    label = action.replace(".", " ").replace("_", " ").capitalize()
    return {
        "title": label,
        "meta": f"{actor} · {timesince(log.logged_at)} ago",
        "icon": icon,
        "category": category,
    }


@admin_mode_required
def dashboard(request):
    now = timezone.now()
    admin_session = getattr(request, "admin_session", None)
    if admin_session is not None:
        expires_iso = timezone.localtime(admin_session.expires_at).isoformat()
        timeout_label = admin_session.format_remaining(now)
    else:
        expires_ts = request.session.get(ADMIN_MODE_EXPIRES, now.timestamp())
        expires_iso = datetime.fromtimestamp(
            expires_ts,
            tz=timezone.get_current_timezone(),
        ).isoformat()
        timeout_label = _format_remaining(expires_ts)

    users_qs = User.objects.all()
    active_users_qs = users_qs.filter(account_status=User.STATUS_ACTIVE, is_active=True)
    active_users_total = active_users_qs.count()
    new_active_7d = active_users_qs.filter(created_at__gte=now - timedelta(days=7)).count()
    pending_qs = users_qs.filter(
        account_status=User.STATUS_PENDING, email_verified=True
    ).order_by("created_at")
    pending_count = pending_qs.count()
    oldest_pending = pending_qs.first()
    oldest_pending_meta = (
        f"Oldest: {timesince(oldest_pending.created_at, now)}"
        if oldest_pending
        else "None pending"
    )
    banned_count = users_qs.filter(account_status=User.STATUS_BANNED).count()
    admin_sessions_count = _active_admin_session_count(now)

    role_counts = {
        role.name: role.active_count
        for role in Role.objects.filter(name__in=MANAGED_ROLE_ORDER).annotate(
            active_count=Count(
                "users",
                filter=Q(users__account_status=User.STATUS_ACTIVE, users__is_active=True),
            )
        )
    }
    users_url = _safe_url("accounts:admin_users")
    staff_roles = [
        {
            "name": name,
            "count": role_counts.get(name, 0),
            "pct": round(role_counts.get(name, 0) / active_users_total * 100, 2)
            if active_users_total
            else 0,
            "href": users_url,
        }
        for name in MANAGED_ROLE_ORDER
    ]

    active_assets_qs = Asset.objects.filter(is_archived=False)
    total_assets = active_assets_qs.count()
    attention_assets_count = active_assets_qs.filter(
        Q(status="unusable") | Q(condition__in=("damaged", "needs_repair"))
    ).count()

    activity_url = _safe_url("integrity:admin_system_activity")
    inventory_url = _safe_url("assets:inventory")

    failed_24h = ActivityLog.objects.filter(
        action="auth.login_failed",
        logged_at__gte=now - timedelta(hours=24),
    ).count()
    dormant_cutoff = now - timedelta(days=60)
    dormant_count = active_users_qs.filter(
        Q(last_login__lt=dormant_cutoff)
        | (Q(last_login__isnull=True) & Q(created_at__lt=dormant_cutoff))
    ).count()

    attention_items = []
    if failed_24h >= 3:
        attention_items.append(
            {
                "id": "failed-logins",
                "icon": "core/img/admin/icon-shield.svg",
                "title": f"Failed logins ×{failed_24h}",
                "severity": "High",
                "severity_kind": "high",
                "severity_icon": "core/img/admin/icon-tri-dark.svg",
                "meta": "Last 24 hours",
                "suggestion": "Review recent authentication failures in the audit log.",
                "secondary_label": "Users",
                "secondary_href": users_url,
                "primary_label": "Investigate",
                "primary_href": f"{activity_url}?filter=accounts",
                "href": f"{activity_url}?filter=accounts",
            }
        )
    if pending_count > 0:
        attention_items.append(
            {
                "id": "pending-accounts",
                "icon": "core/img/admin/icon-user-plus.svg",
                "title": f"{pending_count} account{'s' if pending_count != 1 else ''} awaiting approval",
                "severity": "Medium",
                "severity_kind": "medium",
                "severity_icon": "core/img/admin/icon-alert.svg",
                "meta": oldest_pending_meta,
                "suggestion": "Review pending account requests in User Control.",
                "secondary_label": "All users",
                "secondary_href": users_url,
                "primary_label": "Review queue",
                "primary_href": f"{users_url}?status=pending",
                "href": f"{users_url}?status=pending",
            }
        )
    if attention_assets_count > 0:
        attention_items.append(
            {
                "id": "attention-assets",
                "icon": "core/img/admin/icon-swap.svg",
                "title": f"{attention_assets_count} asset{'s' if attention_assets_count != 1 else ''} need attention",
                "severity": "Medium",
                "severity_kind": "medium",
                "severity_icon": "core/img/admin/icon-alert.svg",
                "meta": "Damaged, needs repair, or unusable",
                "suggestion": "Inspect flagged assets in Inventory.",
                "secondary_label": "Inventory",
                "secondary_href": inventory_url,
                "primary_label": "Inspect",
                "primary_href": f"{inventory_url}?condition=needs_repair",
                "href": f"{inventory_url}?condition=needs_repair",
            }
        )
    if dormant_count > 0:
        attention_items.append(
            {
                "id": "dormant-accounts",
                "icon": "core/img/admin/icon-clock.svg",
                "title": f"{dormant_count} dormant account{'s' if dormant_count != 1 else ''}",
                "severity": "Low",
                "severity_kind": "low",
                "severity_icon": "core/img/admin/icon-info.svg",
                "meta": "No sign-in in 60+ days",
                "suggestion": "Review inactive staff accounts in User Control.",
                "secondary_label": "Active users",
                "secondary_href": f"{users_url}?status=active",
                "primary_label": "Review",
                "primary_href": users_url,
                "href": users_url,
            }
        )

    local_today = timezone.localdate(now)
    day_dates = [local_today - timedelta(days=offset) for offset in range(6, -1, -1)]
    start_7d = timezone.make_aware(
        datetime.combine(day_dates[0], datetime.min.time()),
        timezone.get_current_timezone(),
    )
    login_counts = {d: {"success": 0, "failed": 0} for d in day_dates}
    for action, logged_at in ActivityLog.objects.filter(
        action__in=("auth.login", "auth.login_failed"),
        logged_at__gte=start_7d,
    ).values_list("action", "logged_at"):
        day = timezone.localdate(logged_at)
        if day in login_counts:
            key = "success" if action == "auth.login" else "failed"
            login_counts[day][key] += 1

    max_day_count = max(
        [max(c["success"], c["failed"]) for c in login_counts.values()] + [1]
    )
    login_days = [
        {
            "label": d.strftime("%a"),
            "success_px": max(6, round(login_counts[d]["success"] / max_day_count * 96))
            if login_counts[d]["success"]
            else 0,
            "failed_px": max(6, round(login_counts[d]["failed"] / max_day_count * 96))
            if login_counts[d]["failed"]
            else 0,
            "is_today": d == local_today,
        }
        for d in day_dates
    ]
    total_login_success = sum(c["success"] for c in login_counts.values())
    total_login_failed = sum(c["failed"] for c in login_counts.values())

    super_admin_count = role_counts.get(Role.SUPER_ADMIN, 0)
    broken_id = ActivityLog.verify_chain()
    chain_ok = broken_id is None

    disk = shutil.disk_usage(settings.BASE_DIR)
    storage_pct = round(disk.used / disk.total * 100) if disk.total else 0

    recent_logs = list(
        ActivityLog.objects.select_related("user").order_by("-logged_at", "-pk")[:8]
    )
    recent_items = [_recent_activity_meta(log) for log in recent_logs]

    context = {
        "active_nav": "admin_dashboard",
        "admin_expires_at": expires_iso,
        "roles": _admin_role_chips(request.user),
        "kpis": [
            {
                "key": "active_users",
                "value": active_users_total,
                "label": "Active users",
                "meta": f"+{new_active_7d} this week",
                "meta_tone": "pass" if new_active_7d else "muted",
                "sparkline": "core/img/admin/sparkline-active-users.svg",
                "href": f"{users_url}?status=active",
            },
            {
                "key": "pending_approval",
                "value": pending_count,
                "label": "Pending approval",
                "meta": oldest_pending_meta,
                "meta_tone": "warn" if pending_count else "pass",
                "sparkline": "core/img/admin/sparkline-pending.svg",
                "href": f"{users_url}?status=pending",
            },
            {
                "key": "banned",
                "value": banned_count,
                "label": "Banned",
                "meta": "Blocked accounts" if banned_count else "None banned",
                "meta_tone": "muted",
                "sparkline": "core/img/admin/sparkline-banned.svg",
                "href": f"{users_url}?status=banned",
            },
            {
                "key": "admin_sessions",
                "value": admin_sessions_count,
                "label": "Admin sessions",
                "meta": f"Timeout in {timeout_label}",
                "meta_tone": "muted",
                "sparkline": "core/img/admin/sparkline-admin-sessions.svg",
                "href": "#",
                "is_timeout": True,
            },
        ],
        "needs_attention": {
            "open_count": len(attention_items),
            "items": attention_items,
            "view_all_href": activity_url,
        },
        "login_activity": {
            "range": "Last 7 days",
            "successful": total_login_success,
            "failed": total_login_failed,
            "days": login_days,
            "note": (
                f"{total_login_failed} failed login attempt(s) in the last 7 days."
                if total_login_failed
                else "No failed login attempts recorded in the last 7 days."
            ),
        },
        "security_posture": {
            "rows": [
                {
                    "label": "Super Admin accounts",
                    "value": f"{super_admin_count} active",
                    "tone": "pass" if super_admin_count >= 1 else "warn",
                    "dot": "core/img/admin/dot-pass.svg"
                    if super_admin_count >= 1
                    else "core/img/admin/dot-warn.svg",
                },
                {
                    "label": "Audit log hash chain",
                    "value": "Intact" if chain_ok else f"Broken at #{broken_id}",
                    "tone": "pass" if chain_ok else "error",
                    "dot": "core/img/admin/dot-pass.svg"
                    if chain_ok
                    else "core/img/admin/dot-error.svg",
                },
                {
                    "label": "Admin Mode 2FA",
                    "value": "Email code active",
                    "tone": "pass",
                    "dot": "core/img/admin/dot-pass.svg",
                },
                {
                    "label": "Pending approvals",
                    "value": f"{pending_count} open",
                    "tone": "warn" if pending_count else "pass",
                    "dot": "core/img/admin/dot-warn.svg"
                    if pending_count
                    else "core/img/admin/dot-pass.svg",
                },
            ],
            "action_label": "Open audit log",
            "action_href": activity_url,
        },
        "assets_summary": {
            "label": "Assets",
            "value": f"{attention_assets_count} of {total_assets} need attention",
            "href": inventory_url,
        },
        "last_backup": {
            "label": "Last backup",
            "value": "Not configured",
        },
        "system_health": {
            "storage_pct": storage_pct,
            "failed_jobs": "Not configured",
        },
        "staff_roles": {
            "active_users": active_users_total,
            "items": staff_roles,
        },
        "recent_activity": {
            "view_all_href": activity_url,
            "filters": [
                {"key": "all", "label": "All"},
                {"key": "approvals", "label": "Approvals"},
                {"key": "roles", "label": "Roles"},
                {"key": "security", "label": "Security"},
            ],
            "items": recent_items,
        },
    }
    return render(request, "core/admin/dashboard.html", context)
