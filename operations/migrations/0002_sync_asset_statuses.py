import re

from django.db import migrations

_OFFICIAL_QR_CODE_RE = re.compile(r"^[A-Z]{2,6}-\d{1,7}$")
_UNUSABLE_CONDITIONS = {"needs_repair", "damaged"}


def sync_asset_statuses(apps, schema_editor):
    Asset = apps.get_model("assets", "Asset")
    Assignment = apps.get_model("custody", "Assignment")
    QRLabel = apps.get_model("operations", "QRLabel")

    checked_out_ids = set(
        Assignment.objects.filter(returned_at__isnull=True).values_list("asset_id", flat=True)
    )
    active_qr_asset_ids = set(
        QRLabel.objects.filter(asset__isnull=False, revoked_at__isnull=True).values_list(
            "asset_id", flat=True
        )
    )
    revoked_codes = {
        code.strip().upper()
        for code in QRLabel.objects.filter(revoked_at__isnull=False).values_list(
            "label_code", flat=True
        )
        if code
    }

    for asset in Asset.objects.filter(is_archived=False).iterator():
        if asset.pk in checked_out_ids:
            new_status = "checked_out"
        elif (asset.condition or "").strip().lower() in _UNUSABLE_CONDITIONS:
            new_status = "unusable"
        else:
            candidate = (asset.unit_number or "").strip().upper()
            has_qr = asset.pk in active_qr_asset_ids or (
                bool(_OFFICIAL_QR_CODE_RE.fullmatch(candidate))
                and candidate not in revoked_codes
            )
            new_status = "available" if has_qr else "stored"

        if asset.status != new_status:
            asset.status = new_status
            asset.save(update_fields=["status"])


class Migration(migrations.Migration):
    dependencies = [
        ("operations", "0001_initial"),
        ("assets", "0004_asset_unique_unit_number"),
        ("custody", "0003_holder_photo"),
    ]

    operations = [
        migrations.RunPython(sync_asset_statuses, migrations.RunPython.noop),
    ]
