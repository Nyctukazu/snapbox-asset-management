-- PostgreSQL server-level roles for the database demo + Django runtime role
-- Requires PostgreSQL 15+ (GRANT ... ON PARAMETER). Run AFTER `python manage.py migrate`,
-- as a superuser:
--   psql -U postgres -d snapbox_db -f database/roles.sql
-- Safe to re-run. NEVER commit real passwords; set them separately:
--   ALTER ROLE demo_bulk_admin PASSWORD '...';

-- ============ 1-5. Create the demo logins (skips existing) ============
DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY[
        'demo_system_admin', 'demo_security_admin', 'demo_server_admin',
        'demo_bulk_admin', 'demo_db_creator'
    ] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('CREATE ROLE %I LOGIN PASSWORD %L', r, 'change_me');
        END IF;
    END LOOP;
END $$;

-- ============ 1. System Administration (SUPERUSER) ============
-- Full access: view all databases, roles, and tables
ALTER ROLE demo_system_admin SUPERUSER;

-- ============ 2. Security Admin (CREATEROLE) ============
-- Create a new login, grant and revoke a permission.
-- In PostgreSQL 16+, CREATEROLE can only manage roles it created or has ADMIN OPTION on,
-- so we give it a reader role it may hand out and take back.
ALTER ROLE demo_security_admin CREATEROLE;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'demo_reader') THEN
        CREATE ROLE demo_reader NOLOGIN;
    END IF;
END $$;
GRANT SELECT ON categories, assets TO demo_reader;
GRANT demo_reader TO demo_security_admin WITH ADMIN OPTION;

-- ============ 3. Server Admin ============
-- Change a server setting (work_mem) but fail at superuser-only actions.
ALTER ROLE demo_server_admin NOSUPERUSER NOCREATEROLE NOCREATEDB;
GRANT pg_read_all_settings TO demo_server_admin;
GRANT SET ON PARAMETER work_mem TO demo_server_admin;
GRANT ALTER SYSTEM ON PARAMETER work_mem TO demo_server_admin;
GRANT EXECUTE ON FUNCTION pg_reload_conf() TO demo_server_admin;

-- ============ 4. Bulk Admin ============
-- COPY a CSV into a table. pg_read_server_files lets COPY read a file on the server;
-- INSERT lets it write rows. It cannot COPY out (needs pg_write_server_files).
GRANT pg_read_server_files TO demo_bulk_admin;
GRANT SELECT, INSERT ON categories TO demo_bulk_admin;

-- ============ 5. DB Creator (CREATEDB) ============
-- CREATE DATABASE, then DROP DATABASE (only databases it owns)
ALTER ROLE demo_db_creator CREATEDB;

-- ============ Django runtime role (app_user) ============
GRANT ALL ON ALL TABLES IN SCHEMA public TO app_user;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO app_user;
-- The audit log is append-only (a trigger also enforces this)
REVOKE UPDATE, DELETE, TRUNCATE ON activity_logs FROM app_user;
