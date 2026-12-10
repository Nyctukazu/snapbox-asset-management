from django.utils import timezone
from django.utils.dateparse import parse_date

def label_context(asset):
    expiry = asset.get("warranty_expiry")
    if isinstance(expiry, str):
        expiry = parse_date(expiry)
    days = (expiry - timezone.localdate()).days if expiry else None
    return {"warranty_date": expiry, "warranty_days": days,
            "warranty_status": "Not set" if days is None else "Active" if days >= 0 else "Expired"}
