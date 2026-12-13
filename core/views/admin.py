from datetime import datetime
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.admin_mode import (
    ADMIN_LAST_ACTIVITY,
    ADMIN_MODE_EXPIRES,
    ADMIN_MODE_TTL,
)

# ---------------------------------------------------------------------------
# TODO: replace the placeholder analytics/audit data below with real queries.
# Keep this view as the *only* place that talks to other modules
# (accounts, assets, custody, integrity, operations).
# ---------------------------------------------------------------------------

ADMIN_ROLE_KINDS = {
    "Super Admin": "super-admin",
    "User Admin": "user-admin",
    "Role Admin": "role-admin",
}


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


def admin_mode_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not request.user.can_enter_admin_mode:
            return redirect("core:home")

        now = timezone.now().timestamp()
        last_activity = request.session.get(ADMIN_LAST_ACTIVITY)
        expires_at = request.session.get(ADMIN_MODE_EXPIRES, 0)
        if last_activity is None:
            is_expired = now >= expires_at
        else:
            is_expired = now - last_activity >= ADMIN_MODE_TTL.total_seconds()

        if is_expired:
            request.session.pop(ADMIN_MODE_EXPIRES, None)
            request.session.pop(ADMIN_LAST_ACTIVITY, None)
            return redirect("accounts:admin_enter")

        request.session[ADMIN_LAST_ACTIVITY] = now
        request.session[ADMIN_MODE_EXPIRES] = now + ADMIN_MODE_TTL.total_seconds()
        return view(request, *args, **kwargs)

    return wrapped


