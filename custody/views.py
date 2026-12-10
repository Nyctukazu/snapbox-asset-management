from django.contrib.auth.decorators import login_required
from django.shortcuts import render

FILTERS = [("all", "All"), ("holding", "Holding assets"),
           ("none", "Not holding any"), ("overdue", "Has overdue items")]
PAGE_SIZE = 5

def custodians(request):
    current = request.GET.get("filter", "all")
    page = max(int(request.GET.get("page", 1)), 1)
    qs = Custodian.objects.annotate(asset_count=Count("assets"))   # adjust to your related name
    if current == "holding":   qs = qs.filter(asset_count__gt=0)
    elif current == "none":    qs = qs.filter(asset_count=0)
    elif current == "overdue": qs = qs.filter(...)                 # depends on your due-date model
    total = qs.count()
    ctx = {
        "filters": FILTERS, "current": current, "total": total,
        "custodians": qs[(page - 1) * PAGE_SIZE : page * PAGE_SIZE],
        "shown": min(page * PAGE_SIZE, total),
        "next_page": page + 1 if page * PAGE_SIZE < total else None,
    }
    is_htmx = request.headers.get("HX-Request") and not request.headers.get("HX-History-Restore-Request")
    return render(request, "core/partials/custodian_list.html" if is_htmx else "core/custodian.html", ctx)

@login_required
def custodian(request):

    context = {
        "active_nav": "custodian",
    }
    return render(request, "custody/custodian.html", context)