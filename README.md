# Tomato Live

Tomato Live is a backend system for real-time food delivery dispatch, rider assignment, order tracking, and AI-powered customer support, developed for the India AI Open contest organized by AccioJob, under the Software Engineer (Backend) – Build track. It takes a customer order from checkout to delivery while handling payment retries, assigning riders without exceeding capacity, keeping customers informed in real time, and answering support questions from recorded order facts.

## Public evaluator

**HTTPS:** [Base URL](https://tomato-live.sbvdev.tech) · [Swagger UI](https://tomato-live.sbvdev.tech/docs) · [OpenAPI JSON](https://tomato-live.sbvdev.tech/openapi.json) · [Health](https://tomato-live.sbvdev.tech/health) · [Readiness](https://tomato-live.sbvdev.tech/ready)

**Deployed application:** [`278d00e8e10b6c968064dfacbb486807caad4994`](https://github.com/Siva-Balan-V/tomato-live/commit/278d00e8e10b6c968064dfacbb486807caad4994). This is a dedicated synthetic deployment. Actor provisioning is intentionally enabled for challenge judging and should be disabled after evaluation. Use synthetic data only. Keep bearer tokens and the challenge-issued webhook credential private.

Use [Swagger UI](https://tomato-live.sbvdev.tech/docs) as the browser-facing live link. The API origin has no landing page (`GET /` returns `404`).

## Evaluator quick-start

Use Swagger or an HTTP client. Except for the public probes, actor provisioning and signed webhook, send `Authorization: Bearer <role-token>` using the role in the table. Keep the returned IDs and tokens for the same checkout. Wrap UUID substitutions in JSON quotes; coordinates and quantities are JSON numbers.

| Step | Request and payload | Expected result |
| --- | --- | --- |
| 1. Check service | `GET /health`, `GET /ready` (public) | `200`; readiness reports PostgreSQL and Redis healthy. |
| 2. Provision actors | `POST /api/eval/actors` (public), `{"customers":1,"restaurants":1,"riders":1,"rider_capacity":1,"near":{"lat":11.0168,"lng":76.9558}}` | `200`; capture `customers[0]`, `restaurants[0]`, and `riders[0]`. Each has `id` and `token`; restaurant and rider IDs are profile IDs. |
| 3. Discover catalog | `GET /api/restaurants/{restaurant_id}`, then `GET /api/restaurants/{restaurant_id}/menu` (customer) | `200`; record the pickup coordinates and a menu `items[].id` that is available. |
| 4. Create checkout | `POST /api/orders` (customer) with a unique `Idempotency-Key` and `{"restaurant_id":"<restaurant_id>","items":[{"menu_item_id":"<menu_item_id>","quantity":1}],"delivery_address":"Synthetic delivery point","delivery_latitude":11.0178,"delivery_longitude":76.9558}` | `201`, `PLACED / PENDING`; save `id` and `total`. Reuse the same key and equivalent payload only to replay this order. |
| 5. Confirm payment | `POST /api/payments/webhook` with `X-Signature`, no bearer; use the signing instructions below and the authoritative `total` | `200`, `processed`; remains `PLACED` with payment `SUCCEEDED`. |
| 6. Accept and ready | `POST /api/orders/{order_id}/status` (restaurant owner), first `{"status":"ACCEPTED"}`, then `{"status":"READY"}` | `200` each. `READY` enqueues dispatch; it does not assign a rider inline. |
| 7. Send heartbeats | `POST /api/riders/{rider_id}/location` (rider), `{"lat":11.0168,"lng":76.9558}` using the actual pickup coordinates from step 3 | `200`, `status: updated`. Riders start available with no location. Refresh about every five seconds while waiting; location is stale after 60 seconds by default. |
| 8. Find offer | `GET /api/riders/{rider_id}/offers` (rider) | `200`; poll for an offer with this `order_id`. An empty list is valid while dispatch is pending. |
| 9. Accept offer | `POST /api/riders/{rider_id}/offers/{offer_id}/accept` (same rider, no body) before `expires_at` | `200`, `ACTIVE` assignment. Offers expire 30 seconds after issuance; use a new offer after expiry. |
| 10. Track | `GET /api/orders/{order_id}/track` (owning customer), with `Accept: text/event-stream` | `200`; keep the stream open with `curl -N`. It may also be opened before assignment to observe that transition. |
| 11. Fulfill | `POST /api/orders/{order_id}/status` (assigned rider) with `{"status":"PICKED_UP"}`, then `{"status":"DELIVERED"}`; ping toward delivery in between | `200` each. The terminal tracking snapshot reports `DELIVERED / COMPLETED`, no coordinates, ETA zero, then EOF. |
| 12. Ask support | `POST /api/support/ask` (owning customer), `{"order_id":"<order_id>","question":"What is the current status of my order?"}` | `200`; check `order_id`, `answer`, `source`, `tools_used` and `facts`. Live Gemini is enabled on the evaluator; a supported question can use provider quota, and fallback remains possible. |

**Challenge webhook signing.** Inject the challenge-issued value as `PAYMENT_WEBHOOK_SECRET` from a trusted private environment. Do not put it in a command argument, example payload, or repository file. Send `Content-Type: application/json` and `X-Signature: t=<unix_seconds>,v1=<hex_digest>`. The digest is HMAC-SHA256, keyed by `PAYMENT_WEBHOOK_SECRET`, over the timestamp text, a literal `.`, and the **exact raw JSON bytes** sent. The default timestamp tolerance is 300 seconds. The body is `{"id":"<unique_event_id>","type":"payment.succeeded","data":{"order_id":"<order_id>","amount":12.50}}`; replace the example amount with the checkout total in currency units, not integer cents. An equivalent signed replay of the same event ID returns `already_processed`. See the [webhook contract](docs/api-contracts.md#10-payment-webhook-m4).

With the signing credential already injected securely and the shell variables `ORDER_ID` and `ORDER_TOTAL` populated from checkout, the repository signer can make the callback:

```bash
python scripts/mock_payment_provider.py \
  --api-url https://tomato-live.sbvdev.tech \
  --order-id "$ORDER_ID" --amount "$ORDER_TOTAL"
```

For a full endpoint list, see [Endpoint reference](#endpoint-reference) and the [API contracts](docs/api-contracts.md). The [submission evidence](docs/submission.md) includes the exact external harness invocation. That harness asserts provider-disabled fallback, so use it for repeatable testing against an isolated fallback-configured evaluator, not as a live Gemini test.

## Test logins and synthetic actors

There are no published static evaluator logins. On the evaluation deployment, use [`POST /api/eval/actors`](docs/api-contracts.md#14-evaluation-actors-m9) without credentials. The [quick-start payload](#evaluator-quick-start) provisions a customer, restaurant and rider, and returns separate short-lived bearer tokens. Use the customer token for checkout, tracking and support, the restaurant token for accepting and readying its orders, and the rider token for location, offer acceptance, pickup and delivery. Use each returned token directly as `Authorization: Bearer <token>`; do not send it to the login endpoint. Use the restaurant and rider **profile IDs** for their resource paths. Provision a new synthetic set when tokens expire rather than reusing stale IDs or tokens.

For password-based **local** testing, register a customer via `POST /api/auth/register`, exchange the credentials at `POST /api/auth/login`, and verify the token with `GET /api/auth/me`. The actor hook does not mint admins; use [local admin bootstrap](#admin-bootstrap-and-restaurant-provisioning) for privileged tests, with a privately chosen password. The [loopback evaluator setup](#isolated-evaluation-m9) reproduces dynamic provisioning locally.

## Feature implementation status

- **M1 (complete):** FastAPI scaffold, PostgreSQL/Redis config, Alembic bootstrap, `/health` and `/ready`, Docker Compose, baseline tests.
- **M2 (complete):** User model + Alembic migration, customer registration/login, JWT auth, `/api/auth/me`, role-based authorization dependencies, unit + real PostgreSQL integration tests.
- **M3 (complete):** Restaurant/menu domain, controlled admin restaurant provisioning, order/order-item/history/idempotency models, idempotent `POST /api/orders`, authorized `GET /api/orders/{id}`, strict state-machine `POST /api/orders/{id}/status`, migrations, unit + real PostgreSQL integration/concurrency tests.
- **M4 (complete):** Payment and persistent webhook event models, signed `POST /api/payments/webhook`, raw-body HMAC verification, timestamp tolerance, Decimal amount verification, durable idempotency/concurrency control, cancellation reconciliation flag, Alembic migration, mock provider simulator, unit + real PostgreSQL integration tests.
- **M5.1 (complete):** Rider provisioning/profile/availability APIs, Redis GEO last-known location + freshness (server timestamp, atomic Lua update), internal nearby lookup, simulator, unit + real PostgreSQL/Redis integration tests.
- **M6 (complete):** Paid `READY` dispatch via PostgreSQL outbox, relay, and Celery; 30-second rider offers, atomic capacity-aware acceptance, and assigned-rider pickup/delivery. Full Docker image suite: 208 passed, no skips. See [development checkpoint](docs/development-checkpoint.md) for recovery evidence and limits.
- **M7 (complete):** Customer-only SSE order tracking, fresh assigned-rider location, and estimated delivery time. No new database migration. Full Docker image regression: 233 passed, no skips.
- **M8 (complete):** Owner-only order support, evidence-based delay classification, deterministic fallback, and optional Gemini/OpenAI tool calling. A separate public Gemini smoke passed.
- **M9 (complete):** Gated evaluator actors, black-box suite, local 200-order simulations and recovery drills, and hosted CI.
- **M10 (complete):** Containerized deployment behind Caddy, with Alembic migration gating and isolated public evaluator configuration. External functional acceptance passed; this was the repository harness, not the official evaluator.

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the system diagram, data model, transaction boundaries and trade-offs.

```mermaid
flowchart LR
    Client[Customer, restaurant, rider and evaluator] -->|HTTPS and SSE| Proxy[Caddy]
    Proxy --> API[FastAPI modular monolith]
    API -->|Orders, payments, assignments and outbox| PG[(PostgreSQL 16)]
    API -->|Rider heartbeats and tracking signals| Redis[(Redis 7)]
    PG -->|Due events and leased claims| Relay[Outbox relay and reconciler]
    Relay -->|Publish Celery tasks| Redis
    Redis -->|Deliver tasks| Worker[Celery dispatch worker]
    Worker -->|Eligibility, offers and retry state| PG
    Worker -->|Nearby riders and freshness| Redis
    API -->|Optional grounded support| Gemini[Gemini]
```

**Order lifecycle:** `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`. Payment has separate state: an authenticated, idempotent webhook confirms the exact stored total without advancing the order. Only the owner can accept and ready a paid order; only its assigned rider can pick up and deliver. Authorized cancellation is limited to earlier states.

**Dispatch and recovery:** The `READY` transaction commits status, history, a dispatch job, and an outbox event together. The relay publishes due tasks to Celery and retries failed publishes. Expired claims and reconciliation recover stalled work; delivery can be at least once, so workers recheck durable state and deadlines. Redis GEO supplies nearby candidates and heartbeat freshness. Matching favors untried or least recently offered eligible riders before distance and a stable tie-break, rather than always choosing the absolute nearest. Acceptance takes PostgreSQL row locks and rechecks eligibility and occupied capacity; pending offers consume no slot. An expired offer can be replaced, and delivery frees capacity.

**Tracking and support:** Owner-only SSE streams current state and fresh rider coordinates, with a distance-based estimate to pickup and delivery before pickup, and to delivery afterward. AI support uses read-only tools for order, payment, assignment, ETA, history and delays; answers are grounded in their results, with deterministic fallback when the provider cannot be used.

- `app/core` – settings, security utilities, auth dependencies, exceptions, readiness checks, shared dependencies
- `app/database` – SQLAlchemy engine/session/base and Alembic migrations
- `app/modules` – feature modules (`auth`, `users`, `restaurants`, `orders`, `payments`, `riders`, `dispatch`, `tracking`, `support`)
- `app/workers` – Celery app and background tasks
- `app/common` – shared schemas and constants
- `tests` – unit/integration/migration/query-budget test suites
- `scripts` – admin bootstrap CLI and local simulation helpers

## Tech stack

- Python 3.12+ (Docker image uses Python 3.12; local `.venv` may be newer)
- FastAPI + Uvicorn
- PostgreSQL 16 + SQLAlchemy 2.x + psycopg v3
- Alembic
- Redis 7 + Celery
- Docker Engine + Compose, Caddy, and Server-Sent Events
- Google Gemini tool calling with grounded fallback
- Pydantic Settings
- JWT (`PyJWT`, HS256) + Passlib/bcrypt
- Pytest + GitHub Actions

## Prerequisites

- Python 3.12+
- Docker Engine + Docker Compose plugin
- PostgreSQL/Redis via Docker Compose (recommended for local dev)

## Environment configuration

- [`.env.example`](.env.example) is the local development template. Replace the signing-key placeholder privately before startup; use disposable local database and mock webhook settings. AI is optional and disabled by default.
- [`deploy/production.env.example`](deploy/production.env.example) is the deployment template. Populate a private environment file outside the checkout; do not reuse local credentials. For the loopback actor stack, inject a separate `EVAL_JWT_SECRET` and local `PAYMENT_WEBHOOK_SECRET` as described in [isolated evaluation](#isolated-evaluation-m9).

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
   - `PAYMENT_WEBHOOK_SECRET` (no default; required to process webhooks)
   - `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` (default `300`)
   - `RIDER_LOCATION_TTL_SECONDS` (default `60`)
   - `RIDER_LOCATION_PING_INTERVAL_SECONDS` (default `5`)
   - `RIDER_REDIS_KEY_PREFIX` (default `tomato`)
   - `RIDER_SEARCH_DEFAULT_RADIUS_KM` / `RIDER_SEARCH_MAX_RADIUS_KM` / `RIDER_SEARCH_MAX_CANDIDATES`
   - `REDIS_SOCKET_TIMEOUT_SECONDS` (default `2`)
   - `DISPATCH_SEARCH_RADIUS_KM` (default `5`) / `DISPATCH_RETRY_DELAY_SECONDS` (default `2`)
   - `OUTBOX_POLL_INTERVAL_SECONDS` (default `1`) / `OUTBOX_BATCH_SIZE` (default `50`) / `OUTBOX_CLAIM_LEASE_SECONDS` (default `60`)

Notes:
- Local app (running on host) should use `localhost` for Postgres/Redis.
- Docker Compose `api`, `worker`, and `outbox-relay` use the `postgres`/`redis` service hostnames. The API takes `PAYMENT_WEBHOOK_SECRET` / `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` from the host environment (or `.env` interpolation).
- For the evaluation deployment, set `PAYMENT_WEBHOOK_SECRET` to the challenge-provided evaluation webhook secret via the deployment environment (e.g. `PAYMENT_WEBHOOK_SECRET=<evaluation-secret>`); never commit real secrets and never rely on an application default. If unset, webhook requests return `503` rather than bypassing verification.

## Local development (host Python)

Set up the local environment above before starting the app. If `.env` already exists, keep it rather than replacing it with the template.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
docker compose up -d postgres redis
alembic upgrade head
uvicorn app.main:app --reload
```

Run the Celery worker (separate shell):

```bash
source .venv/bin/activate
celery -A app.workers.celery_app.celery_app worker --loglevel=info
```

Run the outbox relay in another shell so committed dispatch events reach the worker:

```bash
source .venv/bin/activate
python -m app.workers.outbox_relay
```

## Docker Compose

Start infrastructure only:

```bash
docker compose up -d postgres redis
```

Build, migrate, and start the full development stack from a configured local `.env`:

```bash
docker compose up -d --wait postgres redis
docker compose build
docker compose run --rm --no-deps api alembic upgrade head
docker compose up -d --wait
```

Check status:

```bash
docker compose ps
```

## Database migrations (Alembic)

```bash
alembic current
alembic upgrade head
alembic current --check-heads
alembic check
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

## Restaurant and order architecture (M3)

### Entity relationships

One `users` row may own at most one restaurant (`restaurants.owner_id` is unique). A restaurant has many `menu_items`. A customer has many `orders`; each order belongs to exactly one restaurant, has many `order_items` (snapshots of name/price), many `order_status_history` rows, and at most one `order_idempotency_keys` record per `(customer_id, key, operation)`. Historical rows use `ON DELETE RESTRICT`; restaurants are never hard-deleted while referenced by orders.

```mermaid
erDiagram
    users ||--o| restaurants : owns
    restaurants ||--o{ menu_items : offers
    users ||--o{ orders : places
    restaurants ||--o{ orders : receives
    orders ||--|{ order_items : contains
    menu_items ||--o{ order_items : snapshots
    orders ||--|{ order_status_history : records
    users ||--o{ order_status_history : changes
    orders ||--o{ order_idempotency_keys : deduplicates
    users ||--o{ order_idempotency_keys : scopes
```

### User-role permissions

| Role | Permissions |
| --- | --- |
| `customer` | Discover active restaurants/menu, create orders, read own orders, cancel own `PLACED` orders |
| `restaurant` | Manage only own restaurant/menu, read own restaurant's orders, accept paid `PLACED` orders, mark `ACCEPTED` orders `READY`, cancel `PLACED`/`ACCEPTED` orders |
| `admin` | Bootstrap/provision restaurant accounts, view all restaurants/orders (including inactive), deactivate restaurants, cancel `PLACED`/`ACCEPTED` orders |
| `rider` | Can read orders tied to their own active, picked-up, or completed assignments; pickup/delivery require a current assignment |

Admins do **not** bypass payment confirmation or state-machine rules (cannot accept or mark ready).

### Admin bootstrap and restaurant provisioning

No admin is created on startup and no public admin registration exists. Bootstrap the initial admin explicitly with the CLI, supplying credentials via environment variables or secure interactive input:

```bash
ADMIN_EMAIL=admin@example.com \
ADMIN_FULL_NAME="Platform Admin" \
ADMIN_PASSWORD="UseAStrongPassword" \
.venv/bin/python scripts/bootstrap_admin.py
```

Then authenticate and provision a restaurant owner + profile transactionally:

```http
POST /api/admin/restaurants
Authorization: Bearer <admin_jwt>
```

```json
{
  "full_name": "Owner Name",
  "email": "owner@restaurant.com",
  "password": "SecurePassword123",
  "name": "Tasty Kitchen",
  "description": "Fresh food",
  "address": "12 Main Street",
  "latitude": 11.0168,
  "longitude": 76.9558
}
```

Returns `201` with public restaurant fields only (never `owner_id`, password, or password hash). Duplicate email or owner returns `409`. Public `POST /api/auth/register` remains customer-only.

### Restaurant and menu APIs

All require `Authorization: Bearer <jwt>`. Collection endpoints are bounded (`limit` max `100`; menu `limit` max `100`).

| Endpoint | Role | Notes |
| --- | --- | --- |
| `GET /api/restaurants` | Any active user | Active restaurants only; admin may set `include_inactive=true` |
| `GET /api/restaurants/{id}` | Any active user | Owner/admin may view inactive; others get `404` |
| `GET /api/restaurants/{id}/menu` | Any active user | Customers see active+available items; owner/admin also see unavailable items |
| `PATCH /api/restaurants/{id}` | Owner or admin | Owner may edit details/`is_open`; only admin may change `is_active` |
| `POST /api/restaurants/{id}/menu` | Owner or admin | Creates menu item (`price > 0`) |
| `PATCH /api/restaurants/{id}/menu/{item_id}` | Owner or admin | Supports soft deactivation (`is_active=false`) and availability toggles |

Coordinates: `latitude` in `[-90, 90]`, `longitude` in `[-180, 180]`, stored as `NUMERIC(9,6)`.

### Monetary representation and delivery-fee policy

- Currency: `USD` (`currency: "USD"` on orders).
- Storage: PostgreSQL `NUMERIC(12,2)` for order totals and `NUMERIC(10,2)` for item prices; Python `Decimal` for all arithmetic.
- API serialization: JSON numbers with two-decimal precision (e.g. `23.5` for `$23.50`). Clients should parse with decimal-aware tooling for exact accounting.
- M3 delivery fee: flat `$2.50` per order; no surge or dynamic pricing.
- `total = subtotal + delivery_fee` is enforced by a PostgreSQL check constraint.
- `order_items` store `item_name`, `unit_price`, and `line_total` snapshots; later menu price changes never alter historical orders.

### Order-creation API

```http
POST /api/orders
Authorization: Bearer <customer_jwt>
Idempotency-Key: checkout-9a8b7c6d
```

```json
{
  "restaurant_id": "restaurant-uuid",
  "items": [
    {"menu_item_id": "menu-item-uuid", "quantity": 2},
    {"menu_item_id": "other-menu-item-uuid", "quantity": 1}
  ],
  "delivery_address": "Example delivery address",
  "delivery_latitude": 11.0168,
  "delivery_longitude": 76.9558
}
```

Response (`201`) contains `id`, `status` (`PLACED`), `payment_status` (`PENDING`), `subtotal`, `delivery_fee`, `total`, `currency`, items with snapshots, and initial `status_history` (`previous_status: null`, `new_status: "PLACED"`). Extra client fields (`status`, `payment_status`, `customer_id`, `total`, `subtotal`) are rejected with `422`. Constraints: 1–50 item lines, quantity 1–20 per line; duplicate `menu_item_id` entries are normalized into one line with summed quantity (combined quantity > 20 is `422`).

Validation includes active/open restaurant, item existence, same-restaurant ownership, item availability, and coordinate ranges. Errors use `401` (unauthenticated), `403` (non-customer), `404` (restaurant/menu item missing), `409` (closed/inactive restaurant, unavailable/cross-restaurant item, idempotency conflict), and `422` (payload/header validation).

### Idempotency-Key behavior

- Required header for `POST /api/orders`: `Idempotency-Key`, 1–128 chars matching `^[A-Za-z0-9._:-]+$`.
- Scope: `(customer_id, key, operation="create_order")` backed by `order_idempotency_keys` with a unique constraint.
- Fingerprint: SHA-256 of canonical JSON containing version, operation, customer id, restaurant id, sorted normalized `(menu_item_id, quantity)` pairs, trimmed address, quantized coordinates, and currency. Object key order, item order, duplicate-item grouping, address whitespace, and coordinate formatting are normalized. No volatile timestamps are hashed.
- Replay: same customer + key + equivalent request returns the original `201` response snapshot (even if menu prices later change) without creating extra rows.
- Conflict: same customer + key + different fingerprint returns `409` without modifying the original order. Different customers may reuse the same key independently.
- Concurrency: two concurrent requests with the same key race on the unique constraint; one commits the order/items/history/idempotency row, the other either replays the committed snapshot (equivalent) or receives `409` (conflicting). A failed transaction rolls back all records, allowing a safe retry.

### Order retrieval API

```http
GET /api/orders/{order_id}
Authorization: Bearer <jwt>
```

Returns `id`, `status`, `total`, `payment_status`, monetary breakdown, delivery details, `items`, lifecycle timestamps, and `status_history`. Unauthorized access returns `404` (including attempts to read orders offered but not assigned to the rider).

### Order status API and state machine

```http
POST /api/orders/{order_id}/status
Authorization: Bearer <jwt>
```

```json
{"status": "ACCEPTED"}
```

For cancellations:

```json
{"status": "CANCELLED", "reason": "Customer requested cancellation"}
```

| Transition | Required actor | Conditions |
| --- | --- | --- |
| `PLACED → ACCEPTED` | Owning restaurant | `payment_status = SUCCEEDED`; sets `accepted_at` |
| `PLACED → CANCELLED` | Owning customer, owning restaurant, admin | Non-empty `reason`; sets `cancelled_at` |
| `ACCEPTED → READY` | Owning restaurant | `payment_status = SUCCEEDED`; sets `ready_at` and records dispatch work atomically |
| `ACCEPTED → CANCELLED` | Owning restaurant, admin | Non-empty `reason`; customer cannot cancel after acceptance |
| `READY → PICKED_UP` | Assigned rider only | Assignment changes from `ACTIVE` to `PICKED_UP` |
| `PICKED_UP → DELIVERED` | Assigned rider only | Assignment changes from `PICKED_UP` to `COMPLETED`, freeing capacity |

`DELIVERED` and `CANCELLED` are terminal. Cancellation is not allowed from `READY` onward. Repeated same-state requests return `409` with no duplicate history. Invalid or stale transitions return `409`; unauthorized actions return `403`. For missing orders, rider status requests return `403` and other callers receive `404`.

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED: owning restaurant, paid
    PLACED --> CANCELLED: customer / restaurant / admin, reason
    ACCEPTED --> READY: owning restaurant
    ACCEPTED --> CANCELLED: restaurant / admin, reason
    READY --> PICKED_UP: assigned rider only
    PICKED_UP --> DELIVERED: assigned rider only
    DELIVERED --> [*]
    CANCELLED --> [*]
```

### Payment-status separation and cancellation policy

`payment_status` (`PENDING`, `SUCCEEDED`, `FAILED`) is independent of `status`. Orders start with payment `PENDING`; only the verified webhook confirms payment. Cancellations of paid orders preserve `payment_status = SUCCEEDED` and the payment record and set `refund_required` without executing a refund.

### Transactions, concurrency, and future boundaries

- Order creation uses one PostgreSQL transaction: idempotency check, `SELECT ... FOR UPDATE` on the restaurant and requested menu items (sorted by id), server-side price calculation, inserts for order/items/initial history/idempotency record, commit.
- Status updates use `SELECT ... FOR UPDATE` on the order row, validate state inside the transaction, update status/timestamps, insert one history row, commit. No Python in-memory locks are used.
- PostgreSQL remains authoritative for order, payment, and dispatch state. Neither order creation nor payment confirmation starts dispatch. The paid `READY` transition writes the dispatch job and outbox event without publishing to the broker or searching inline.

## Payment webhooks (M4)

### Endpoint and signature

`POST /api/payments/webhook` is called by the mock payment provider and requires **no JWT**. Authentication uses:

```http
X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 signature>
```

The signature is `HMAC-SHA256(PAYMENT_WEBHOOK_SECRET, "<t>.<raw body bytes>")`, compared with `hmac.compare_digest`; timestamps outside `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` (default `300`) are rejected. The exact transmitted bytes must be signed. Body size is limited to `65536` bytes.

Example valid payload (replace `order-uuid` with a real order ID and sign exact bytes):

```json
{
  "id": "evt_payment_001",
  "type": "payment.succeeded",
  "data": {
    "order_id": "order-uuid",
    "amount": 25.50
  }
}
```

`amount` is in currency units (USD), parsed directly to `Decimal`, and must exactly match `orders.total` (`Numeric(12,2)`). Responses: `200` with `{"status": "processed"}`, `{"status": "already_processed"}` (same event ID replay), or `{"status": "duplicate_confirmation"}` (distinct event ID for already paid order). Errors: `401` invalid/expired signature, `404` unknown order, `409` amount mismatch or conflicting event ID reuse, `413` oversized body, `422` invalid payload/event type, `503` missing configuration or retryable failure.

### Payment architecture

- `payments`: one authoritative payment record per order (`uq_payments_order_id`), derived currency, `status` reusing the `payment_status` PostgreSQL enum, `provider_event_id`, `paid_at`, and `refund_required`.
- `payment_webhook_events`: durable deduplication on `(provider, provider_event_id)`, semantic SHA-256 `payload_fingerprint` over `(event_type, order_id, normalized amount)`, `processing_status`, linked `payment_id`, and safe `outcome_detail`.
- Lock order: `orders` row (`FOR UPDATE`) → `payments` row (`FOR UPDATE`) → webhook-event insert. All payment, order-payment-status, and event writes commit atomically.
- Confirming payment never changes `orders.status`; it only sets `payment_status=SUCCEEDED`, enabling the owning restaurant to accept the `PLACED` order.
- Cancellation races: cancelled order receiving payment records success with `refund_required=true`; cancelling a paid order sets `refund_required=true` on the existing payment. No actual refund is executed.

### Mock payment provider simulator

Load `PAYMENT_WEBHOOK_SECRET` in the environment and send a signed webhook:

```bash
export PAYMENT_WEBHOOK_SECRET=<your-webhook-secret>
.venv/bin/python scripts/mock_payment_provider.py \
  --order-id <order-uuid> --amount 25.50 --event-id evt_payment_001
```

Repeat the exact event to verify idempotency:

```bash
.venv/bin/python scripts/mock_payment_provider.py \
  --order-id <order-uuid> --amount 25.50 --event-id evt_payment_001 --repeat 3
```

Optional flags: `--api-url` (default `http://localhost:8000`), `--unique-event-ids`, `--repeat`. The script signs the exact bytes it transmits and prints only HTTP status and safe response body (never the secret or signature header).

### Migration instructions

```bash
alembic upgrade head
alembic current
alembic check
```

The M4 revision `5c52804fecc7` revises `1e79fbb95ac9` and creates `payments` and `payment_webhook_events` (reusing the existing `payment_status` enum) with all indexes, unique/check constraints, and foreign keys. The M3 revision `1e79fbb95ac9` revises `c1cac69edaa3`; it creates `order_status`/`payment_status` enums, `restaurants`, `menu_items`, `orders`, `order_items`, `order_status_history`, `order_idempotency_keys`, foreign keys, unique/check constraints, and indexes. Upgrade/downgrade/re-upgrade is tested in an isolated `tomato_live_test` database; never run destructive migration tests against development data.

### Testing instructions

```bash
pytest -q
pytest -q tests/unit
pytest -q tests/integration
```

Unit tests use SQLite/in-memory or pure functions and need no PostgreSQL/Redis. Integration tests use a real PostgreSQL `tomato_live_test` database created from configured credentials and migrated/downgraded with Alembic; they include concurrent idempotency, concurrent status-transition, migration, and bounded query-count checks.

### Docker verification

```bash
docker compose config --quiet
docker compose up -d --build api worker outbox-relay
docker compose exec -T api alembic current
curl http://localhost:8000/health
curl http://localhost:8000/ready
curl http://localhost:8000/docs
curl http://localhost:8000/openapi.json
```

### Known limitations and next integration points

- Mock provider only: no real payment gateway, fund transfers, or refund execution; `refund_required` is a durable reconciliation flag. Distinct event IDs for an already paid order are recorded as duplicate confirmations and do not prove a second external charge was prevented.
- No order-listing endpoints, cancellations after acceptance by customers, or administrative status overrides beyond the documented rules.
- No load/throughput claims; 50,000 orders/day readiness is addressed via indexing, bounded queries, short transactions, and database-level concurrency control, not a full load simulation.

## Rider location & availability (M5.1)

### Rider APIs
- `POST /api/admin/riders` (admin): provision rider user + rider profile (`max_capacity` 1..20).
- `GET /api/riders/me` (rider): own profile.
- `GET /api/riders/{rider_id}` (owner rider/admin): profile.
- `PATCH /api/riders/{rider_id}/availability` (owner rider): toggle eligibility for new work without releasing any assignment.
- `PATCH /api/admin/riders/{rider_id}` (admin): update `is_active`/`is_available`/`max_capacity`. Deactivation requires no `ACTIVE` or `PICKED_UP` assignments; capacity cannot be lowered below that assignment count (`409`).
- `POST /api/riders/{rider_id}/location` (owner rider): body `{"lat": <float>, "lng": <float>}`; returns `{"status":"updated","rider_id","last_seen_at"}`.

Location semantics: Redis is source of truth for latest-known location/freshness (no PostgreSQL write per ping). Keys: `tomato:riders:geo` (GEO), `tomato:riders:last_seen` (ZSET epoch ms), `tomato:rider:{id}:location` (HASH). Updates are atomic via Redis Lua; server timestamp is authoritative; older updates do not overwrite newer state. Rider is online/eligible only when `age < RIDER_LOCATION_TTL_SECONDS` (default 60s). Missing heartbeat, Redis unavailable, inactive/unavailable rider/user => not eligible (fail closed; location update returns `503` on Redis failure).

### Rider simulator
Script: `scripts/simulate_riders.py` (stdlib + `httpx`). Never logs credentials/tokens.

Provision and run (example, 20 riders):
```bash
.venv/bin/python scripts/simulate_riders.py \
  --api-url http://localhost:8000 \
  --admin-email <admin-email> --admin-password <admin-password> \
  --provision --rider-count 20 --duration-seconds 60 --interval-seconds 5 \
  --center-lat 11.0168 --center-lng 76.9558 --radius-km 2 \
  --seed 42 --max-concurrency 100 --request-timeout-seconds 10 \
  --output-json /tmp/rider-sim-20x60.json
```

100-rider challenge scenario (bounded concurrency recommended):
```bash
.venv/bin/python scripts/simulate_riders.py \
  --api-url http://localhost:8000 \
  --admin-email <admin-email> --admin-password <admin-password> \
  --provision --rider-count 100 --duration-seconds 60 --interval-seconds 5 \
  --seed 99 --max-concurrency 50 --request-timeout-seconds 20 \
  --output-json /tmp/rider-sim-100x60.json
```

Offline/recovery simulation (stop selected riders, then resume):
```bash
.venv/bin/python scripts/simulate_riders.py \
  --api-url http://localhost:8000 \
  --admin-email <admin-email> --admin-password <admin-password> \
  --provision --rider-count 5 --duration-seconds 130 --interval-seconds 5 \
  --stop-riders 2 --stop-after-seconds 10 --resume-after-seconds 80 \
  --output-json /tmp/rider-sim-recovery.json
```

Reuse provisioned riders (no secrets printed): add `--credentials-out /tmp/riders.json` on a provision run, then `--credentials-file /tmp/riders.json` (keep file secure; contains passwords).

Interpreting output: JSON summary includes configured/initialized riders, attempted/successful/failed first-attempt counts, first-attempt and eventual success rates, actual throughput, min/median/p95/p99/max latency (ms), status-code/error-category distributions, and stop/resume settings. Non-zero exit means first-attempt failures or initialization failures. Failure samples (no secrets) are printed to stderr for diagnosis.

Measured local Docker benchmarks (2026-12-23, Dockerized API/Postgres16/Redis7, local machine, no retries):
- 20 riders / 60s / 5s (`max-concurrency=100`): 240/240 first-attempt success (100%), 4.0 rps, median 15.97ms, p95 40.19ms, p99 72.33ms, max 101.83ms.
- 100 riders / 60s / 5s (`max-concurrency=50`, `request-timeout=20s`): 1200/1200 first-attempt success (100%), 20.0 rps, median 17.24ms, p95 390.72ms, p99 1211.93ms, max 2584.21ms. An earlier 100-rider attempt with `max-concurrency=100`/10s timeout saw 6 initialization ReadTimeouts during the provision/login burst (diagnostics reported, no location requests sent for those riders); bounded concurrency resolved it. These are local benchmark observations, not production-scale proof.

Offline recovery (actual): 5 riders pinged, 2 stopped while 3 continued every 20s; after 65s stopped riders were excluded and active riders remained eligible; after fresh pings stopped riders became eligible again.

### Failure behavior / limitations
- Redis unavailable: location update returns `503`; nearby search fails closed (no stale-eligible selection). Recovery: restore Redis; next fresh ping makes rider eligible.
- PostgreSQL unavailable: rider auth/profile/search fails (DB error/503 depending path); no Redis-only eligibility decision is made.
- Cleanup: stale entries removed by bounded batch (`cleanup_stale`, default/max-bounded) and lazy checks; cleanup does not remove fresher updates (timestamp-checked Lua). No background worker schedule is wired yet.

## Dispatch & assignment (M6)

- Migration `a7f3d91c0b42` adds `dispatch_jobs`, `rider_offers`, `order_assignments`, and `outbox_events`. A paid order entering `READY` records one job and its initial outbox event in the same transaction as the status change. The separate relay publishes due events to Celery and periodically reconciles overdue work; the API does not run rider search inline.
- The worker searches the complete Redis GEO radius around the restaurant (capped by `RIDER_SEARCH_MAX_RADIUS_KM`), then checks freshness, active/available status, and remaining capacity in candidate batches of at most `RIDER_SEARCH_MAX_CANDIDATES`. It tries unoffered riders first, then least recently offered, with distance and rider ID as tie-breakers. No eligible candidate or Redis location failure schedules a retry.
- `GET /api/riders/{rider_id}/offers` lists the owning rider's pending, unexpired offers. `POST /api/riders/{rider_id}/offers/{offer_id}/accept` atomically creates an assignment if the offer, order, and rider still qualify. An offer expires exactly 30 seconds after `offered_at`; at `expires_at` acceptance is already too late, even if the expiration task has not run. Pending offers do not consume capacity.
- `ACTIVE` and `PICKED_UP` assignments consume capacity. Unavailability does not release assigned work or prevent the assigned rider from completing it. The dispatch lock order is order → job → offer → assignment → rider → user, skipping levels a workflow does not need.
- No public decline endpoint, manual reassignment, route optimization, ETA, or live tracking in M6. See [API contracts](docs/api-contracts.md#11-dispatch-apis-m6) and [architecture](docs/architecture.md#82-dispatch-and-assignment-m6) for details.

## Live order tracking (M7)

Log in as the customer who placed the order and set `CUSTOMER_TOKEN` to the access token and `ORDER_ID` to the order UUID:

```bash
curl -N -H "Authorization: Bearer ${CUSTOMER_TOKEN}" \
  -H 'Accept: text/event-stream' \
  "http://localhost:8000/api/orders/${ORDER_ID}/track"
```

The stream sends an initial `tracking` snapshot, changed snapshots, and idle heartbeat comments. Reconnect with a valid bearer token to get the latest snapshot; there are no event IDs or replay. Rider coordinates are present only for a fresh ping from the current assigned rider. ETA is a straight-line distance estimate, not a route or a countdown. `DELIVERED` and `CANCELLED` send a final snapshot without coordinates and close the stream. See the [event JSON, nulls, and errors](docs/api-contracts.md#12-live-order-tracking-m7) and the [ETA algorithm and stream limits](docs/architecture.md#83-live-order-tracking-m7).

### Tracking demo

Run [`scripts/smoke_tracking.py`](scripts/smoke_tracking.py) only against a disposable Compose stack. Start PostgreSQL, Redis, the API, the outbox relay, and a real Celery worker; apply migrations and bootstrap an admin as above. Export `ADMIN_EMAIL`, `ADMIN_PASSWORD`, and the same `PAYMENT_WEBHOOK_SECRET` configured on the API. Keep credentials out of command arguments and logs.

```bash
.venv/bin/python scripts/smoke_tracking.py --api-url http://127.0.0.1:8000
```

The script creates fixtures, signs a mock payment, waits for a real dispatch offer, and accepts it. It opens the customer's stream and checks location and decreasing ETA across sample pings before and after pickup, then checks the delivery snapshot and server EOF. It reports event counts, timings, and ETA samples on success, or exits nonzero on failure. `--dispatch-timeout` defaults to 30 seconds and `--event-timeout` to 15 seconds per SSE milestone. It attempts to make the demo rider unavailable afterwards but leaves the fixtures and order history in place. See the [development checkpoint](docs/development-checkpoint.md) for the measured local run.

## AI order support (M8)

Use `POST /api/support/ask` with the owning customer's bearer token and a JSON body containing `order_id` and `question`. Ask about order status, pickup, rider assignment, payment, ETA, milestones, or delays. See the [support API contract](docs/api-contracts.md#13-order-support-m8) for request and response examples.

The endpoint works without an AI key. The shipped default is `SUPPORT_AI_ENABLED=false`; the public evaluator was separately configured for `gemini-3.1-flash-lite` with a Redis-shared limit of 12 provider requests/minute. Daily quota is not established. Gemini runs through its OpenAI-compatible API; the optional OpenAI adapter can also be configured. Without a usable provider, the response reports `source: fallback`. Further live or paid runs require explicit authorization.

Run the support evaluation against configured PostgreSQL and Redis:

```bash
.venv/bin/python -m pytest -q tests/unit/test_support_delay.py tests/unit/test_support_provider.py tests/integration/test_support_ask.py
```

`scripts/eval_live_ai.py` is bounded and synthetic: `--check-fixtures` calls no provider; `--smoke --acknowledge-live-calls` calls at most one case and three outbound provider requests; `--acknowledge-paid-calls` caps six cases at 18 outbound provider requests with pacing. Do not run live phases without explicit authorization.

These evaluations stub provider HTTP traffic and use real PostgreSQL and Redis for the support endpoint. See [delay rules and limits](docs/architecture.md#84-customer-support-m8).

## Isolated evaluation (M9)

Use `compose.eval.yml` with a dedicated project name. It enables `ENABLE_EVAL_ACTORS=true`, binds the API to loopback on port 18090, and leaves the provider off by default. For the harness, keep `EVAL_SUPPORT_AI_ENABLED=false`. Supply distinct disposable `EVAL_JWT_SECRET` and `PAYMENT_WEBHOOK_SECRET` values in the private local environment; use the same local payment value for Compose and the harness process. Ordinary production keeps `ENABLE_EVAL_ACTORS=false`. Never enable the route on a stack with production data.

```bash
docker compose -p tomato-m9 -f compose.eval.yml up -d --wait postgres redis
docker compose -p tomato-m9 -f compose.eval.yml build api
docker compose -p tomato-m9 -f compose.eval.yml run --rm --no-deps api alembic upgrade head
docker compose -p tomato-m9 -f compose.eval.yml up -d --wait
python scripts/eval_workflow.py --api-url http://127.0.0.1:18090
```

Example provisioning request: `POST /api/eval/actors` with `{"riders":10,"restaurants":2,"customers":5,"near":{"lat":11.0168,"lng":76.9558},"rider_capacity":2}`. Returned tokens can be used directly as bearer tokens; restaurants have discoverable menus. Riders are available but need fresh pings to join dispatch. See the [exact contract](docs/api-contracts.md#14-evaluation-actors-m9).

```bash
python scripts/simulate_challenge.py init --api-url http://127.0.0.1:18090 --actors-file /tmp/eval-actors.json
python scripts/simulate_challenge.py run --api-url http://127.0.0.1:18090 --actors-file /tmp/eval-actors.json \
  --output-json /tmp/eval-run.json --orders 200 --riders 100 --concurrency 32 --sse-streams 24 \
  --seed 42 --ignore-riders 5 --offline-riders 5 --support-fallback 10
docker compose -p tomato-m9 -f compose.eval.yml exec -T api python scripts/audit_evaluation.py /dev/stdin < /tmp/eval-run.json
```

Keep the `0600` actor manifest private and delete it after the run. The separate audit report has no tokens. Run the full regression with `docker compose -p tomato-m9 -f compose.eval.yml run --rm --no-deps api pytest -q -rs` on the disposable stack. Use `python -m scripts.eval_live_ai --help` for the six-case live acceptance harness; `--check-fixtures` makes no provider calls. The paid mode requires a separately authorized application credential and explicit acknowledgment.

See the [compliance matrix](docs/evaluation-compliance.md) and [checkpoint](docs/development-checkpoint.md) for measured results, fixes, and remaining acceptance gates.

## Health and readiness

- `GET /health` – liveness (app process is up). Returns `200` with `{"status":"ok"}`.
- `GET /ready` – readiness (checks PostgreSQL and Redis). Returns `200` when healthy, `503` when a dependency is unavailable, with per-service status.

## Testing

```bash
pytest -q
```

Run from a configured local virtual environment against dedicated PostgreSQL and Redis, never a public database. Integration setup creates and migrates `tomato_live_test`; dependency-dependent tests may skip if services are unavailable. CI requires zero skips. The [final local regression](docs/manual-acceptance-report.md#independent-and-historical-evidence) recorded **384 passed, 0 failed, 0 skipped**. [Hosted CI for the deployed SHA](https://github.com/Siva-Balan-V/tomato-live/actions/runs/51983680398) completed successfully.

**Bruno:** Open the native [`bruno/`](bruno/) collection in Bruno Desktop, choose **Local Evaluation**, and follow the [manual sequence](bruno/README.md#numbered-walkthrough) on the loopback evaluator. Do not use **Run All**; requests depend on captured variables or deliberately conflicting states. The collection has 101 requests covering all 27 OpenAPI operations; the [local acceptance report](docs/manual-acceptance-report.md) distinguishes manual confirmation from automated evidence.

## Acceptance results

- **R4.1 functional:** The external HTTPS harness logged both PASS markers for checkout, signed payment, natural offer expiry, duplicate acceptance, SSE, support fallback and concurrent cross-order capacity/release. The developer reported exit code `0` after correcting an initial payment `401` with the challenge-issued environment setting. No application change was needed.
- **R4.2 live Gemini:** The developer reported one public `gemini-3.1-flash-lite` smoke passed all six assertions with exit code `0`. The observed response was “Your order was placed and has not been accepted yet.” It returned `source: llm_tool_calling`, executed `get_order_status`, and grounded the answer in `PLACED`. This was not the full six-case suite or independent provider trace verification.
- See the [submission report](docs/submission.md#release-evidence) for provenance, infrastructure, and remaining gates. The [official brief](docs/challenge-specification.md), [traceability audit](docs/evaluation-compliance.md#official-requirement-traceability), and [technical walkthrough](docs/technical-walkthrough.md) are available. The official evaluator has not been verified.

## AI usage log

| Tool | Role in the project |
| --- | --- |
| ChatGPT | Assisted with architecture exploration, milestone planning, implementation prompts, debugging suggestions and review. |
| OpenCode | Assisted with repository implementation, test execution and diagnosis, and documentation, using the checked-in code and observed command results. |
| Google Gemini | Runtime provider for customer support. It uses the application's read-only tools; the server grounds responses in the returned facts and falls back when a live answer is unavailable. This is separate from AI-assisted development. |

The developer directed scope and release decisions and reported the manual Bruno and public Gemini results. AI-assisted edits and automated checks are not manual verification. See the [acceptance report](docs/manual-acceptance-report.md) and [release evidence](docs/submission.md#release-evidence) for provenance. This log describes how the tools were used; it does not estimate usage or reconstruct private prompts.

## Known limitations

- The evaluator is single-host, not HA. Local load tests and cloud functional acceptance do not establish sustained cloud throughput, availability guarantees, or capacity of 50,000 orders/day.
- SSE delivers current snapshots and heartbeats, not durable event replay. ETA is a straight-line heuristic, not route- or traffic-aware.
- The payment path confirms signed challenge events; it does not move or refund money. Support is single-turn and bounded by stored facts, recognized topics, provider quota and fallback.
- The public actor endpoint is unauthenticated by design for judging, restricted operationally to synthetic data, and should be disabled once judging ends.

## Endpoint reference

All 27 operations from the [public OpenAPI schema](https://tomato-live.sbvdev.tech/openapi.json) are listed below. Role and ownership rules come from the route handlers and services; role names imply an active-user Bearer JWT. The table shows normal success codes and selected runtime behavior, not every error. See [API contracts](docs/api-contracts.md) for payloads and examples.

| Method | Path | Access | Success / purpose |
| --- | --- | --- | --- |
| GET | `/health` | None | `200` process liveness |
| GET | `/ready` | None | `200` PostgreSQL and Redis ready; `503` otherwise |
| POST | `/api/auth/register` | None | `201` register a customer |
| POST | `/api/auth/login` | None | `200` exchange credentials for a JWT |
| GET | `/api/auth/me` | Any active user | `200` current user |
| POST | `/api/admin/restaurants` | Admin | `201` provision restaurant and owner account |
| POST | `/api/admin/riders` | Admin | `201` provision rider profile and account |
| PATCH | `/api/admin/riders/{rider_id}` | Admin | `200` update rider activation, availability, or capacity |
| GET | `/api/restaurants` | Any active user | `200` paginated catalog; admin can request inactive restaurants |
| GET | `/api/restaurants/{restaurant_id}` | Any active user | `200` restaurant detail; inactive restaurants visible only to owner/admin |
| PATCH | `/api/restaurants/{restaurant_id}` | Restaurant owner or admin | `200` update restaurant; activation is admin-only |
| GET | `/api/restaurants/{restaurant_id}/menu` | Any active user with restaurant visibility | `200` paginated menu; inactive items excluded |
| POST | `/api/restaurants/{restaurant_id}/menu` | Restaurant owner or admin | `201` create menu item |
| PATCH | `/api/restaurants/{restaurant_id}/menu/{item_id}` | Restaurant owner or admin | `200` update or deactivate menu item |
| POST | `/api/orders` | Customer + `Idempotency-Key` | `201` place order or replay the original result |
| GET | `/api/orders/{order_id}` | Owning customer, owning restaurant, admin, or rider with own active/picked-up/completed assignment | `200` order detail and history; an offer alone grants no access |
| POST | `/api/orders/{order_id}/status` | Authorized actor for the transition | `200` apply an allowed [state transition](#order-status-api-and-state-machine) |
| GET | `/api/orders/{order_id}/track` | Owning customer | `200` SSE snapshots; terminal state closes the stream |
| POST | `/api/payments/webhook` | Timestamped HMAC `X-Signature`; no JWT | `200` process or deduplicate signed mock payment confirmation |
| GET | `/api/riders/me` | Rider | `200` own rider profile |
| GET | `/api/riders/{rider_id}` | Owning rider or admin | `200` rider profile |
| PATCH | `/api/riders/{rider_id}/availability` | Owning rider | `200` toggle eligibility for new work |
| POST | `/api/riders/{rider_id}/location` | Owning rider | `200` update last-known location in Redis |
| GET | `/api/riders/{rider_id}/offers` | Owning rider | `200` list pending, unexpired offers |
| POST | `/api/riders/{rider_id}/offers/{offer_id}/accept` | Owning rider | `200` accept eligible offer or replay its assignment |
| POST | `/api/support/ask` | Owning customer | `200` grounded order answer, with deterministic fallback |
| POST | `/api/eval/actors` | No auth when explicitly enabled on an isolated evaluator | `200` provision synthetic actors; `404` in ordinary production. |

FastAPI also registers these routes outside OpenAPI:

| Method | Path | Access | Purpose |
| --- | --- | --- | --- |
| GET, HEAD | `/openapi.json` | None | OpenAPI schema |
| GET, HEAD | `/docs` | None | Swagger UI |
| GET, HEAD | `/docs/oauth2-redirect` | None | Swagger UI redirect helper |
| GET, HEAD | `/redoc` | None | ReDoc reference |
