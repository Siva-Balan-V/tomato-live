# Tomato Live — Architecture

## 1. Overview

Tomato Live is a modular monolith FastAPI backend backed by PostgreSQL and Redis. The codebase is organized by domain module (`auth`, `users`, `restaurants`, `orders`, etc.) with shared cross-cutting concerns in `core`, `database`, `common`, and `workers`.

M1–M3 prioritize correctness, data integrity, and clear boundaries over premature service decomposition. PostgreSQL is the source of truth for identity, restaurant/menu data, orders, and order lifecycle history.

## 2. Runtime Components

```mermaid
flowchart LR
    C[Client / Admin CLI] -->|HTTP JSON and SSE| API[FastAPI app]
    API -->|SQLAlchemy / psycopg| PG[(PostgreSQL)]
    API -->|readiness, rider location, tracking hints| R[(Redis)]
    Relay[Outbox relay] -->|claim, reconcile, record publish outcome| PG
    Relay -->|publish due Celery tasks| R
    W[Celery worker] -->|consume tasks and search GEO| R
    W -->|dispatch jobs and offers| PG
```

| Component | Responsibility | Runtime role |
|---|---|---|
| FastAPI API (`app.main`) | HTTP routing, auth, validation, domain orchestration | Active |
| PostgreSQL | Durable source of truth, constraints, transactions, locks | Active |
| Redis | Rider location/freshness, best-effort tracking hints, and Celery broker/backend | Active |
| Celery worker | Dispatch search and offer expiration | M6 |
| Outbox relay | Publish due dispatch events and reconcile overdue workflows | M6 |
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
    payments|riders|dispatch  payment, rider presence, dispatch workflows
    tracking/   customer SSE snapshots, ETA, Redis Pub/Sub fanout
    support/    owner-scoped fact tools, delay assessment, optional LLM adapter
  workers/      Celery app/tasks and outbox relay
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
- JWT access tokens (`PyJWT`, fixed HS256) contain subject (`user_id`) and role claim; expiry is required and enforced.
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
    READY --> PICKED_UP: assigned rider only
    PICKED_UP --> DELIVERED: assigned rider only
    DELIVERED --> [*]
    CANCELLED --> [*]
```

Transition handling:
- `SELECT order FOR UPDATE`.
- Centralized `evaluate_transition(...)` checks actor, ownership, current/target state, payment confirmation, and reason.
- On success: update status/timestamp, append `order_status_history`, commit.
- Repeated or stale transitions return 409; unauthorized mutations return 403.

## 7. Order and Restaurant Authorization Matrix

| Action | Customer | Restaurant owner | Rider | Admin |
|---|---:|---:|---:|---:|
| Register (public) | Yes (self) | No | No | No (CLI bootstrap) |
| Provision restaurant | No | No | No | Yes |
| View active restaurants/menu | Yes | Yes | Yes | Yes |
| Manage own restaurant/menu | No | Yes (own) | No | Yes |
| Deactivate restaurant | No | No | No | Yes |
| Create order | Yes | No | No | No |
| Read order | Own only | Own restaurant only | Own `ACTIVE`, `PICKED_UP`, or `COMPLETED` assignment | Yes |
| Accept/Ready | No | Own restaurant | No | No (no rule bypass) |
| Cancel PLACED | Own order | Own restaurant | No | Yes |
| Cancel ACCEPTED | No | Own restaurant | No | Yes |
| Pickup/Deliver | No | No | Assigned only | No |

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

## 8. API Surface (through M7)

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
| GET | `/api/orders/{order_id}/track` | owning customer | Stream current tracking snapshots (SSE) |
| POST | `/api/orders/{order_id}/status` | bearer | Transition order status |
| POST | `/api/payments/webhook` | `X-Signature` HMAC | Verify and process provider payment webhook |
| GET | `/api/riders/me` | rider | Own rider profile |
| GET | `/api/riders/{rider_id}` | rider owner/admin | Rider profile |
| PATCH | `/api/riders/{rider_id}/availability` | rider owner | Update availability |
| POST | `/api/riders/{rider_id}/location` | rider owner | Update latest known location (Redis) |
| GET | `/api/riders/{rider_id}/offers` | rider owner | List pending, unexpired offers |
| POST | `/api/riders/{rider_id}/offers/{offer_id}/accept` | rider owner | Accept offer and create assignment |

### 8.1 Rider location/availability (M5.1)

- PostgreSQL `riders` table stores rider identity/capacity/active/available state linked 1:1 to a `users` row with role `rider`.
- Redis stores latest-known location state only (no PostgreSQL writes per ping): `tomato:riders:geo` (GEOSET), `tomato:riders:last_seen` (ZSET epoch ms), `tomato:rider:{id}:location` (HASH). Writes use one Lua script for atomic GEO+ZSET+HASH update and stale-older-than-current protection.
- Freshness rule: online/eligible only when last_seen age < `RIDER_LOCATION_TTL_SECONDS` (default 60). Missing heartbeat or Redis unavailable => not eligible (fail closed); location update returns 503 on Redis failure.
- The M5.1 `find_nearby_eligible_riders` helper is an internal, capped, read-only lookup. It does not check occupied capacity or reserve it. M6 uses the location store and freshness rule directly, with its own candidate and capacity checks.

```mermaid
flowchart LR
    RiderApp -->|POST /api/riders/{id}/location| API
    API -->|auth + rider ownership + coord validation| RiderService
    RiderService -->|Lua: GEOADD + ZADD last_seen + HSET location| Redis
    RiderService -->|profile/capacity/active checks| PostgreSQL
    Worker[Dispatch worker] -->|full-radius GEOSEARCH and batched heartbeat lookup| Redis
    Worker -->|rider/user eligibility and occupied capacity| PostgreSQL
