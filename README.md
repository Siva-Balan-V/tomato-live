# tomato-live

Food delivery backend foundation (modular monolith) for orders, payments, riders, dispatch, tracking, and support.

## Current status (M1 foundation)

- FastAPI application scaffold with module routers registered (no business endpoints yet)
- PostgreSQL + Redis connectivity configuration
- Alembic migration scaffold (no domain models/migrations yet)
- Liveness and readiness endpoints
- Baseline pytest checks

## Architecture

- `app/core` – settings, security utilities, exceptions, readiness checks, shared dependencies
- `app/database` – SQLAlchemy engine/session/base and Alembic migrations
- `app/modules` – feature modules (auth, users, orders, payments, riders, dispatch, tracking, support)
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

Create a migration after models are added (future milestones):

```bash
alembic revision --autogenerate -m "describe change"
```

## Health and readiness

- `GET /health` – liveness (app process is up). Returns `200` with `{"status":"ok"}`.
- `GET /ready` – readiness (checks PostgreSQL and Redis). Returns `200` when healthy, `503` when a dependency is unavailable, with per-service status.

## Testing

```bash
pytest -q
```

## Useful endpoints

- API root docs: `http://localhost:8000/docs`
- OpenAPI: `http://localhost:8000/openapi.json`
- Health: `http://localhost:8000/health`
- Readiness: `http://localhost:8000/ready`
