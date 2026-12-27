# Tomato Live Architecture

Tomato Live is a modular FastAPI backend with separate Celery worker and outbox relay processes. PostgreSQL owns durable business state; Redis supports fast location updates, task delivery, and tracking notifications. See the [detailed architecture](docs/architecture.md), [technical walkthrough](docs/technical-walkthrough.md), and [API contracts](docs/api-contracts.md).

## System Diagram

```mermaid
flowchart LR
    Client[Customers, restaurants, riders, and evaluator]
    Client -->|HTTPS REST and SSE| Caddy[Caddy]
    Caddy --> API[FastAPI modules]
    API -->|Durable state and outbox| PG[(PostgreSQL)]
    API <-->|Location and tracking notifications| Redis[(Redis)]
    PG -->|Due events| Relay[Outbox relay and reconciler]
    Relay -->|Celery messages| Redis
    Redis -->|Task delivery| Worker[Celery dispatch worker]
    Worker <-->|Rider discovery, freshness, notifications| Redis
    Worker <-->|Jobs, offers and assignments| PG
    API -->|Optional grounded tool calls| Gemini[Google Gemini]
```

## Module Responsibilities

| Module | Responsibility |
| --- | --- |
| `auth`, `users`, `core` | JWT authentication, roles and ownership, application configuration and readiness. |
| `restaurants`, `orders` | Catalog, price snapshots, idempotent checkout, role-guarded transitions and history. |
| `payments` | Authenticate mock callbacks, verify the stored total and persist payment event deduplication. |
| `riders`, `dispatch`, `workers` | Ingest location, search eligible riders, issue and expire offers, admit capacity, and recover background work. |
| `tracking`, `support` | Owner-only SSE snapshots, ETA and grounded read-only support tools. |
| `eval_actors` | Flag-gated synthetic accounts with role-specific bearer tokens for evaluation. |

## Database Model

