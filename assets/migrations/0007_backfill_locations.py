from django.db import migrations


def backfill_locations(apps, schema_editor):
    Asset = apps.get_model("assets", "Asset")
    Location = apps.get_model("assets", "Location")

    seen = {
        name.strip().casefold()
        for name in Location.objects.values_list("location_name", flat=True)
        if name
    }
    raw_locations = (
        Asset.objects.exclude(location__isnull=True)
        .exclude(location="")
        .values_list("location", flat=True)
        .distinct()
    )
    to_create = []
    for raw in raw_locations:
        cleaned = (raw or "").strip()
        if not cleaned or len(cleaned) > 100:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        to_create.append(Location(location_name=cleaned, description=""))

    if to_create:
        Location.objects.bulk_create(to_create)


class Migration(migrations.Migration):
    dependencies = [
        ("assets", "0006_location"),
    ]

    operations = [
        migrations.RunPython(backfill_locations, migrations.RunPython.noop),
    ]
