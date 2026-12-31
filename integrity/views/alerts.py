"""Read-only mobile Admin Activity Alerts views.

Modular monolith boundary: imports ONLY from django, accounts, and integrity.
NEVER imports from assets, custody, or operations.

Security contract:
- Always checks ``request.user.can_enter_admin_mode`` server-side (never viewport/shell).
- Responses are strictly read-only and carry ``Cache-Control: no-store``.
- Full resolution/containment actions still live behind elevated Admin Mode
  (15-minute session timeout + email verification).
"""

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from integrity.models import ActivityLog
from integrity.services import _detect_anomaly_log_pks


_SENSITIVE_DETAIL_KEYS = frozenset(
    {"password", "token", "otp", "code", "secret", "sig", "hmac", "raw_payload"}
)

_ACTION_TITLES = {
    "auth.login_failed": "Failed sign-in burst",
    "auth.lockout": "Account lockout triggered",
    "auth.admin_login_lockout": "Admin login lockout triggered",
    "admin_mode.failed": "Failed Admin Mode verification",
    "admin_mode.auth_failed": "Failed Admin Mode verification",
    "admin_mode.lockout": "Admin Mode lockout triggered",
    "custody.checkout": "Flagged check-out activity",
    "asset.audit": "Rapid bulk audit change",
    "asset.condition": "Rapid bulk condition change",
    "asset.update": "Rapid bulk asset update",
    "account.ban": "Account banned",
    "label.invalid_hmac": "Invalid QR signature detected",
}


def _actor_label(log):
    if log.user_id and log.user is not None:
        full = f"{log.user.first_name} {log.user.last_name}".strip()
        return full or log.user.email
    return "System"


def _severity_for(log):
    details = log.details or {}
    if details.get("critical") or log.action in (
        "auth.lockout",
        "auth.admin_login_lockout",
        "admin_mode.lockout",
        "admin_mode.failed",
        "admin_mode.auth_failed",
        "label.invalid_hmac",
    ):
        return ("High", "danger")
    return ("Medium", "warn")


def _safe_details(details):
    if not isinstance(details, dict):
        return []
    rows = []
    for key, value in details.items():
        if str(key).lower() in _SENSITIVE_DETAIL_KEYS:
            continue
        if value in (None, "", [], {}):
            continue
        rows.append(
            {
                "label": str(key).replace("_", " ").capitalize(),
                "value": str(value)[:160],
            }
        )
    return rows[:8]


def _serialize_alert(log):
    severity_label, severity_tone = _severity_for(log)
    local_dt = timezone.localtime(log.logged_at)
    reviewed = hasattr(log, "review") and log.review is not None
    entity_label = f"{log.entity} #{log.entity_id}" if log.entity_id else log.entity
    return {
        "id": log.pk,
        "title": _ACTION_TITLES.get(
            log.action, log.action.replace(".", " ").replace("_", " ").capitalize()
        ),
        "action": log.action,
        "severity_label": severity_label,
        "severity_tone": severity_tone,
        "entity_label": entity_label,
        "actor_name": _actor_label(log),
        "role_name": log.role.name if log.role_id else "System",
        "local_time": local_dt.strftime("%b %d · %I:%M %p").lstrip("0"),
        "is_reviewed": reviewed,
        "detail_url": reverse("integrity:admin_alert_detail_mobile", args=[log.pk]),
        "admin_detail_url": reverse("integrity:admin_anomaly_detail", args=[log.pk]),
    }


@login_required
@require_GET
def admin_alerts_mobile(request):
    """Read-only anomaly alert list for admin roles (never cached by SW)."""
    if not request.user.can_enter_admin_mode:
        return HttpResponseForbidden("Admin role required.")

    state = (request.GET.get("state") or "open").strip().lower()
    if state not in ("open", "all"):
        state = "open"

    logs = list(
        ActivityLog.objects.select_related("user", "role", "review")
        .only(
            "id",
            "user_id",
            "role_id",
            "action",
            "entity",
            "entity_id",
            "logged_at",
            "details",
            "user__first_name",
            "user__last_name",
            "user__email",
            "role__name",
            "review__id",
        )
        .order_by("-logged_at", "-id")[:1000]
    )
    logs.reverse()
    anomaly_pks = _detect_anomaly_log_pks(logs, system_mode=True)

    all_alerts = [_serialize_alert(log) for log in reversed(logs) if log.pk in anomaly_pks]
    open_count = sum(1 for item in all_alerts if not item["is_reviewed"])
    filtered = all_alerts if state == "all" else [a for a in all_alerts if not a["is_reviewed"]]

    page_size = 15
    try:
        page = max(1, int(request.GET.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    offset = (page - 1) * page_size
    page_alerts = filtered[offset : offset + page_size]
    has_next = len(filtered) > offset + page_size
    append_only = request.GET.get("append") == "1"

    ctx = {
        "active_nav": "admin_alerts",
        "state": state,
        "alerts": page_alerts,
        "page": page,
        "has_next": has_next,
        "next_page": page + 1 if has_next else None,
        "append_only": append_only,
        "open_count": open_count,
        "total_count": len(all_alerts),
    }
    is_inner_htmx = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Target") != "sb-page-content"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )
    template = (
        "integrity/partials/mobile_admin_alert_list.html"
        if is_inner_htmx
        else "integrity/mobile_admin_alerts.html"
    )
    response = render(request, template, ctx)
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_GET
def admin_alert_detail_mobile(request, log_id):
    """Read-only alert summary fragment for tapping an alert on mobile."""
    if not request.user.can_enter_admin_mode:
        return HttpResponseForbidden("Admin role required.")

    log = get_object_or_404(
        ActivityLog.objects.select_related("user", "role", "review"),
        pk=log_id,
    )
    alert = _serialize_alert(log)
    response = render(
        request,
        "integrity/partials/mobile_admin_alert_detail.html",
        {
            "alert": alert,
            "details": _safe_details(log.details),
        },
    )
    response["Cache-Control"] = "no-store"
    return response
