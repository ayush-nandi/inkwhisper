# InkWhisper Database Setup

This document covers local PostgreSQL configuration, `pgvector` installation, Alembic migrations, and automated testing for Milestone 2.

## Prerequisites

- Python virtual environment in `backend/.venv` with dependencies from `backend/requirements.txt` installed (`SQLAlchemy 2.x`, `psycopg 3`, `alembic`, `pydantic-settings`).
- PostgreSQL server (this machine has **PostgreSQL 18.7** via PGDG on Ubuntu 24.04).
- `pgvector` extension (optional for running the initial migration, required later for book embeddings).

### Installing `pgvector`

No `vector` extension files were detected under `/usr/share/postgresql/*/extension/` in this environment, so `pgvector` must be installed manually before using vector columns.

- **Ubuntu / Debian (PostgreSQL 18 via PGDG):**
  ```bash
  sudo apt update
  sudo apt install postgresql-18-pgvector
  ```
- **macOS (Homebrew):**
  ```bash
  brew install pgvector
  ```
- **Docker:**
  Use the official `pgvector/pgvector:pg18` image instead of plain `postgres`.

## 1. Create the Local Database

Create a dedicated PostgreSQL role and database (replace placeholders with your local credentials):

```bash
sudo -u postgres psql
```

```sql
CREATE USER inkwhisper_user WITH PASSWORD 'replace_with_a_strong_password';
CREATE DATABASE inkwhisper OWNER inkwhisper_user;
\q
```

If `pgvector` is already installed, you can verify it is available with:

```sql
SELECT name, default_version, installed_version
FROM pg_available_extensions
WHERE name = 'vector';
```

## 2. Configure `backend/.env`

Copy the example file and fill in your local connection string:

```bash
cp backend/.env.example backend/.env
```

Update `DATABASE_URL` in `backend/.env` (the file is git-ignored):

```env
DATABASE_URL="postgresql+psycopg://USER:PASSWORD@localhost:5432/inkwhisper"
```

The backend resolves `backend/.env` automatically via `app.core.config.Settings` (regardless of the current working directory). Environment variables override values from `.env`.

## 3. Run Alembic Migrations

All commands below assume you are in the `backend/` directory:

```bash
cd backend
```

Preview the generated SQL without connecting to PostgreSQL (offline mode):

```bash
.venv/bin/alembic upgrade head --sql
```

Check the current revision and available heads:

```bash
.venv/bin/alembic heads
.venv/bin/alembic current
```

Apply migrations to the database:

```bash
.venv/bin/alembic upgrade head
```

### Initial Migration Behavior (`0001_enable_pgvector`)

- Checks `pg_available_extensions` for `vector`.
- If `pgvector` is installed, runs `CREATE EXTENSION IF NOT EXISTS vector;`.
- If `pgvector` is **not** installed, emits a PostgreSQL `NOTICE` and completes without failing or creating any application tables.
- After installing `pgvector` manually later, enable it with:
  ```sql
  CREATE EXTENSION IF NOT EXISTS vector;
  ```
- Its `downgrade()` is intentionally a no-op so shared extensions are not dropped automatically.

### Creating Future Migrations

Once SQLAlchemy models inheriting from `app.db.Base` are added and imported in `backend/alembic/env.py`:

```bash
.venv/bin/alembic revision --autogenerate -m "describe change"
.venv/bin/alembic upgrade head
```

To roll back one revision:

```bash
.venv/bin/alembic downgrade -1
```

## 4. Verify Database Connectivity

Start the FastAPI server from `backend/`:

```bash
.venv/bin/uvicorn app.main:app --reload
```

Check both health endpoints:

- Application health (does not touch the database):
  `GET http://127.0.0.1:8000/api/v1/health`
- Database health (executes `SELECT 1`):
  `GET http://127.0.0.1:8000/api/v1/health/db`

Expected response when PostgreSQL is reachable:

```json
{
  "status": "healthy",
  "service": "InkWhisper API",
  "database": "connected"
}
```

Returns HTTP `503 Service Unavailable` with `{"detail": "Database connection failed."}` if the query fails.

## 5. Run Automated Tests

Automated tests override the `get_db` dependency and mock session behavior, so **no running PostgreSQL server is required**:

```bash
cd backend
.venv/bin/pytest -v
```
