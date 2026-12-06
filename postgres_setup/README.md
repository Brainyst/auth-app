# PostgreSQL Setup Utility (`postgres_setup`)

A cross-platform Python CLI utility that prepares and verifies the PostgreSQL database and schema required by the `auth-app` Node.js backend.

## Prerequisites

- **Python 3.11+** (verified in this workspace with Python 3.12.6).
- **PostgreSQL** already installed and running (local or remote).
- A PostgreSQL login role with credentials supplied at runtime via environment variables (`DB_USER` and `DB_PASSWORD`).

> **Important:** The `session` table is created and managed automatically at runtime by `connect-pg-simple` in the Node.js backend (`src/server.js`), so this utility intentionally manages only the `users` table and migration tracking table.

## Installing Python Dependencies

From the repository root (`auth-app/`):

### Windows (PowerShell)

```powershell
# Create virtual environment if it does not already exist
python -m venv postgres_setup\.venv

# Activate it
.\postgres_setup\.venv\Scripts\Activate.ps1

# Install dependencies
python -m pip install -r postgres_setup\requirements.txt
```

### Linux / macOS (bash/zsh)

```bash
# Create virtual environment if it does not already exist
python3 -m venv postgres_setup/.venv

# Activate it
source postgres_setup/.venv/bin/activate

# Install dependencies
python -m pip install -r postgres_setup/requirements.txt
```

## Configuration

1. Copy the example YAML file (do **not** put usernames or passwords in YAML):

   **Windows (PowerShell):**
   ```powershell
   Copy-Item postgres_setup\config.example.yaml postgres_setup\config.yaml
   ```

   **Linux / macOS:**
   ```bash
   cp postgres_setup/config.example.yaml postgres_setup/config.yaml
   ```

2. Edit `postgres_setup/config.yaml` as needed:
   - `database.host`: PostgreSQL server hostname (e.g. `localhost`).
   - `database.port`: PostgreSQL TCP port (`1`–`65535`, e.g. `5432`).
   - `database.name`: Target application database name (e.g. `auth_app`). Must be different from `database.maintenance_database`.
   - `database.maintenance_database`: Existing database used initially when checking or creating `database.name` (commonly `postgres`).
   - `database.sslmode`: Libpq SSL mode (`disable`, `allow`, `prefer`, `require`, `verify-ca`, `verify-full`). Use `require` or `verify-full` for remote servers.
   - `database.connect_timeout`: Connection timeout in seconds (`1`–`300`).
   - `schema.target_schema`: Target PostgreSQL schema (default: `public`).
   - `schema.create_users_table`: Whether to apply `001_initial_schema.sql` (`true` or `false`).
     - When `false`, the utility **skips creating the `users` table** (and does not record `001` as applied if not already present), **but still requires an existing, schema-compatible `users` table** during verification. If `users` is missing or incompatible, setup fails with exit code `1`.
   - `schema.migrations_table`: Table name used to track applied SQL files (default: `schema_migrations`).

## Credentials, Security, & Required Privileges

### Supplying Credentials via Environment Variables

This utility never defaults to `postgres` and refuses to read usernames or passwords from YAML. Set `DB_USER` and `DB_PASSWORD` in your shell before running:

**Windows (PowerShell):**
```powershell
$env:DB_USER = "your_pg_role"
$env:DB_PASSWORD = "your_pg_password"
```

**Windows (Command Prompt / cmd.exe):**
```cmd
set DB_USER=your_pg_role
set DB_PASSWORD=your_pg_password
```

**Linux / macOS (bash/zsh):**
```bash
export DB_USER="your_pg_role"
export DB_PASSWORD="your_pg_password"
```

### Secret Handling & Redaction Limitations

- **Primary security control:** Passwords are read only from `DB_PASSWORD`, passed directly via `psycopg.connect(...)` keyword arguments, and never placed in YAML files, CLI flags, connection URI strings, or intentional log messages.
- **Defense in depth:** Logging uses both a record filter and a formatting filter that mask exact occurrences of `DB_PASSWORD` (including in `--verbose` exception tracebacks). This is strictly defense in depth—it cannot redact transformed/encoded forms of a secret or output produced outside Python logging.

### Required PostgreSQL Permissions

Different operations require different PostgreSQL privileges:

1. **Database creation** (only needed if `database.name` does not exist yet and `--skip-db-create` / `--verify-only` are not set):
   - `CONNECT` privilege on `database.maintenance_database`
   - `CREATEDB` role attribute (or superuser)
2. **Schema creation** (only needed if `schema.target_schema` does not exist yet, e.g., a custom non-`public` schema):
   - `CREATE` privilege on the target database (`database.name`)
