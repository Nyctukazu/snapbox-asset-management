-- Hardened PostgreSQL least-privilege roles for SnapBox.
-- Requires PostgreSQL 15+. Run AFTER `python manage.py migrate` as a cluster superuser:
--   psql -U postgres -d snapbox_db -f database/roles.sql
--
-- Security notes:
--   1. NEVER grant superuser privileges, server-file read roles, or embed hardcoded
--      placeholder passwords on any reachable or production database.
--   2. Set a strong runtime password for `app_user` out-of-band before deploying:
--        ALTER ROLE app_user WITH LOGIN PASSWORD '<generated-strong-secret>';
--   3. Keep `snapbox_owner` as the schema/table owner (used only during migrations) so
--      the runtime `app_user` role cannot alter tables or drop the append-only trigger
--      protecting `activity_logs`.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'snapbox_owner') THEN
        CREATE ROLE snapbox_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
        CREATE ROLE app_user NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
    ELSE
        ALTER ROLE app_user NOSUPERUSER NOCREATEROLE;
    END IF;
END $$;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO app_user;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_user;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_user;

-- The audit log is strictly append-only (enforced by privileges and DB trigger).
REVOKE UPDATE, DELETE, TRUNCATE ON activity_logs FROM app_user;
GRANT SELECT, INSERT ON activity_logs TO app_user;
