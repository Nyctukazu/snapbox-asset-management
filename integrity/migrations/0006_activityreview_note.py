from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("integrity", "0005_idempotencykey_request_hash"),
    ]

    operations = [
        migrations.AddField(
            model_name="activityreview",
            name="note",
            field=models.TextField(blank=True, default=""),
        ),
    ]
