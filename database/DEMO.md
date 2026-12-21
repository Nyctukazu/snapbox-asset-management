# PostgreSQL role demo (one member per role)

Setup: PostgreSQL 15 or newer, `migrate` done, then `database/roles.sql` run once.
Each member logs in as their own role (default password `change_me`, change it first):

```
psql -h localhost -U <role> -d snapbox_db
```

In pgAdmin 4: register a new server connection with that username, then open the Query Tool.
Show what the role CAN do first, then the action that FAILS, so the limit is visible.

---

## 1. System Administration — `demo_system_admin` (SUPERUSER)
Full access: view all databases, roles, and tables.

```sql
SELECT datname FROM pg_database WHERE NOT datistemplate;   -- all databases
SELECT rolname, rolsuper, rolcreaterole, rolcreatedb FROM pg_roles;  -- all roles
SELECT * FROM users;                                        -- any table
```

## 2. Security Admin — `demo_security_admin` (CREATEROLE)
Create a new login, grant and revoke a permission.

```sql
CREATE ROLE temp_login LOGIN PASSWORD 'temp123';
GRANT demo_reader TO temp_login;       -- temp_login can now SELECT assets
-- (log in as temp_login in another window: SELECT * FROM assets;  works)
REVOKE demo_reader FROM temp_login;    -- (same query now fails)
DROP ROLE temp_login;
```
Fails (not its job):
```sql
CREATE DATABASE nope;                  -- permission denied to create database
ALTER ROLE postgres PASSWORD 'x';      -- only superusers may alter superusers
```

## 3. Server Admin — `demo_server_admin`
Change a server setting (`work_mem`) but fail at a superuser-only action.

```sql
SHOW work_mem;
ALTER SYSTEM SET work_mem = '64MB';
SELECT pg_reload_conf();
SHOW work_mem;                         -- now 64MB
```
Fails:
```sql
ALTER SYSTEM SET max_connections = 300;   -- permission denied to set parameter
CREATE ROLE x;                            -- permission denied to create role
```
Clean up afterwards (the change is persistent!):
```sql
ALTER SYSTEM RESET work_mem;
SELECT pg_reload_conf();
```

## 4. Bulk Admin — `demo_bulk_admin`
COPY a CSV into a table.

`categories.csv`:
```
name,description
Projector,AV equipment
Speaker,Sound system
```
```sql
COPY categories(name, description)
FROM 'C:/Users/Public/data/categories.csv' WITH (FORMAT csv, HEADER);   -- COPY 2
SELECT name FROM categories;
```
Fails:
```sql
COPY categories TO 'C:/Users/Public/out.csv';   -- needs pg_write_server_files
DELETE FROM categories;                         -- no DELETE privilege
COPY categories FROM PROGRAM 'dir';             -- needs pg_execute_server_program
```
Notes:
- `FROM '<path>'` reads the file on the **server**, so the PostgreSQL service account must be
  able to read it. On Windows, `C:/Users/Public/` works; use forward slashes.
- Clean up: `DELETE FROM categories WHERE name IN ('Projector','Speaker');` (as a superuser).

## 5. DB Creator — `demo_db_creator` (CREATEDB)
CREATE DATABASE, then DROP DATABASE.

```sql
CREATE DATABASE demo_tmp;
DROP DATABASE demo_tmp;
```
Fails:
```sql
DROP DATABASE snapbox_db;      -- must be owner of database
SELECT * FROM users;           -- permission denied (no access to app data)
```
