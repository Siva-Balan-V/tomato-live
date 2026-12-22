# tomato-live

Food delivery backend foundation (modular monolith) for orders, payments, riders, dispatch, tracking, and support.

## Current status

- **M1 (complete):** FastAPI scaffold, PostgreSQL/Redis config, Alembic bootstrap, `/health` and `/ready`, Docker Compose, baseline tests.
- **M2 (complete):** User model + Alembic migration, customer registration/login, JWT auth, `/api/auth/me`, role-based authorization dependencies, unit + real PostgreSQL integration tests.

## Architecture

- `app/core` – settings, security utilities, auth dependencies, exceptions, readiness checks, shared dependencies
- `app/database` – SQLAlchemy engine/session/base and Alembic migrations
- `app/modules` – feature modules (`auth`, `users`, orders, payments, riders, dispatch, tracking, support)
- `app/workers` – Celery app and background tasks
- `app/common` – shared schemas and constants
- `tests` – unit/integration/concurrency/evaluation test suites
- `scripts` – local simulation helpers

## Tech stack

- Python 3.12+ (Docker image uses Python 3.12; local `.venv` may be newer)
- FastAPI + Uvicorn
- PostgreSQL 16 + SQLAlchemy 2.x + psycopg v3
- Alembic
- Redis 7
- Celery
- Pydantic Settings
- JWT (`python-jose`) + Passlib/bcrypt
- Pytest

## Prerequisites

- Python 3.12+
- Docker Engine + Docker Compose plugin
- PostgreSQL/Redis via Docker Compose (recommended for local dev)

## Environment configuration

1. Create local env file:
   ```bash
   cp .env.example .env
   ```
2. Set a secure `SECRET_KEY` in `.env` (do not commit `.env`).
3. Canonical variables (see `.env.example`):
   - `APP_NAME`
   - `DEBUG`
   - `DATABASE_URL` (must use `postgresql+psycopg://...`)
   - `REDIS_URL`
   - `SECRET_KEY`
   - `ACCESS_TOKEN_EXPIRE_MINUTES`

Notes:
- Local app (running on host) should use `localhost` for Postgres/Redis.
- Docker Compose `api`/`worker` services override hostnames to `postgres`/`redis` for in-network connectivity.

## Local development (host Python)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
docker compose up -d postgres redis
alembic upgrade head
uvicorn app.main:app --reload
```

Run the Celery worker (separate shell):

```bash
source .venv/bin/activate
celery -A app.workers.celery_app.celery_app worker --loglevel=info
```

## Docker Compose

Start infrastructure only:

```bash
docker compose up -d postgres redis
```

Start full stack (API + worker + infra):

```bash
docker compose up -d --build
```

Check status:

```bash
docker compose ps
```

## Database migrations (Alembic)

```bash
alembic current
alembic upgrade head
```

Create a migration after models are added:

```bash
alembic revision --autogenerate -m "describe change"
```

## Authentication (M2)

### Roles

- `customer` (public self-registration)
- `restaurant`
- `rider`
- `admin`

Public registration always creates a `customer` account. Privileged roles are not assignable via public registration.

### Endpoints

#### `POST /api/auth/register` (public)

Request:

```json
{
  "full_name": "Test Customer",
  "email": "customer@example.com",
  "password": "SecurePassword123"
}
```

Response (`201`):

```json
{
  "user": {
    "id": "uuid",
    "full_name": "Test Customer",
    "email": "customer@example.com",
    "role": "customer",
    "is_active": true,
    "created_at": "...",
    "updated_at": "..."
  }
}
```

Notes: email is normalized (trimmed/lowercased), password is hashed, duplicate emails return `409`.

#### `POST /api/auth/login` (public)

Request:

```json
{
  "email": "customer@example.com",
  "password": "SecurePassword123"
}
```

Response (`200`):

```json
{
  "access_token": "<jwt>",
  "token_type": "bearer"
}
```

Notes: invalid credentials return `401` with a generic message; inactive accounts are rejected.

#### `GET /api/auth/me` (Bearer JWT required)

Header:

```http
Authorization: Bearer <access_token>
```

Response (`200`):

```json
{
  "user": {
    "id": "uuid",
    "full_name": "Test Customer",
    "email": "customer@example.com",
    "role": "customer",
    "is_active": true,
    "created_at": "...",
    "updated_at": "..."
  }
}
```

### Using JWT in Swagger

1. Open `http://localhost:8000/docs`.
2. Call `POST /api/auth/register` (or login if already registered).
3. Call `POST /api/auth/login` and copy `access_token`.
4. Click **Authorize** and enter the JWT token (Bearer scheme).
5. Call `GET /api/auth/me`.

## Health and readiness

- `GET /health` – liveness (app process is up). Returns `200` with `{"status":"ok"}`.
- `GET /ready` – readiness (checks PostgreSQL and Redis). Returns `200` when healthy, `503` when a dependency is unavailable, with per-service status.

## Testing

```bash
pytest -q
```

Integration auth tests use a real PostgreSQL test database (`tomato_live_test`) created from the configured local DB connection and migrated with Alembic. Unit tests do not require PostgreSQL/Redis services.

## Useful endpoints

- API docs: `http://localhost:8000/docs`
- OpenAPI: `http://localhost:8000/openapi.json`
- Health: `http://localhost:8000/health`
- Readiness: `http://localhost:8000/ready`
