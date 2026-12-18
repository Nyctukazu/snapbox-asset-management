"""Views for querying QR label pools and generating HMAC-backed A4 (6x6) PDFs."""

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import Role

from .label_pdf import LABELS_PER_PAGE, page_count_for_labels
from .label_services import (
    LabelValidationError,
    list_label_pool,
    render_labels_pdf,
    resolve_labels_for_export,
)


def can_export_labels(user) -> bool:
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_viewer_only
        and (
            user.is_superadmin
            or user.has_role(Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER)
        )
    )


def _truthy(value, *, default=False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _extract_codes(params) -> list[str]:
    raw_list = params.getlist("codes") if hasattr(params, "getlist") else []
    codes: list[str] = []
    for entry in raw_list:
        for part in str(entry).split(","):
            cleaned = part.strip()
            if cleaned:
                codes.append(cleaned)
    return codes


def _extract_include_flags(params) -> tuple[bool, bool]:
    # Supports either ?include=unused&include=used OR ?include_unused=1&include_used=0
    include_list = params.getlist("include") if hasattr(params, "getlist") else []
    if include_list:
        normalized = {v.strip().lower() for v in include_list if v and v.strip()}
        return ("unused" in normalized), ("used" in normalized)
    return (
        _truthy(params.get("include_unused"), default=True),
        _truthy(params.get("include_used"), default=False),
    )


@login_required
@require_GET
def labels_page(request):
    """Redirect to the mobile menu labels view or inventory with labels context."""
    return redirect(f"{reverse('core:menu')}#manage-labels")


@login_required
@require_GET
def labels_data(request):
    """Return real unused/used label counts and filtered label rows (JSON or HTMX)."""
    branch = request.GET.get("branch", "")
    from_code = request.GET.get("from", "").strip() or None
    to_code = request.GET.get("to", "").strip() or None
    status_filter = request.GET.get("filter", "all")
    search = request.GET.get("q", "")
    selected_set = set(_extract_codes(request.GET))

    try:
        limit = int(request.GET.get("limit", "60"))
    except ValueError:
        limit = 60
    limit = max(1, min(limit, 360))

    try:
        data = list_label_pool(
            branch=branch or None,
            from_code=from_code,
            to_code=to_code,
            status_filter=status_filter,
            search=search,
            limit=limit,
        )
    except LabelValidationError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    allow_export = can_export_labels(request.user)
    items = []
    for item in data["items"]:
        entry = {
            "code": item["code"],
            "status": item["status"],
            "label_kind": item["label_kind"],
            "asset_name": item["asset_name"],
            "asset_location": item["asset_location"],
            "meta": item["meta"],
            "search_text": item["search_text"],
            "selected": item["code"] in selected_set,
        }
        if allow_export:
            entry["qr_payload"] = item["qr_payload"]
        items.append(entry)

    if request.headers.get("HX-Request") == "true":
        return render(
            request,
            "assets/partials/label_rows.html",
            {
                "items": items,
                "range_error": data["range_error"],
            },
        )

    return JsonResponse(
        {
            "ok": True,
            "can_export": allow_export,
            "branch": data["branch"],
            "branches": data["branches"],
            "unused_count": data["unused_count"],
            "used_count": data["used_count"],
            "branch_used_count": data["branch_used_count"],
            "default_from": data["default_from"],
            "default_to": data["default_to"],
            "status_filter": data["status_filter"],
            "range_span": data["range_span"],
            "range_error": data["range_error"],
            "labels_per_page": LABELS_PER_PAGE,
            "items": items,
        }
    )


@login_required
@require_http_methods(["GET", "POST"])
def labels_pdf(request):
    """Generate an exact A4 (6x6, 30mm x 40mm) Figma QR label PDF (inline or download)."""
    if not can_export_labels(request.user):
        return JsonResponse(
            {
                "ok": False,
                "error": "You need Inventory Manager or Assignment Officer permissions to export signed QR labels.",
            },
            status=403,
        )

    params = request.POST if request.method == "POST" else request.GET
    mode = params.get("mode", "range")
    from_code = params.get("from", "").strip() or None
    to_code = params.get("to", "").strip() or None
    include_unused, include_used = _extract_include_flags(params)
    selected_codes = _extract_codes(params)
    download = _truthy(params.get("download"), default=False)
    summary_only = _truthy(params.get("summary"), default=False)

    try:
        if summary_only:
            labels = resolve_labels_for_export(
                mode=mode,
                from_code=from_code,
                to_code=to_code,
                include_unused=include_unused,
                include_used=include_used,
                selected_codes=selected_codes,
            )
            return JsonResponse(
                {
                    "ok": True,
                    "count": len(labels),
                    "pages": page_count_for_labels(len(labels)),
                    "labels_per_page": LABELS_PER_PAGE,
                    "first_code": labels[0].code,
                    "last_code": labels[-1].code,
                    "unused_in_export": sum(1 for item in labels if item.status == "unused"),
                    "used_in_export": sum(1 for item in labels if item.status == "used"),
                }
            )

        pdf_bytes, labels, filename = render_labels_pdf(
            mode=mode,
            from_code=from_code,
            to_code=to_code,
            include_unused=include_unused,
            include_used=include_used,
            selected_codes=selected_codes,
        )
    except LabelValidationError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    disposition = "attachment" if download else "inline"
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
    response["X-SnapBox-Label-Count"] = str(len(labels))
    response["X-SnapBox-Page-Count"] = str(page_count_for_labels(len(labels)))
    response["Cache-Control"] = "no-store"
    return response