@admin_mode_required
def dashboard(request):
    expires_ts = request.session[ADMIN_MODE_EXPIRES]
    expires_iso = datetime.fromtimestamp(
        expires_ts,
        tz=timezone.get_current_timezone(),
    ).isoformat()

    active_users_total = 12
    staff_roles_raw = [
        ("Inventory Manager", 7),
        ("Assignment Officer", 5),
        ("Role Admin", 3),
        ("User Admin", 4),
        ("Super Admin", 1),
    ]
    staff_roles = [
        {
            "name": name,
            "count": count,
            "pct": round(count / active_users_total * 100, 2) if active_users_total else 0,
            "href": "#",
        }
        for name, count in staff_roles_raw
    ]

    context = {
        "active_nav": "admin_dashboard",
        "admin_expires_at": expires_iso,
        "roles": _admin_role_chips(request.user),
        "kpis": [
            {
                "key": "active_users",
                "value": 12,
                "label": "Active users",
                "meta": "+2 vs last week",
                "meta_tone": "pass",
                "sparkline": "core/img/admin/sparkline-active-users.svg",
                "href": "#",
            },
            {
                "key": "pending_approval",
                "value": 3,
                "label": "Pending approval",
                "meta": "Oldest: 2 days",
                "meta_tone": "warn",
                "sparkline": "core/img/admin/sparkline-pending.svg",
                "href": "#",
            },
            {
                "key": "banned",
                "value": 1,
                "label": "Banned",
                "meta": "No change",
                "meta_tone": "muted",
                "sparkline": "core/img/admin/sparkline-banned.svg",
                "href": "#",
            },
            {
                "key": "admin_sessions",
                "value": 1,
                "label": "Admin sessions",
                "meta": f"Timeout in {_format_remaining(expires_ts)}",
                "meta_tone": "muted",
                "sparkline": "core/img/admin/sparkline-admin-sessions.svg",
                "href": "#",
                "is_timeout": True,
            },
        ],
        "needs_attention": {
            "open_count": 4,
            "items": [
                {
                    "id": "failed-logins",
                    "icon": "core/img/admin/icon-shield.svg",
                    "title": "Failed admin logins ×3",
                    "severity": "High",
                    "severity_kind": "high",
                    "severity_icon": "core/img/admin/icon-tri-dark.svg",
                    "meta": "Today, 8:12 AM",
                    "suggestion": "Suggested: lock account, review source IP",
                    "secondary_label": "Investigate",
                    "secondary_href": _safe_url("integrity:activity"),
                    "primary_label": "Lock account",
                    "primary_action": "lock",
                    "href": _safe_url("integrity:activity"),
                },
                {
                    "id": "pending-accounts",
                    "icon": "core/img/admin/icon-user-plus.svg",
                    "title": "3 accounts awaiting approval",
                    "severity": "Medium",
                    "severity_kind": "medium",
                    "severity_icon": "core/img/admin/icon-alert.svg",
                    "meta": "Oldest: 2 days",
                    "suggestion": "Suggested: review the oldest request first",
                    "secondary_label": "Review",
                    "secondary_href": "#",
                    "primary_label": "Approve all",
                    "primary_action": "approve_all",
                    "href": "#",
                },
                {
                    "id": "self-assigned",
                    "icon": "core/img/admin/icon-swap.svg",
                    "title": "Self-assigned asset",
                    "severity": "Medium",
                    "severity_kind": "medium",
                    "severity_icon": "core/img/admin/icon-alert.svg",
                    "meta": "SAM-00123",
                    "suggestion": "Suggested: reassign to another officer",
                    "secondary_label": "View asset",
                    "secondary_href": _safe_url("assets:inventory"),
                    "primary_label": "Reassign",
                    "primary_action": "reassign",
                    "href": _safe_url("assets:inventory"),
                },
                {
                    "id": "dormant-account",
                    "icon": "core/img/admin/icon-clock.svg",
                    "title": "Dormant account",
                    "severity": "Low",
                    "severity_kind": "low",
                    "severity_icon": "core/img/admin/icon-info.svg",
                    "meta": "No login · 60 days",
                    "suggestion": "Suggested: disable until owner confirms",
                    "secondary_label": "Dismiss",
                    "secondary_action": "dismiss",
                    "primary_label": "Disable",
                    "primary_action": "disable",
                    "href": "#",
                },
            ],
            "view_all_href": _safe_url("integrity:activity"),
        },
        "login_activity": {
            "range": "Last 7 days",
            "successful": 148,
            "failed": 3,
            "days": [
                {"label": "Mon", "success_px": 57.6, "failed_px": 0, "is_today": False},
                {"label": "Tue", "success_px": 70.4, "failed_px": 7, "is_today": False},
                {"label": "Wed", "success_px": 80, "failed_px": 0, "is_today": False},
                {"label": "Thu", "success_px": 64, "failed_px": 0, "is_today": False},
                {"label": "Fri", "success_px": 76.8, "failed_px": 0, "is_today": False},
                {"label": "Sat", "success_px": 25.6, "failed_px": 0, "is_today": False},
                {"label": "Sun", "success_px": 99.2, "failed_px": 7, "is_today": True},
            ],
            "note": "Failed attempts spiked today: 3 vs 0 last week.",
        },
        "security_posture": {
            "rows": [
                {
                    "label": "Admins with MFA",
                    "value": "3 of 4",
                    "tone": "warn",
                    "dot": "core/img/admin/dot-warn.svg",
                },
                {
                    "label": "Super Admin accounts",
                    "value": "1 only",
                    "tone": "warn",
                    "dot": "core/img/admin/dot-warn.svg",
                },
                {
                    "label": "Policy conflicts",
                    "value": "1 open",
                    "tone": "error",
                    "dot": "core/img/admin/dot-error.svg",
                },
                {
                    "label": "Access review",
                    "value": "Due in 12 days",
                    "tone": "pass",
                    "dot": "core/img/admin/dot-pass.svg",
                },
            ],
            "action_label": "Review policy flags",
            "action_href": _safe_url("integrity:activity"),
        },
        "assets_summary": {
            "label": "Assets",
            "value": "5 of 25 need attention",
            "href": _safe_url("assets:inventory"),
        },
        "last_backup": {
            "label": "Last backup",
            "value": "OK · 2:00 AM",
        },
        "system_health": {
            "storage_pct": 62,
            "failed_jobs": 0,
        },
        "staff_roles": {
            "active_users": active_users_total,
            "items": staff_roles,
        },
        "recent_activity": {
            "view_all_href": _safe_url("integrity:activity"),
            "filters": [
                {"key": "all", "label": "All"},
                {"key": "approvals", "label": "Approvals"},
                {"key": "roles", "label": "Roles"},
                {"key": "security", "label": "Security"},
            ],
            "items": [
                {
                    "title": "Account approved",
                    "meta": "Jewel D. · 10 min ago",
                    "icon": "core/img/admin/icon-check.svg",
                    "category": "approvals",
                },
                {
                    "title": "Role added: Inventory Manager",
                    "meta": "Ruth E. · 1 hr ago",
                    "icon": "core/img/admin/icon-users.svg",
                    "category": "roles",
                },
                {
                    "title": "Admin mode entered",
                    "meta": "Alyssa C. · 1 hr ago",
                    "icon": "core/img/admin/icon-lock.svg",
                    "category": "security",
                },
                {
                    "title": "Asset record updated",
                    "meta": "Ahron O. · 3 hrs ago",
                    "icon": "core/img/admin/icon-box-activity.svg",
                    "category": "assets",
                },
            ],
        },
    }
    return render(request, "core/admin/dashboard.html", context)