```

### 8.2 Dispatch and Assignment (M6)

**Trigger and persistence.** Only the owning restaurant can move a paid (`SUCCEEDED`) order from `ACCEPTED` to `READY`. The status, history, job, and `DISPATCH_REQUESTED` outbox event commit together. Order creation and payment confirmation do not start dispatch. No request handler searches Redis GEO, calls the worker, or publishes to Celery inline as part of dispatch. Migration `a7f3d91c0b42` adds `dispatch_jobs`, `rider_offers`, `order_assignments`, and `outbox_events`. Database constraints enforce one job per order, one pending offer per job, one assignment per offer, and at most one current (`ACTIVE` or `PICKED_UP`) assignment per order.

**Search and offer lifetime.** The worker rechecks the paid `READY` state and the job's due time. It uses the restaurant coordinates and the smaller of `DISPATCH_SEARCH_RADIUS_KM` and `RIDER_SEARCH_MAX_RADIUS_KM`. Redis `GEOSEARCH` returns the complete radius without a `COUNT` cap, so a crowded near prefix cannot hide farther candidates. The worker prefers riders not yet offered this job, then least recently offered, with distance and rider ID as tie-breakers. It evaluates batches of up to `RIDER_SEARCH_MAX_CANDIDATES`, reading heartbeats per batch and checking freshness, active/available rider and active rider account, and remaining capacity. The bound applies to candidate evaluation batches, not the GEO result size. No eligible candidate or a Redis location error schedules a retry. A pending offer consumes no capacity and expires exactly 30 seconds after `offered_at`, using PostgreSQL wall-clock time. Its expiration event is due at `expires_at`; acceptance is rejected at or after that timestamp regardless of task timing.

**Acceptance and capacity.** Acceptance rechecks the offer, job, paid `READY` order, rider/account eligibility, and occupied capacity under row locks. A successful accept marks the offer `ACCEPTED`, the job `ASSIGNED`, and creates an `ACTIVE` assignment without changing order status. Replaying the same accepted offer returns its existing assignment. Expired or invalidated pending offers schedule a retry. Pickup changes the assignment to `PICKED_UP`; delivery changes it to `COMPLETED` and frees capacity. Rider or admin availability changes never release an assignment or gate fulfillment of existing work. Admin deactivation is rejected while any `ACTIVE` or `PICKED_UP` assignment exists, and admin capacity changes cannot set capacity below that count. Existing public cancellation rules are unchanged: no `READY` or post-pickup cancellation. When cancellation cleanup runs, it cancels an existing job, pending offer, and current assignment if present.

**Lock protocol.** Acquire workflow row locks in order → job → offer → assignment → rider → user order, skipping absent or unneeded levels. For example, pickup/delivery use order → assignment → rider → user, while rider availability and admin edits use rider → user. The shared rider/account locks serialize capacity checks and updates across different orders. Outbox claims use separate transactions.

**Relay and recovery.** The `outbox-relay` process polls PostgreSQL for due events and expired claims. It claims a bounded batch using row locks and leases, commits before broker I/O, renews a live lease before sending, and records the outcome only for the matching claim token. Publish failures return to pending with bounded backoff. A crash after broker send but before recording success can cause duplicate delivery; worker state and time checks make stale or duplicate tasks safe. The relay also runs reconciliation on startup and roughly every 30 seconds, resolving overdue offers and recovering stalled due work. Neither polling nor reconciliation changes the exact offer acceptance deadline.

### 8.3 Live Order Tracking (M7)

**Read path and privacy.** The stream is a projection of existing state; no new tables or migrations. The API validates the header JWT and uses its subject to look up the active customer and owned order on each snapshot read. One bounded PostgreSQL query loads the order, payment status, restaurant coordinates, and relevant assignment. The database session closes before the Redis read or stream send; an open connection does not hold a database session. For a nonterminal order with a current assignment, the API reads the rider location hash, whose coordinates and server timestamp come from the same write. Only fresh rider coordinates are serialized. Pickup/dropoff coordinates and internal lifecycle timestamps are used to build the snapshot and estimate but are not serialized as separate fields. No Redis location read is needed for an unassigned or terminal order. See the [API contract](api-contracts.md#12-live-order-tracking-m7) for the payload and errors.

**Refresh and fanout.** Order status changes, payment confirmation, and offer acceptance publish order-ID hints after commit; stored location pings can publish rider-ID hints after the Redis write. These are best-effort Redis Pub/Sub messages (`order:<uuid>` or `rider:<uuid>` on `<prefix>:tracking:changes`), not event payloads or outbox entries. Each API process runs one listener and indexes its own connections by order and assigned rider. Hints wake the matching streams to re-read state; one wake flag per connection coalesces bursts, and identical serialized snapshots are suppressed. Periodic refreshes catch missed hints, stale locations, and access changes. Redis loss can remove live location from a snapshot without preventing PostgreSQL order updates from appearing. There is no cursor or replay on reconnect.

**ETA.** Use Haversine distance with Earth radius `6371.0088` km. Before pickup, sum rider → restaurant and restaurant → delivery distances. Once the order or assignment is `PICKED_UP`, use only rider → delivery. Convert to seconds with `ceil(distance_km * road_factor * 3600 / speed_kmh)`. A nonterminal estimate needs a fresh rider position and the coordinates for the applicable legs; otherwise it is `null`. `DELIVERED` reports `0`, and `CANCELLED` reports `null`. This is a fixed-speed heuristic without routing, traffic, prep time, or a ticking countdown.

| Setting | Default | Meaning |
|---|---:|---|
| `TRACKING_SPEED_KMH` | 25 | Assumed speed (`0 < speed <= 150`) |
| `TRACKING_ROAD_FACTOR` | 1.25 | Distance multiplier (`1` to `5`) |
| `TRACKING_REFRESH_SECONDS` | 5 | Fallback refresh interval (`0 < interval <= 60`) |
| `TRACKING_HEARTBEAT_SECONDS` | 15 | Idle SSE comment interval (`0 < interval <= 60`) |
| `RIDER_LOCATION_TTL_SECONDS` | 60 | Hide location once the ping age reaches this threshold |

**Internal snapshot.** `app.modules.tracking.service.load_snapshot(order_id, customer_id)` returns a `TrackingSnapshot` without opening an SSE stream. Pass the authenticated customer's ID; the service enforces ownership and active customer status. Async callers must run the synchronous read in a worker thread. Internal lifecycle timestamps are available as model attributes, not public SSE fields.

**Stream limits.** ASGI sends have a 10-second timeout, shortened for event payloads by the JWT's remaining lifetime. Subscriptions are removed when the stream ends or the client disconnects. JWT expiry and terminal orders end the stream. Each connection still performs its own reads; there is no application-level cap on stream count or tracking rate limit. Deploy with proxy buffering disabled and idle timeouts that allow heartbeats. No stream capacity or production latency target has been verified.

### 8.4 Customer Support (M8)

`POST /api/support/ask` authenticates a customer and loads an owner-scoped, request-local set of facts using the M7 snapshot and existing order history, payment, dispatch, and offer records. The PostgreSQL facts use one read-only repeatable-read transaction, which closes before Redis enrichment and provider I/O. The six read-only tools take empty arguments: `get_order_status`, `get_order_timeline`, `get_assignment_status`, `get_tracking_snapshot`, `get_payment_status`, and `classify_delay_reason`. The timeline is capped at the latest 12 transitions and excludes actor IDs and free text.

The optional OpenAI-compatible Chat Completions adapter supports `openai` and `gemini` through trusted fixed endpoints. It sends normalized question topics and minimized tool facts. It sends no raw question text, order or account IDs, precise location, or free-form database text. The tool menu includes only recognized topics and their required context. The model receives JSON results and may select or order sections it actually executed. The server validates the selection and renders factual text itself. No free-form model output is returned. Gemini tool-call metadata (`extra_content.google.thought_signature`) is preserved exactly when returned; it is never fabricated. The tool loop has at most six distinct calls and three model requests, capped JSON sizes and completion tokens, zero retries, a shared provider deadline, and a shared Redis sliding-window Gemini request limit (default 12 RPM). The endpoint budgets 12 seconds and reserves time for local fallback if the provider stalls. Disabled, timed-out, rate-limited, or invalid provider responses use the same facts locally and report `fallback`.

Delay assessment compares elapsed time in the current stage with a configurable threshold, including equality:

| Current stage | Anchor | Default seconds | Classification at threshold |
|---|---|---:|---|
| Payment pending | Order creation | 300 | `PAYMENT_DELAY` |
| Paid, awaiting acceptance | Payment confirmation | 600 | `ACCEPTANCE_DELAY` |
| Preparation | Restaurant acceptance | 1200 | `PREPARATION_DELAY` |
| Dispatch | Ready time and active workflow evidence | 300 | `DISPATCH_DELAY` |
| Awaiting pickup | Rider assignment | 900 | `PICKUP_DELAY` |
| In transit | Pickup, with current live tracking evidence needed for delay | 1800 | `DELIVERY_DELAY` |

Tune `SUPPORT_{PAYMENT,ACCEPTANCE,PREPARATION,DISPATCH,PICKUP,DELIVERY}_DELAY_SECONDS`. Each assessment returns evidence codes, timestamps, the applicable threshold and elapsed time where known, a certainty label where justified, and an operational check where useful. `NO_DELAY` means below the current stage threshold, not that delivery is on time. Missing or conflicting evidence, terminal orders, or insufficient tracking evidence for an overdue delivery can yield `UNKNOWN`. Offer expiry and a corroborated search without eligible riders are dispatch observations, not proof of the underlying cause. Classification does not use ETA as a promised deadline.

Limits: Topic recognition is English and rule-based, and the endpoint is read-only and single-turn. PostgreSQL and Redis reads are not a cross-store transaction. Clock skew across services can make timestamp evidence inconsistent and yield `UNKNOWN`. A [one-case public Gemini smoke](submission.md#r42-live-gemini-smoke) passed per developer evidence; no full six-case live suite or production load test is claimed.

### 8.5 Evaluation and retention (M9)

The evaluation router is hidden behind a default-off flag before body parsing. Enabled only in a disposable stack, it creates uniquely identified riders, restaurants with menu items, and customers atomically. Actor passwords are independently random and discarded; tokens are sent only in a non-cacheable response. The loopback-only evaluation Compose stack uses two API processes, four Celery workers in the pool, and a separate relay. Its normal workload disables paid AI.

The relay prunes at most 500 old, published terminal-job or resolved-offer events per sweep after a seven-day safety window. Pending, claimed, active-workflow, and ambiguous events are retained. Evaluation uses public HTTP/SSE for the main workflow and a separate read-only SQL audit after load. See the [compliance matrix](evaluation-compliance.md).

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
- **Transactional outbox in M6:** the database commit is independent of broker availability; publication can be retried by the relay.
- **Assignment-based authorization:** receiving an offer alone does not grant order access or fulfillment permissions.

## 11. Future Evolution

- **M4 Payments (complete):** payment records, persistent webhook events, raw-body HMAC verification, idempotent processing, cancellation reconciliation flag.
- **M5.1 Rider location/availability (complete):** rider profiles/provisioning, availability, Redis GEO freshness, and an internal nearby lookup.
- **M6 Dispatch (complete):** asynchronous search, expiring rider offers, capacity-aware assignment, and assigned-rider fulfillment.
- **After the M7 tracking slice:** durable timeline or location history if needed, rate limiting, load tests, and observability metrics/tracing.
