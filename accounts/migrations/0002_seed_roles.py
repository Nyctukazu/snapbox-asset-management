from django.db import migrations

# (name, is_admin, description). Viewer is implicit, so it is not stored.
ROLES = [
    ("Super Admin", True, "Full access to every module and to Admin Mode."),
    ("User Admin", True, "Creates, edits and deactivates user accounts."),
    ("Role Admin", True, "Manages roles and assigns them to users."),
    ("Inventory Manager", False, "Registers and edits assets, prints QR labels."),
    ("Assignment Officer", False, "Checks assets out and in, manages holders."),
]


def seed_roles(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    for name, is_admin, description in ROLES:
        # update_or_create also fixes the Super Admin row that createsuperuser made.
        Role.objects.update_or_create(
            name=name,
            defaults={"is_admin": is_admin, "description": description},
        )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0001_initial"),
    ]

    operations = [
        # Reverse is a no-op: deleting roles would orphan users who hold them.
        migrations.RunPython(seed_roles, migrations.RunPython.noop),
    ]
