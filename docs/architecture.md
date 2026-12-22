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
- Pydantic Settings (`app/core/config.py`) loads canonical env vars: `APP_NAME`, `DEBUG`, `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `ACCESS_TOKEN_EXPIRE_MINUTES`.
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

## 5. Data Model (M3)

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
        json response_snapshot
    }
```

### Integrity rules
- `restaurants.owner_id` unique (one owner, one restaurant).
- All historical FKs use `ON DELETE RESTRICT`.
- Money: `Numeric(12,2)` for order totals, `Numeric(10,2)` for item prices; `Decimal` in Python.
- Checks: positive price/quantity, coordinate ranges, `total = subtotal + delivery_fee`, line-total consistency.
- `order_idempotency_keys` unique on `(customer_id, key, operation)`.
- `order_items` unique on `(order_id, menu_item_id)` after duplicate normalization.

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

## 8. API Surface (M3)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/health` | none | Liveness |
| GET | `/ready` | none | PostgreSQL/Redis readiness |
| POST | `/api/auth/register` | none | Customer registration |
| POST | `/api/auth/login` | none | JWT login |
| GET | `/api/auth/me` | bearer | Current user |
| POST | `/api/admin/restaurants` | admin | Provision restaurant + owner |
| GET | `/api/restaurants` | bearer | List restaurants (bounded) |
| GET | `/api/restaurants/{id}` | bearer | Restaurant detail |
| GET | `/api/restaurants/{id}/menu` | bearer | Menu list (bounded) |
| PATCH | `/api/restaurants/{id}` | owner/admin | Update restaurant |
| POST | `/api/restaurants/{id}/menu` | owner/admin | Create menu item |
| PATCH | `/api/restaurants/{id}/menu/{item_id}` | owner/admin | Update/deactivate menu item |
| POST | `/api/orders` | customer + `Idempotency-Key` | Create order |
| GET | `/api/orders/{order_id}` | bearer | Read order (authorized) |
| POST | `/api/orders/{order_id}/status` | bearer | Transition order status |

## 9. Observability, Testing, and Verification

### Testing layers
- **Unit:** state machine rules, fingerprint normalization, auth/security helpers.
- **Integration (real PostgreSQL):** auth, restaurant/menu APIs, order creation/retrieval/transitions, idempotency replay/conflict/concurrency, migration upgrade/downgrade, bounded query counts.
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
- **No payment/refund mutation in M3:** prevents false financial state; keeps clear M4 boundary.
- **Rider endpoints blocked:** avoids insecure placeholder authorization before assignment model exists.

## 11. Future Evolution

- **M4 Payments:** payment records, provider webhook verification, idempotent payment events, refunds, transactional outbox.
- **M5 Dispatch:** rider assignment/offers, dispatch state, rider-only pickup/delivery authorization.
- **M6 Tracking:** location ingestion, ETA, customer timeline/read models.
- **Scale hardening:** rate limiting, idempotency key TTL/archive policy, list endpoints with keyset pagination, load tests, observability metrics/tracing.
