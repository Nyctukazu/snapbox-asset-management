import re

from django.utils import timezone
from django.utils.dateparse import parse_date

_OFFICIAL_LABEL_CODE_RE = re.compile(r"^[A-Z]{2,6}-\d{1,7}$")


def label_context(asset, db_asset=None):
    expiry = asset.get("warranty_expiry")
    if isinstance(expiry, str):
        expiry = parse_date(expiry)
    days = (expiry - timezone.localdate()).days if expiry else None

    qr_label_linked = False
    qr_label_code = None
    qr_label_linked_at = None

    if db_asset is not None:
        active_label = (
            db_asset.qr_labels.filter(revoked_at__isnull=True)
            .order_by("-linked_at")
            .first()
        )
        if active_label is not None:
            qr_label_linked = True
            qr_label_code = active_label.label_code
            qr_label_linked_at = active_label.linked_at
        else:
            candidate = (db_asset.unit_number or "").strip().upper()
            if (
                candidate
                and _OFFICIAL_LABEL_CODE_RE.fullmatch(candidate)
                and not db_asset.qr_labels.filter(
                    label_code__iexact=candidate, revoked_at__isnull=False
                ).exists()
            ):
                qr_label_linked = True
                qr_label_code = candidate
                qr_label_linked_at = db_asset.created_at

    return {
        "warranty_date": expiry,
        "warranty_days": days,
        "warranty_status": "Not set" if days is None else "Active" if days >= 0 else "Expired",
        "qr_label_linked": qr_label_linked,
        "qr_label_code": qr_label_code,
        "qr_label_linked_at": qr_label_linked_at,
    }