This is a relationship overview, not migration DDL. See the detailed [order and payment model](docs/architecture.md#5-data-model-m3--m4) and the [dispatch migration](app/database/migrations/versions/a7f3d91c0b42_add_dispatch_and_outbox.py).

```mermaid
erDiagram
    USERS ||--o| RESTAURANTS : owns
    USERS ||--o| RIDERS : has_profile
    USERS ||--o{ ORDERS : places
    RESTAURANTS ||--o{ MENU_ITEMS : offers
    RESTAURANTS ||--o{ ORDERS : receives
    ORDERS ||--|{ ORDER_ITEMS : contains
    MENU_ITEMS ||--o{ ORDER_ITEMS : snapshots
    ORDERS ||--|{ ORDER_STATUS_HISTORY : records
    USERS ||--o{ ORDER_STATUS_HISTORY : changes
    ORDERS ||--o{ ORDER_IDEMPOTENCY_KEYS : references
    USERS ||--o{ ORDER_IDEMPOTENCY_KEYS : scopes
    ORDERS ||--o| PAYMENTS : confirms
    ORDERS ||--o{ PAYMENT_WEBHOOK_EVENTS : receives
    PAYMENTS o|--o{ PAYMENT_WEBHOOK_EVENTS : associates
    ORDERS ||--o| DISPATCH_JOBS : starts
    DISPATCH_JOBS ||--o{ RIDER_OFFERS : issues
    RIDERS ||--o{ RIDER_OFFERS : receives
    RIDER_OFFERS ||--o| ORDER_ASSIGNMENTS : yields
    ORDERS ||--o{ ORDER_ASSIGNMENTS : records
    RIDERS ||--o{ ORDER_ASSIGNMENTS : fulfills
```

`outbox_events` holds due times, dispatch event payloads, leased claim metadata and publish state. Its aggregate reference is logical, not a foreign key. Location samples are not stored in the relational schema.

## Order and Dispatch Flow

1. `POST /api/orders` persists priced items, the initial `PLACED` history, and an idempotency record in one transaction. The key is scoped to customer and operation; equivalent replay returns the stored result and conflicting reuse is rejected.
2. A valid payment callback locks the order before the payment row, validates the amount, and commits the provider event and payment state together. It does not advance the order lifecycle. The owning restaurant can then transition the paid order to `ACCEPTED` and `READY`.
3. The `READY` transaction commits order state, history, dispatch job and a request outbox event together. No rider search or Celery publish runs inline with that HTTP transition. The relay commits its claim before broker I/O; its lease, retry and reconciliation logic recover stalled work. Duplicate task delivery is possible, so workers recheck durable state under locks.
4. The worker locks `Order -> DispatchJob`, finds nearby riders, and commits an offer with a timeout outbox event. Acceptance and expiry take `Order -> DispatchJob -> RiderOffer` in that order. Acceptance checks for an existing current assignment, then locks `Rider -> User` and counts active or picked-up assignments. A successful transaction writes the assignment and updates the offer and job together. Unique constraints guard one job, one pending offer per job, one assignment per offer and one current assignment per order. The rider lock protects capacity across orders.
5. An offer expires 30 seconds after issuance. Acceptance rechecks PostgreSQL wall-clock time after waiting for locks and before inserting the assignment. A late pending acceptance returns `409` and commits expiration and retry when applicable, even if the timeout worker is delayed. Replaying a previously accepted offer instead returns the existing assignment. A later dispatch attempt can offer to another eligible rider. Pickup and delivery are reserved for the assigned rider; completion frees capacity.

See the [locking and recovery walkthrough](docs/technical-walkthrough.md#1-how-do-you-prevent-double-assignment) for source references and race tests.

## Location, Payment, and Tracking

- **Location:** An authenticated rider heartbeat uses one Redis Lua update for GEO coordinates, last-seen timestamp and the latest location hash; there is no PostgreSQL write for each ping. The five-second cadence is client-driven. Default freshness is 60 seconds; timestamp-based eligibility is distinct from physical Redis key expiry. Matching checks freshness, availability and capacity within the search radius; on retries, job-specific offer history can outrank distance.
- **Payment:** `POST /api/payments/webhook` verifies timestamped HMAC-SHA256 over the exact raw body with a constant-time comparison. Timestamp tolerance, body-size checks, exact Decimal totals, and a unique provider event ID plus fingerprint protect the write path. Identical signed replays are acknowledged without reapplying payment; conflicting replays are rejected. The callback is synthetic, not money movement.
- **Tracking:** Owner-only SSE emits the initial and changed snapshots plus heartbeat comments. Redis notifications prompt refreshes; periodic reads cover missed notifications. Stale rider coordinates are omitted. ETA uses Haversine distance, a configurable road factor and speed: rider to pickup plus pickup to drop-off before pickup, then rider to drop-off. Terminal snapshots end the stream; reconnect returns current state, not event replay.

## AI Support

The support API authorizes the order owner and scopes each question to read-only facts. The exact tool names are `get_order_status`, `get_order_timeline`, `get_assignment_status`, `get_tracking_snapshot`, `get_payment_status`, and `classify_delay_reason`. Gemini is an optional tool-calling provider; the server validates tool use and renders answers from authorized facts, with deterministic fallback. The Redis provider limit is not general API rate limiting. See the [support design](docs/architecture.md#84-customer-support-m8).

## Deployment and Trade-offs

Caddy terminates HTTPS and proxies API and SSE traffic. The [production Compose stack](compose.prod.yml) gates startup on migrations and dependency health; PostgreSQL and Redis stay on the internal network. The [public evaluator overlay](compose.prod.eval.yml) enables the synthetic actor hook for judging, while the ordinary production profile leaves it off. See the [runbook](docs/deployment.md) and [deployment evidence](docs/submission.md#release-evidence).

The single-host design simplifies operations but is not highly available. The outbox trades immediate dispatch for recoverable, at-least-once delivery without a distributed transaction. Redis location state favors current freshness over durable history. SSE snapshots and heuristic ETA are not replay or road routing. The [compliance audit](docs/evaluation-compliance.md) records strict nearest-first, error-format and replay interpretation limitations, the scope of live AI evidence, and the unverified official 300-order workload.
