# Tomato Live — Architecture

## 1. Overview

Tomato Live is a modular monolith FastAPI backend backed by PostgreSQL and Redis. The codebase is organized by domain module (`auth`, `users`, `restaurants`, `orders`, etc.) with shared cross-cutting concerns in `core`, `database`, `common`, and `workers`.

M1–M3 prioritize correctness, data integrity, and clear boundaries over premature service decomposition. PostgreSQL is the source of truth for identity, restaurant/menu data, orders, and order lifecycle history.

## 2. Runtime Components

```mermaid
flowchart LR
    C[Client / Admin CLI] -->|HTTP JSON| API[FastAPI app]
    API -->|SQLAlchemy / psycopg| PG[(PostgreSQL)]
    API -->|readiness ping| R[(Redis)]
    W[Celery worker] -->|broker/result| R
    W -->|future tasks| PG
    API -. no M3 order events .-> W
```

| Component | Responsibility | M3 status |
|---|---|---|
| FastAPI API (`app.main`) | HTTP routing, auth, validation, domain orchestration | Active |
| PostgreSQL | Durable source of truth, constraints, transactions, locks | Active |
| Redis | Readiness dependency; Celery broker/backend | Active (broker/ready) |
| Celery worker | Background jobs | Running scaffold; no M3 order tasks |
| Admin CLI (`scripts/bootstrap_admin.py`) | Controlled initial admin creation | Active |

## 3. Module Layout

```text
app/
  core/         config, security, auth deps, exceptions, readiness
  database/     engine/session/base, Alembic env + versions
  common/       shared schemas/constants
  modules/
    auth/       register/login/me
    users/      user model + schemas
    restaurants/ provisioning, restaurant/menu APIs
    orders/     order models/schemas/service/state machine/router
    payments|riders|dispatch|tracking|support  routers/placeholders for future milestones
  workers/      Celery app/tasks
scripts/        bootstrap_admin.py
tests/          unit + integration (real PostgreSQL)
```

### Dependency direction
- `modules/*` may depend on `core`, `database`, `common`, and their own domain models/schemas/services.
- `core` does not depend on feature business workflows.
- Routers handle HTTP concerns; services handle business rules and transactions; models define persistence.

## 4. Core Cross-Cutting Design

### 4.1 Configuration
- Pydantic Settings (`app/core/config.py`) loads canonical env vars: `APP_NAME`, `DEBUG`, `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `ACCESS_TOKEN_EXPIRE_MINUTES`, `PAYMENT_WEBHOOK_SECRET`, `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` (default `300`).
- `PAYMENT_WEBHOOK_SECRET` has no insecure default. If unset, `POST /api/payments/webhook` fails securely with `503`; if set to a placeholder or too-short value, settings validation fails at startup. Deployment supplies the evaluation secret through the environment, not application code.
- PostgreSQL DSN uses `postgresql+psycopg://`.
- Docker Compose overrides hosts for in-network services (`postgres`, `redis`).

### 4.2 Error handling
- Domain errors raise `AppError` subclasses (`app/core/exceptions.py`).
- Global handler returns JSON `{"detail": ...}` with explicit status code.
- Validation errors use FastAPI/Pydantic 422 responses.

### 4.3 Authentication & authorization
- Passwords hashed with bcrypt (`passlib`).
- JWT access tokens (`python-jose`) contain subject (`user_id`) and role claim; expiry enforced.
- `get_current_user` resolves user from DB by token subject and rejects missing/invalid/inactive users.
- `require_roles(...)` enforces role checks from current DB-backed user.
- Order reads additionally apply resource-level authorization (ownership/admin rules).

### 4.4 Persistence
- SQLAlchemy 2.x ORM, `sessionmaker` per request (`get_db` dependency).
- `app.database.base` imports model modules so Alembic autogenerate sees metadata.
- Migrations are versioned and reversible; integration tests verify upgrade/downgrade behavior.

