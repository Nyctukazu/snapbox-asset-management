from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

# ---------------------------------------------------------------------------
# TODO: replace the placeholder data below with real queries.
# Keep this view as the *only* place that talks to other modules
# (assets, custody, integrity, operations) so those apps never import core.
# ---------------------------------------------------------------------------


ROLE_KINDS = {
    "Inventory Manager": "inventory-manager",
    "Assignment Officer": "assignment-officer",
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
    hour = (now or datetime.now()).hour
    if hour < 12:
        return "Good morning"
    if hour < 18:
        return "Good afternoon"
    return "Good evening"


def _heatmap():
    """10 weeks x 7 days. Level 0-4 (0 = no verification, 4 = most)."""
    a = [1, 4, 3, 2, 1, 4, 3]
    b = [4] * 7
    c = [3, 4, 1, 2, 3, 4, 1]
    d = [2, 4, 2, 4, 2, 4, 2]
    return [a, b, c, d, a, b, c, d, a, b]


def _status_breakdown(available, checked_out, attention):
    total = available + checked_out + attention
    pct = lambda n: round(n / total * 100) if total else 0  # noqa: E731
    p1 = pct(available)
    p2 = p1 + pct(checked_out)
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


@login_required
def home(request):
    user = request.user

    available, checked_out, attention = 11, 9, 5
    kpis = {
        "total": available + checked_out + attention,
        "available": available,
        "checked_out": checked_out,
        "attention": attention,
    }

    utilization = [
        ("Jun", 43), ("Jul", 58), ("Aug", 51),
        ("Sep", 74), ("Oct", 67), ("Nov", 82),
    ]
    utilization_bars = [
        {"month": m, "pct": p, "height": round(p * 1.2), "current": i == len(utilization) - 1}
        for i, (m, p) in enumerate(utilization)
    ]

    rooms = [("Media Room", 7), ("Storage A", 5), ("Main Hall", 4), ("Yadah Room", 2)]
    top = max(count for _, count in rooms)
    verification_due = [
        {"name": n, "count": c, "width": round(c / top * 100)} for n, c in rooms
    ]

    context = {
        "active_nav": "home",
        "greeting": _greeting(),
        "display_name": user.first_name or user.email,
        "unread_notifications": 3,
        "roles": _role_chips(user),
        # Admin Mode itself re-checks this and requires email verification.
        "can_use_admin_mode": user.can_enter_admin_mode,
        "kpis": kpis,
        "audit": {"percent": 72, "days": 90, "heatmap": _heatmap()},
        "status": _status_breakdown(available, checked_out, attention),
        "utilization": {
            "average": 63,
            "delta": "+15% vs Oct",
            "bars": utilization_bars,
        },
        "verification_due": verification_due,
        "verification_total": 18,
        "needs_attention": [
            {"name": "HP Monitor", "tag": "SAM-00002", "icon": "monitor",
             "location": "Storage Closet B", "chips": ["unusable", "damaged"]},
            {"name": "Old Monitor", "tag": "SAM-03002", "icon": "monitor",
             "location": "Yadah Room", "chips": ["unusable", "damaged"]},
            {"name": "Canon DSLR Camera", "tag": "SAM-00031", "icon": "camera",
             "location": "Media Room", "chips": ["available", "needs_repair"]},
        ],
        "recent_activity": [
            {
                "time": "6:35 AM",
                "title": "Checked out an asset to Flora Mayumi Sakura",
                "custodian": {
                    "initials": "FS",
                    "name": "Flora Mayumi Sakura",
                    "email": "floramsakura@gmail.com",
                    "meta": "Media Ministry · 0917 123 4567",
                },
                "assets": [
                    {"name": "Samsung A53", "tag": "SAM-00012", "icon": "camera",
                     "location": "", "chips": ["available", "good"]},
                ],
            },
            {
                "time": "7:01 AM",
                "title": "Audited 3 assets",
                "custodian": None,
                "assets": [
                    {"name": "HP Camera", "tag": "SAM-00531", "icon": "camera",
                     "location": "Media Room", "chips": ["checked_out", "good"]},
                    {"name": "Dell Monitor", "tag": "SAM-00532", "icon": "monitor",
                     "location": "", "chips": ["available", "needs_repair"]},
                    {"name": "Sony Monitor", "tag": "SAM-00533", "icon": "monitor",
                     "location": "", "chips": ["available", "good"]},
                ],
            },
        ],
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