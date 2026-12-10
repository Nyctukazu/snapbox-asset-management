from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

# ---------------------------------------------------------------------------
# TODO: replace the placeholder data below with real queries.
# Keep this view as the *only* place that talks to other modules
# (assets, custody, integrity, operations) so those apps never import core.
# ---------------------------------------------------------------------------
FILTERS = [("all", "All"), ("available", "Available"), ("checked_out", "Checked Out"),
           ("stored", "Stored"), ("unusable", "Unusable")]
PAGE_SIZE = 7

def inventory(request):
    status = request.GET.get("status", "all")
    page = max(int(request.GET.get("page", 1)), 1)
    qs = Asset.objects.all() if status == "all" else Asset.objects.filter(status=status)
    total = qs.count()
    ctx = {
        "filters": FILTERS, "status": status, "total": total,
        "assets": qs[(page - 1) * PAGE_SIZE : page * PAGE_SIZE],
        "shown": min(page * PAGE_SIZE, total),
        "next_page": page + 1 if page * PAGE_SIZE < total else None,
    }
    is_htmx = request.headers.get("HX-Request") and not request.headers.get("HX-History-Restore-Request")
    return render(request, "core/partials/inventory_list.html" if is_htmx else "core/inventory.html", ctx)

@login_required
def inventory(request):

    context = {
        "active_nav": "inventory",
    }
    return render(request, "assets/inventory.html", context)