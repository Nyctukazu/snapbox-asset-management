"""Label pool queries, range/selection filtering, and HMAC-signed PDF orchestration.

Owned by the ``assets`` app; calls ``integrity.services`` for HMAC-SHA256 QR
payload signing and never imports ``operations`` or ``custody``.
"""

from dataclasses import dataclass
import re

from django.apps import apps
from django.conf import settings

from integrity.services import build_qr_payload

from .label_pdf import (
    LABELS_PER_PAGE,
    PrintableLabel,
    build_a4_labels_pdf,
    page_count_for_labels,
)
from .models import Asset

DEFAULT_BRANCH_PREFIX = getattr(settings, "SNAPBOX_DEFAULT_BRANCH_PREFIX", "MNL").strip().upper()
DEFAULT_CODE_WIDTH = 5
DEFAULT_POOL_CAPACITY = 99_999
MAX_PDF_LABELS = 360  # Up to 10 full A4 sheets (36 labels/page) per export
DEFAULT_LIST_WINDOW = 36

_CODE_RE = re.compile(r"^([A-Z]{2,6})-(\d{1,7})$")


class LabelValidationError(ValueError):
    """Raised when a label range, branch prefix, or selection is invalid."""


@dataclass(frozen=True)
class ParsedLabelCode:
    prefix: str
    number: int
    width: int
    code: str


def normalize_branch_prefix(raw_branch: str | None) -> str:
    cleaned = (raw_branch or DEFAULT_BRANCH_PREFIX).strip().upper()
    if not re.fullmatch(r"[A-Z]{2,6}", cleaned):
        raise LabelValidationError(
            "Branch prefix must be 2 to 6 uppercase letters (e.g. MNL, CEB, DVO)."
        )
    return cleaned


def parse_label_code(raw_code: str | None) -> ParsedLabelCode:
    cleaned = (raw_code or "").strip().upper()
    match = _CODE_RE.match(cleaned)
    if not match:
        raise LabelValidationError(
            f"Invalid label code '{raw_code}'. Expected branch-prefixed format like {DEFAULT_BRANCH_PREFIX}-00001."
        )
    prefix, digits = match.group(1), match.group(2)
    number = int(digits)
    if number < 1 or number > DEFAULT_POOL_CAPACITY:
        raise LabelValidationError(
            f"Label sequence number must be between 1 and {DEFAULT_POOL_CAPACITY}."
        )
    width = max(DEFAULT_CODE_WIDTH, len(digits))
    formatted = format_label_code(prefix, number, width=width)
    return ParsedLabelCode(prefix=prefix, number=number, width=width, code=formatted)


def format_label_code(prefix: str, number: int, *, width: int = DEFAULT_CODE_WIDTH) -> str:
    return f"{prefix.strip().upper()}-{int(number):0{width}d}"


def _deployed_assets_by_code() -> dict[str, dict]:
    """Query non-archived, officially tagged assets keyed by uppercase unit_number.

    Excludes internal ``AUTO-*`` codes assigned to untagged stored assets.
    """
    rows = (
        Asset.objects.filter(is_archived=False)
        .exclude(unit_number__isnull=True)
        .exclude(unit_number="")
        .exclude(unit_number__istartswith="AUTO-")
        .values("id", "unit_number", "name", "model", "location", "status", "condition")
        .order_by("unit_number")
    )
    deployed: dict[str, dict] = {}
    for row in rows:
        code = row["unit_number"].strip().upper()
        display_name = (row["name"] or "").strip()
        if not display_name or display_name == "Untitled Asset":
            display_name = (row["model"] or "").strip() or "Asset"
        location = (row["location"] or "").strip()
        meta_parts = [p for p in (display_name, location) if p]
        deployed[code] = {
            "asset_id": row["id"],
            "code": code,
            "asset_name": display_name,
            "asset_location": location,
            "meta": " · ".join(meta_parts),
            "status_display": (row["status"] or "").replace("_", " ").title(),
        }
    return deployed