3. **Table & migration tracking creation** (creating `schema_migrations`, applying pending `.sql` migrations, and creating `users` when `create_users_table: true`):
   - `CONNECT` on `database.name`
   - `USAGE` and `CREATE` privileges on `schema.target_schema`
4. **Schema verification** (always runs at the end of setup, and standalone under `--verify-only`):
   - `CONNECT` on `database.name`
   - `USAGE` on `schema.target_schema`
   - Standard PostgreSQL catalog visibility (`information_schema` and `pg_catalog`) for `users` and (when applying migrations) `schema_migrations`

> **Tip:** If a DBA has already created an empty `auth_app` database and your role lacks `CREATEDB` or access to `maintenance_database`, pass `--skip-db-create`.

## Running the Utility

With the virtual environment activated and `DB_USER` / `DB_PASSWORD` set:

**Windows (PowerShell) or Linux / macOS:**
```bash
# Default (reads postgres_setup/config.yaml)
python postgres_setup/setup.py

# Explicit config path
python postgres_setup/setup.py --config postgres_setup/config.yaml

# Skip maintenance DB connection / database creation
python postgres_setup/setup.py --config postgres_setup/config.yaml --skip-db-create

# Read-only compatibility check (no database creation, no migrations)
python postgres_setup/setup.py --config postgres_setup/config.yaml --verify-only

# Enable verbose debug logging
python postgres_setup/setup.py --config postgres_setup/config.yaml --verbose
```

## Migration Format & Existing Database Behavior

- **Versioned SQL filenames:** Migration files in `postgres_setup/sql/` must use zero-padded numeric versions of 3 or more digits, such as `001_initial_schema.sql`, `002_add_index.sql`, `003_...sql`. Unpadded names (`1_...sql`), version `000`, and duplicate version numbers are rejected.
- **Pending migrations can modify an existing database:** Unless you pass `--verify-only`, running `setup.py` executes any unapplied numbered `.sql` files in `postgres_setup/sql/` inside a database transaction against `database.name`.
- **Tracking table validation:** Before reading or writing `schema.migrations_table` (`schema_migrations`), the utility checks that any existing tracking table has the expected columns (`version`, `filename`, `checksum`, `applied_at`) and a `PRIMARY KEY` on `(version)`. If it is incompatible, setup fails with an actionable error and **never** drops or alters the existing table.
- **Checksum protection:** Each applied migration records a normalized SHA-256 checksum. Never edit an already-applied `.sql` file; add a new numbered migration instead.
- **Reruns & pre-existing `users` table:** Existing databases and already-applied migrations are skipped without deleting data. `001_initial_schema.sql` uses `CREATE TABLE IF NOT EXISTS`, and the verifier inspects PostgreSQL catalogs to ensure `users` matches:
  - `id`: `integer`, `NOT NULL`, `GENERATED ALWAYS AS IDENTITY`, `PRIMARY KEY`
  - `name`: `character varying` (`varchar`), `NOT NULL`
  - `email`: `character varying` (`varchar`), `NOT NULL`, non-partial / non-expression `UNIQUE` constraint or unique index
  - `password_hash`: `text`, `NOT NULL`
  - `created_at`: `timestamp with time zone`, `NOT NULL`, current-timestamp default (`CURRENT_TIMESTAMP`, `now()`, etc.)

## Expected Behavior

- **Success (exit code `0`):** Configuration and credentials are valid, the target database exists or was created, pending migrations succeeded (or were safely skipped), and `users` passes schema verification.
- **Failure (exit code `1`):** Missing credentials, invalid YAML (including matching `name` and `maintenance_database`), missing privileges, SQL execution errors (rolled back), checksum mismatches, incompatible `schema_migrations`, or missing/incompatible `users` schema.

## Testing: Mocked Unit Tests vs. Live PostgreSQL

- **Automated unit tests (no PostgreSQL required):** The tests in `postgres_setup/tests/` use Python's `unittest` and `unittest.mock` to test configuration validation, credential checks, database creation SQL/error branches, migration discovery/checksum/rollback logic, secret redaction, and schema verification rules **against mocked connections and cursors**. Passing unit tests confirm Python logic, not live server connectivity.
- **Live PostgreSQL integration testing:** To verify end-to-end execution against a real PostgreSQL instance, run `setup.py --verify-only` (read-only) or run `setup.py` against a dedicated test PostgreSQL database.

Run the automated unit tests with:

**Windows (PowerShell):**
```powershell
.\postgres_setup\.venv\Scripts\python.exe -m unittest discover -s postgres_setup\tests -v
```

**Linux / macOS:**
```bash
./postgres_setup/.venv/bin/python -m unittest discover -s postgres_setup/tests -v
```