## 5. Data Model (M3 + M4)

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
    orders ||--o| order_idempotency_keys : dedupes
    users ||--o{ order_idempotency_keys : scopes
    orders ||--o| payments : confirmed_by
    payments ||--o{ payment_webhook_events : referenced_by
    orders ||--o{ payment_webhook_events : records

    users {
        uuid id PK
        string email UK
        string password_hash
        enum role
        bool is_active
    }
    restaurants {
        uuid id PK
        uuid owner_id UK,FK
        string name
        numeric latitude
        numeric longitude
        bool is_active
        bool is_open
    }
    menu_items {
        uuid id PK
        uuid restaurant_id FK
        string name
        numeric price
        bool is_available
        bool is_active
    }
    orders {
        uuid id PK
        uuid customer_id FK
        uuid restaurant_id FK
        enum status
        enum payment_status
        numeric subtotal
        numeric delivery_fee
        numeric total
        string currency
    }
    order_items {
        uuid id PK
        uuid order_id FK
        uuid menu_item_id FK
        string item_name
        numeric unit_price
        int quantity
        numeric line_total
    }
    order_status_history {
        uuid id PK
        uuid order_id FK
        enum previous_status
        enum new_status
        uuid changed_by_user_id FK
        string reason
    }
    order_idempotency_keys {
        uuid id PK
        uuid customer_id FK
        string key
        string operation
        string request_fingerprint
        uuid order_id FK
        json         response_snapshot
    }
    payments {
        uuid id PK
        uuid order_id UK,FK
        string provider
        numeric amount
        string currency
        enum status
        string provider_event_id
        timestamp paid_at
        bool refund_required
        timestamp created_at
        timestamp updated_at
    }
    payment_webhook_events {
        uuid id PK
        string provider
        string provider_event_id UK
        string event_type
        uuid order_id FK
        string payload_fingerprint
        string processing_status
        uuid payment_id FK
        string outcome_detail
        timestamp received_at
        timestamp processed_at
    }
```

### Integrity rules
- `restaurants.owner_id` unique (one owner, one restaurant).
- All historical FKs use `ON DELETE RESTRICT`.
- Money: `Numeric(12,2)` for order totals, `Numeric(10,2)` for item prices; `Decimal` in Python.
- Checks: positive price/quantity, coordinate ranges, `total = subtotal + delivery_fee`, line-total consistency.
- `order_idempotency_keys` unique on `(customer_id, key, operation)`.
- `order_items` unique on `(order_id, menu_item_id)` after duplicate normalization.
- `payments` unique on `order_id` (one authoritative payment record per order in the mock-provider design), positive `Numeric(12,2)` amount, currency derived from the order, existing `payment_status` enum type reused, `refund_required` for paid cancellations.
- `payment_webhook_events` unique on `(provider, provider_event_id)`; `payload_fingerprint` is a deterministic SHA-256 over event type, order ID, and normalized amount; `processing_status` constrained to `processed` / `duplicate_confirmation`.
- Consistent row-lock order across payment processing, order acceptance, and cancellation: `orders` row (`FOR UPDATE`) → `payments` row (`FOR UPDATE`) → `payment_webhook_events` insert (DB uniqueness).

## 6. Key Workflows

### 6.1 Admin bootstrap and restaurant provisioning
```mermaid
sequenceDiagram
    participant Op as Operator
    participant CLI as bootstrap_admin.py
    participant DB as PostgreSQL
    participant API as FastAPI
    Op->>CLI: ADMIN_* env vars / interactive password
    CLI->>DB: insert admin user (role=admin)
    Op->>API: POST /api/auth/login
    Op->>API: POST /api/admin/restaurants (Bearer admin)
    API->>DB: tx: create owner user + restaurant
    API-->>Op: 201 RestaurantPublic
```

No admin is created at app startup. Public registration creates customers only.

### 6.2 Order creation (idempotent, atomic)
```mermaid
sequenceDiagram
    participant Cust as Customer
    participant API as Orders API
    participant DB as PostgreSQL
    Cust->>API: POST /api/orders + Idempotency-Key
    API->>DB: BEGIN
    API->>DB: find idempotency record (customer,key,operation)
    alt same key + same fingerprint
        DB-->>API: existing snapshot
        API-->>Cust: 201 original response
    else same key + different fingerprint
        API-->>Cust: 409 conflict
    else new key
        API->>DB: SELECT restaurant FOR UPDATE
        API->>DB: SELECT menu_items FOR UPDATE (sorted ids)
        API->>API: validate + normalize + Decimal pricing
        API->>DB: insert order + items + status_history + idempotency_key(snapshot)
        API->>DB: COMMIT
        API-->>Cust: 201 order response
    end
```

Concurrency safety:
- Unique constraint on `(customer_id, key, operation)` prevents duplicate logical creates.
- Row locks on restaurant/menu items ensure consistent pricing/availability checks.
- On unique-key race, service re-reads committed idempotency row: replay if fingerprint matches, else conflict.
- Transaction rollback removes partial writes.

### 6.3 Order status transition
```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED: restaurant owner + payment SUCCEEDED
    PLACED --> CANCELLED: customer/restaurant/admin + reason
    ACCEPTED --> READY: restaurant owner
    ACCEPTED --> CANCELLED: restaurant/admin + reason
    READY --> PICKED_UP: assigned rider only (M5)
    PICKED_UP --> DELIVERED: assigned rider only (M5)
    DELIVERED --> [*]
    CANCELLED --> [*]
```

Transition handling:
- `SELECT order FOR UPDATE`.
- Centralized `evaluate_transition(...)` checks actor, ownership, current/target state, payment confirmation, and reason.
- On success: update status/timestamp, append `order_status_history`, commit.
- Repeated or stale transitions return 409; unauthorized mutations return 403.

## 7. Authorization Matrix (M3)

| Action | Customer | Restaurant owner | Rider | Admin |
|---|---:|---:|---:|---:|
| Register (public) | Yes (self) | No | No | No (CLI bootstrap) |
| Provision restaurant | No | No | No | Yes |
| View active restaurants/menu | Yes | Yes | Yes | Yes |
| Manage own restaurant/menu | No | Yes (own) | No | Yes |
| Deactivate restaurant | No | No | No | Yes |
| Create order | Yes | No | No | No |
| Read order | Own only | Own restaurant only | No (until assignment) | Yes |
| Accept/Ready | No | Own restaurant | No | No (no rule bypass) |
| Cancel PLACED | Own order | Own restaurant | No | Yes |
| Cancel ACCEPTED | No | Own restaurant | No | Yes |
| Pickup/Deliver | No | No | Assigned only (future) | No |

### 6.4 Payment webhook processing (M4)
```mermaid
sequenceDiagram
    participant Provider as Mock Provider
    participant API as Webhook API
    participant DB as PostgreSQL
    Provider->>API: POST /api/payments/webhook + X-Signature
    API->>API: enforce body size, read exact raw bytes
    API->>API: parse header, HMAC-SHA256(secret, t + "." + raw), compare_digest, tolerance check
    API->>API: JSON Decimal parse + payload validation + fingerprint
    API->>DB: lookup event by (provider, provider_event_id)
    alt known event + same fingerprint
        DB-->>API: existing event
        API-->>Provider: 200 already_processed
    else new or conflicting event
        API->>DB: BEGIN; SELECT order FOR UPDATE
        API->>API: verify amount == order.total (Decimal)
        API->>DB: SELECT payment FOR UPDATE; insert/update payment; update order.payment_status
        API->>DB: insert payment_webhook_event; COMMIT
        API-->>Provider: 200 processed / duplicate_confirmation
    end
```

`payment.succeeded` never changes `orders.status`; it only sets `orders.payment_status=SUCCEEDED`. Restaurant acceptance (`PLACED -> ACCEPTED`) reads the committed `payment_status` under the order row lock inside the status-transition transaction.

Cancellation reconciliation:
- Cancelled order receiving a valid `payment.succeeded` event: payment is recorded with `status=SUCCEEDED` and `refund_required=true`; order remains `CANCELLED`.
- Paid order cancelled through the authorized status API: cancellation sets `refund_required=true` on the existing payment in the same transaction; payment is never marked refunded.
- Concurrent payment and cancellation serialize on the `orders` row lock.
- No actual refund execution exists; `refund_required` is a durable reconciliation flag only.

## 8. API Surface (M3 + M4 + M5.1)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/health` | none | Liveness |
| GET | `/ready` | none | PostgreSQL/Redis readiness |
| POST | `/api/auth/register` | none | Customer registration |
| POST | `/api/auth/login` | none | JWT login |
| GET | `/api/auth/me` | bearer | Current user |
| POST | `/api/admin/restaurants` | admin | Provision restaurant + owner |
| POST | `/api/admin/riders` | admin | Provision rider user + rider profile |
| PATCH | `/api/admin/riders/{rider_id}` | admin | Admin rider activation/availability/capacity update |
| GET | `/api/restaurants` | bearer | List restaurants (bounded) |
| GET | `/api/restaurants/{id}` | bearer | Restaurant detail |
| GET | `/api/restaurants/{id}/menu` | bearer | Menu list (bounded) |
| PATCH | `/api/restaurants/{id}` | owner/admin | Update restaurant |
| POST | `/api/restaurants/{id}/menu` | owner/admin | Create menu item |
| PATCH | `/api/restaurants/{id}/menu/{item_id}` | owner/admin | Update/deactivate menu item |
| POST | `/api/orders` | customer + `Idempotency-Key` | Create order |
| GET | `/api/orders/{order_id}` | bearer | Read order (authorized) |
| POST | `/api/orders/{order_id}/status` | bearer | Transition order status |
| POST | `/api/payments/webhook` | `X-Signature` HMAC | Verify and process provider payment webhook |
| GET | `/api/riders/me` | rider | Own rider profile |
| GET | `/api/riders/{rider_id}` | rider owner/admin | Rider profile |
| PATCH | `/api/riders/{rider_id}/availability` | rider owner | Update availability |
| POST | `/api/riders/{rider_id}/location` | rider owner | Update latest known location (Redis) |

### 8.1 Rider location/availability (M5.1)

- PostgreSQL `riders` table stores rider identity/capacity/active/available state linked 1:1 to a `users` row with role `rider`.
- Redis stores latest-known location state only (no PostgreSQL writes per ping): `tomato:riders:geo` (GEOSET), `tomato:riders:last_seen` (ZSET epoch ms), `tomato:rider:{id}:location` (HASH). Writes use one Lua script for atomic GEO+ZSET+HASH update and stale-older-than-current protection.
- Freshness rule: online/eligible only when last_seen age < `RIDER_LOCATION_TTL_SECONDS` (default 60). Missing heartbeat or Redis unavailable => not eligible (fail closed); location update returns 503 on Redis failure.
- Nearby eligibility lookup is internal for M6: `GEOSEARCH` + bounded candidate count + DB eligibility/capacity checks + freshness filter. It does not assign orders or reserve capacity.

```mermaid
flowchart LR
    RiderApp -->|POST /api/riders/{id}/location| API
    API -->|auth + rider ownership + coord validation| RiderService
    RiderService -->|Lua: GEOADD + ZADD last_seen + HSET location| Redis
    RiderService -->|profile/capacity/active checks| PostgreSQL
    DispatchM6 -->|find_nearby_eligible_riders| RiderService
    RiderService -->|GEOSEARCH + freshness/eligibility filter| Redis
```

## 9. Observability, Testing, and Verification

### Testing layers
- **Unit:** state machine rules, fingerprint normalization, auth/security helpers, raw-body HMAC signature verification, webhook payload validation.
- **Integration (real PostgreSQL):** auth, restaurant/menu APIs, order creation/retrieval/transitions, idempotency replay/conflict/concurrency, payment webhook verification/amount checks/idempotency/concurrency/rollback/cancellation reconciliation, migration upgrade/downgrade, bounded query counts.
- **Runtime smoke:** Docker stack + end-to-end HTTP flow (`/tmp/opencode/m3_smoke.py`) including cleanup.

### Quality gates used
- `pytest -q` (full suite).
- `alembic upgrade head`, `alembic check`, single head.
- Docker Compose up/build and endpoint checks.

## 10. Design Decisions and Tradeoffs

- **Modular monolith:** simpler transactional consistency for order/payment/state workflows; can extract services later.
- **DB-enforced idempotency:** correctness under retries/concurrency over best-effort in-memory dedupe.
- **State machine centralization:** avoids scattered transition rules and inconsistent authorization.
- **Snapshot pricing:** order items store price/name at purchase time for auditability.
- **Raw-body webhook verification and DB-backed idempotency:** prevents signature bypass, replay outside tolerance, and cross-process duplicate processing (Redis-only or in-memory dedupe would not be authoritative).
- **One authoritative payment per order:** matches the challenge's single-charge mock provider; multiple future attempts would require a separate attempt/ledger model.
- **Refund reconciliation flag, not refund execution:** avoids falsely claiming a refund happened.
- **No transactional outbox in M4:** not required until dispatch event publication in M5.
- **Rider endpoints blocked:** avoids insecure placeholder authorization before assignment model exists.

## 11. Future Evolution

- **M4 Payments (complete):** payment records, persistent webhook events, raw-body HMAC verification, idempotent processing, cancellation reconciliation flag.
- **M5.1 Rider location/availability (complete):** rider profiles/provisioning, availability, Redis GEO freshness, internal nearby-eligible lookup contract for dispatch.
- **M6 Dispatch:** assignment/offers, dispatch state, rider-only pickup/delivery authorization, capacity reservation using M5.1 eligibility.
- **M7 Tracking/hardening:** location-ingestion history if needed, ETA, customer timeline/read models, rate limiting, load tests, observability metrics/tracing.