def _unavailable_label_codes() -> set[str]:
    """Return uppercase label codes that are revoked or belong to archived assets
    and therefore MUST NOT be recycled as unused stickers."""
    codes: set[str] = set()
    archived_codes = (
        Asset.objects.filter(is_archived=True)
        .exclude(unit_number__isnull=True)
        .exclude(unit_number="")
        .exclude(unit_number__istartswith="AUTO-")
        .values_list("unit_number", flat=True)
    )
    for raw in archived_codes:
        cleaned = (raw or "").strip().upper()
        if cleaned:
            codes.add(cleaned)

    try:
        qr_label_model = apps.get_model("operations", "QRLabel")
    except LookupError:
        qr_label_model = None
    if qr_label_model is not None:
        revoked_codes = qr_label_model.objects.filter(
            revoked_at__isnull=False
        ).values_list("label_code", flat=True)
        for raw in revoked_codes:
            cleaned = (raw or "").strip().upper()
            if cleaned:
                codes.add(cleaned)
    return codes


def _numbers_for_branch(codes, branch: str) -> set[int]:
    nums: set[int] = set()
    prefix_dash = f"{branch}-"
    for code in codes:
        if code.startswith(prefix_dash):
            match = _CODE_RE.match(code)
            if match:
                nums.add(int(match.group(2)))
    return nums


def _discover_branches(deployed: dict[str, dict]) -> list[str]:
    branches = [DEFAULT_BRANCH_PREFIX]
    seen = {DEFAULT_BRANCH_PREFIX}
    for code in deployed:
        match = _CODE_RE.match(code)
        if match:
            prefix = match.group(1)
            if prefix not in seen:
                seen.add(prefix)
                branches.append(prefix)
    return branches


def _used_numbers_for_branch(deployed: dict[str, dict], branch: str) -> set[int]:
    used_nums: set[int] = set()
    prefix_dash = f"{branch}-"
    for code in deployed:
        if code.startswith(prefix_dash):
            match = _CODE_RE.match(code)
            if match:
                used_nums.add(int(match.group(2)))
    return used_nums


def _first_unused_number(used_nums: set[int]) -> int:
    n = 1
    while n in used_nums and n <= DEFAULT_POOL_CAPACITY:
        n += 1
    return min(n, DEFAULT_POOL_CAPACITY)


def _serialize_label_item(code: str, deployed_info: dict | None) -> dict:
    if deployed_info is not None:
        status = "used"
        label_kind = "asset"
        meta = deployed_info["meta"]
        asset_name = deployed_info["asset_name"]
        asset_location = deployed_info["asset_location"]
        search_blob = f"{code} {asset_name} {asset_location} used".strip()
    else:
        status = "unused"
        label_kind = "batch"
        meta = ""
        asset_name = ""
        asset_location = ""
        search_blob = f"{code} unused"

    return {
        "code": code,
        "status": status,
        "label_kind": label_kind,
        "asset_name": asset_name,
        "asset_location": asset_location,
        "meta": meta,
        "search_text": search_blob,
        "qr_payload": build_qr_payload(code, label_kind=label_kind),
    }


