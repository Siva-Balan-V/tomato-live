# tomato-live

Food delivery backend: orders, payments, dispatch, tracking and support.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
docker compose up -d postgres redis
uvicorn app.main:app --reload
```

Run the Celery worker:

```bash
celery -A app.workers.celery_app.celery_app worker --loglevel=info
```

## Tests

```bash
pytest tests
```

## Layout

- `app/core` – configuration, security, shared dependencies and exceptions
- `app/database` – engine/session setup and migrations
- `app/modules` – feature modules (auth, users, orders, payments, riders, dispatch, tracking, support)
- `app/workers` – Celery app and background tasks
- `app/common` – shared schemas and constants
- `scripts` – load/simulation helpers
