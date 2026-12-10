from django.db import migrations

# Run `makemigrations integrity` first so 0001_initial exists, then add this file.

FORWARD = [
    """
    CREATE FUNCTION activity_logs_block_change() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'activity_logs is append-only (% blocked)', TG_OP;
    END;
    $$ LANGUAGE plpgsql;
    """,
    """
    CREATE TRIGGER activity_logs_no_change
    BEFORE UPDATE OR DELETE ON activity_logs
    FOR EACH ROW EXECUTE FUNCTION activity_logs_block_change();
    """,
    """
    CREATE TRIGGER activity_logs_no_truncate
    BEFORE TRUNCATE ON activity_logs
    FOR EACH STATEMENT EXECUTE FUNCTION activity_logs_block_change();
    """,
]

REVERSE = [
    "DROP TRIGGER IF EXISTS activity_logs_no_truncate ON activity_logs;",
    "DROP TRIGGER IF EXISTS activity_logs_no_change ON activity_logs;",
    "DROP FUNCTION IF EXISTS activity_logs_block_change();",
]


class Migration(migrations.Migration):

    dependencies = [
        ('integrity', '0001_initial'),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE),
    ]