def list_label_pool(
    *,
    branch: str | None = None,
    from_code: str | None = None,
    to_code: str | None = None,
    status_filter: str = "all",
    search: str = "",
    limit: int = DEFAULT_LIST_WINDOW,
) -> dict:
    """Query real unused and used QR label pools for the Manage Labels UI."""
    deployed = _deployed_assets_by_code()
    unavailable = _unavailable_label_codes()
    branches = _discover_branches(deployed)

    active_branch = DEFAULT_BRANCH_PREFIX
    if branch and branch.strip():
        active_branch = normalize_branch_prefix(branch)
    elif from_code and _CODE_RE.match(from_code.strip().upper()):
        try:
            active_branch = parse_label_code(from_code).prefix
        except LabelValidationError:
            active_branch = DEFAULT_BRANCH_PREFIX

    used_nums_in_branch = _used_numbers_for_branch(deployed, active_branch)
    unavailable_nums_in_branch = _numbers_for_branch(unavailable, active_branch)
    reserved_nums_in_branch = used_nums_in_branch | unavailable_nums_in_branch
    used_count = len(deployed)
    unused_count = max(0, DEFAULT_POOL_CAPACITY - len(reserved_nums_in_branch))

    first_unused = _first_unused_number(reserved_nums_in_branch)
    default_from = format_label_code(active_branch, first_unused)
    default_to = format_label_code(
        active_branch, min(DEFAULT_POOL_CAPACITY, first_unused + LABELS_PER_PAGE - 1)
    )

    norm_filter = (status_filter or "all").strip().lower()
    if norm_filter not in ("all", "unused", "used"):
        norm_filter = "all"
    query = (search or "").strip().lower()

    items: list[dict] = []
    seen_codes: set[str] = set()

    # If a valid range was supplied, build items across that range
    range_error = ""
    if from_code and to_code:
        try:
            start = parse_label_code(from_code)
            end = parse_label_code(to_code)
            if start.prefix != end.prefix:
                raise LabelValidationError(
                    f"Range start ({start.prefix}) and end ({end.prefix}) must use the same branch prefix."
                )
            if start.number > end.number:
                raise LabelValidationError("Range 'From' code must be less than or equal to 'To' code.")
            span = end.number - start.number + 1
            capped_end = min(end.number, start.number + max(limit, MAX_PDF_LABELS) - 1)
            width = max(start.width, end.width)
            for num in range(start.number, capped_end + 1):
                code = format_label_code(start.prefix, num, width=width)
                if code in unavailable and code not in deployed:
                    continue
                item = _serialize_label_item(code, deployed.get(code))
                if norm_filter != "all" and item["status"] != norm_filter:
                    continue
                if query and query not in item["search_text"].lower():
                    continue
                items.append(item)
                seen_codes.add(code)
                if len(items) >= limit:
                    break
            range_span = span
        except LabelValidationError as exc:
            range_error = str(exc)
            range_span = 0
    else:
        range_span = 0
        # 1. If user typed an exact branch-prefixed code in search, surface it even if unused
        if query and _CODE_RE.match(query.upper()):
            try:
                exact = parse_label_code(query.upper()).code
            except LabelValidationError:
                exact = ""
            if exact and (exact in deployed or exact not in unavailable):
                exact_item = _serialize_label_item(exact, deployed.get(exact))
                if norm_filter == "all" or exact_item["status"] == norm_filter:
                    items.append(exact_item)
                    seen_codes.add(exact)

        # 2. Add unused codes from the active branch sequence
        if norm_filter in ("all", "unused"):
            unused_target = limit if norm_filter == "unused" else max(12, limit // 2)
            num = first_unused
            added_unused = 0
            while added_unused < unused_target and num <= DEFAULT_POOL_CAPACITY:
                if num not in reserved_nums_in_branch:
                    code = format_label_code(active_branch, num)
                    if code not in seen_codes:
                        item = _serialize_label_item(code, None)
                        if not query or query in item["search_text"].lower():
                            items.append(item)
                            seen_codes.add(code)
                            added_unused += 1
                num += 1
                if num - first_unused > 500:
                    break

        # 3. Add real deployed assets from DB
        if norm_filter in ("all", "used"):
            for code, info in deployed.items():
                if code in seen_codes:
                    continue
                item = _serialize_label_item(code, info)
                if query and query not in item["search_text"].lower():
                    continue
                items.append(item)
                seen_codes.add(code)
                if len(items) >= limit:
                    break

    return {
        "branch": active_branch,
        "branches": branches,
        "unused_count": unused_count,
        "used_count": used_count,
        "branch_used_count": len(used_nums_in_branch),
        "default_from": default_from,
        "default_to": default_to,
        "status_filter": norm_filter,
        "search": search,
        "range_span": range_span,
        "range_error": range_error,
        "labels_per_page": LABELS_PER_PAGE,
        "items": items,
    }


def resolve_labels_for_export(
    *,
    mode: str = "range",
    from_code: str | None = None,
    to_code: str | None = None,
    include_unused: bool = True,
    include_used: bool = False,
    selected_codes: list[str] | None = None,
) -> list[PrintableLabel]:
    """Resolve and HMAC-sign the exact ordered list of labels for A4 PDF export."""
    deployed = _deployed_assets_by_code()
    unavailable = _unavailable_label_codes()
    norm_mode = (mode or "range").strip().lower()
    if norm_mode not in ("range", "selected"):
        raise LabelValidationError(f"Unsupported label export mode '{mode}'.")

    resolved: list[PrintableLabel] = []

    if norm_mode == "selected":
        raw_codes = [c.strip().upper() for c in (selected_codes or []) if c and c.strip()]
        # Deduplicate while preserving user selection order
        unique_codes = list(dict.fromkeys(raw_codes))
        if not unique_codes:
            raise LabelValidationError("Select at least one QR label before generating a PDF.")
        if len(unique_codes) > MAX_PDF_LABELS:
            raise LabelValidationError(
                f"You can export at most {MAX_PDF_LABELS} labels ({page_count_for_labels(MAX_PDF_LABELS)} A4 pages) per PDF."
            )
        for code in unique_codes:
            is_used = code in deployed
            if not is_used:
                if code.startswith("AUTO-"):
                    raise LabelValidationError(
                        f"Internal stored code '{code}' cannot be exported as an official QR label."
                    )
                # Validate format for newly printed unused stickers
                code = parse_label_code(code).code
                is_used = code in deployed
            if not is_used and code in unavailable:
                raise LabelValidationError(
                    f"Label '{code}' is revoked or archived and cannot be re-exported."
                )
            label_kind = "asset" if is_used else "batch"
            resolved.append(
                PrintableLabel(
                    code=code,
                    payload=build_qr_payload(code, label_kind=label_kind),
                    status="used" if is_used else "unused",
                    label_kind=label_kind,
                )
            )
        return resolved

    # Range mode
    if not include_unused and not include_used:
        raise LabelValidationError("Enable at least one Include filter (Unused or Used).")

    start = parse_label_code(from_code)
    end = parse_label_code(to_code)
    if start.prefix != end.prefix:
        raise LabelValidationError(
            f"Range start ({start.prefix}) and end ({end.prefix}) must use the same branch prefix."
        )
    if start.number > end.number:
        raise LabelValidationError("Range 'From' code must be less than or equal to 'To' code.")

    width = max(start.width, end.width)
    for num in range(start.number, end.number + 1):
        code = format_label_code(start.prefix, num, width=width)
        is_used = code in deployed
        if not is_used and code in unavailable:
            continue
        if is_used and not include_used:
            continue
        if not is_used and not include_unused:
            continue
        label_kind = "asset" if is_used else "batch"
        resolved.append(
            PrintableLabel(
                code=code,
                payload=build_qr_payload(code, label_kind=label_kind),
                status="used" if is_used else "unused",
                label_kind=label_kind,
            )
        )
        if len(resolved) > MAX_PDF_LABELS:
            raise LabelValidationError(
                f"Range matches more than {MAX_PDF_LABELS} labels ({page_count_for_labels(MAX_PDF_LABELS)} A4 pages). Narrow the range and try again."
            )

    if not resolved:
        raise LabelValidationError("No labels matched the requested range and include filters.")

    return resolved


def render_labels_pdf(
    *,
    mode: str = "range",
    from_code: str | None = None,
    to_code: str | None = None,
    include_unused: bool = True,
    include_used: bool = False,
    selected_codes: list[str] | None = None,
    compress: bool = True,
) -> tuple[bytes, list[PrintableLabel], str]:
    """Resolve, HMAC-sign, and render an A4 (6x6) PDF.

    Returns ``(pdf_bytes, labels, suggested_filename)``.
    """
    labels = resolve_labels_for_export(
        mode=mode,
        from_code=from_code,
        to_code=to_code,
        include_unused=include_unused,
        include_used=include_used,
        selected_codes=selected_codes,
    )
    if len(labels) == 1:
        filename = f"snapbox-label-{labels[0].code}.pdf"
    else:
        filename = f"snapbox-labels-{labels[0].code}-to-{labels[-1].code}.pdf"
    pdf_bytes = build_a4_labels_pdf(
        labels,
        title=f"SnapBox QR Labels ({labels[0].code} - {labels[-1].code})",
        compress=compress,
    )
    return pdf_bytes, labels, filename
