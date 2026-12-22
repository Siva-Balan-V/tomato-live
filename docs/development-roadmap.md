# Tomato Live — Development Roadmap

## 1. Roadmap Principles

- **Correctness before scale:** money, state transitions, and authorization are enforced server-side with DB constraints.
- **Thin vertical slices:** each milestone delivers runnable API + migration + tests + docs.
- **Production-shaped boundaries:** idempotency, audit history, and role boundaries are introduced before external integrations.
- **No fake completeness:** unavailable integrations (payments, dispatch, tracking) are explicit stubs/blocked paths, not simulated success.

## 2. Milestone Status

| Milestone | Status | Goal | Key deliverables |
|---|---|---|---|
| M0 | Complete | Repo/bootstrap decisions | FastAPI skeleton, env config, Docker, tooling |
| M1 | Complete | Platform foundation | `/health`, `/ready`, Postgres/Redis wiring, Alembic bootstrap, baseline tests |
| M2 | Complete | Identity & access | User model/migration, register/login/me, JWT auth, RBAC deps, auth tests |
| M3 | Complete | Restaurant & order core | Restaurant/menu domain, admin provisioning, idempotent order create, order read, state machine, M3 migrations/tests/docs |
| M4 | Planned | Payments | Payment records, provider integration/webhooks, refunds, outbox |
| M5 | Planned | Dispatch & rider workflow | Rider assignment/offers, pickup/delivery by assigned rider |
| M6 | Planned | Tracking & customer experience | Live tracking, ETA, order timeline/read models |
| M7 | Planned | Hardening & scale | Load tests, rate limits, observability, SLOs, ops runbooks |

## 3. Completed Work

### M1 — Foundation
- FastAPI app factory/config, module router wiring.
- PostgreSQL/Redis settings and readiness checks.
- Docker Compose for postgres/redis/api/worker.
- Alembic baseline.

### M2 — Auth
- `users` schema with unique email, role, active flag.
- Bcrypt password hashing; JWT issue/verify.
- `POST /api/auth/register`, `POST /api/auth/login`, `GET /api/auth/me`.
- DB-backed user resolution and role guards.
- Real PostgreSQL integration tests and migration checks.

### M3 — Restaurants and Orders
- **Schema:** restaurants, menu_items, orders, order_items, order_status_history, order_idempotency_keys; enums and constraints.
- **Provisioning:** explicit admin bootstrap CLI; admin-only restaurant provisioning endpoint.
- **Restaurant/menu APIs:** list/detail/menu list/update/create/update item with ownership and visibility rules.
- **Order create:** idempotency key required, canonical fingerprint, duplicate-item normalization, server-side Decimal pricing, atomic tx + row locks.
- **Order read:** authorized access only; 404 anti-enumeration.
- **State machine:** centralized transitions, payment-confirmed acceptance, cancellation reason/policy, rider transitions blocked.
- **Verification:** unit tests, real PostgreSQL integration/concurrency/migration/query-budget tests, Docker/API smoke, README and docs.

## 4. M4 — Payments (Next)

**Objective:** make payment state trustworthy and auditable.

### Scope
- `payments` table (provider, provider ref, amount, currency, status, idempotency keys, timestamps).
- Internal/verified transition to `payment_status=SUCCEEDED|FAILED`.
- Provider webhook endpoint with signature verification and idempotent processing.
- Refund command/workflow for eligible cancelled paid orders (preserve audit trail; no fake refund).
- Transactional outbox for payment/order side effects.

### Design tasks
- Define payment state machine and reconciliation rules.
- Add provider abstraction interface (fake provider for tests).
- Ensure webhook retries are idempotent and order-state safe.
- Add admin/support-safe payment lookup APIs (no secrets).

### Exit criteria
- Cannot accept unpaid order.
- Duplicate webhook deliveries do not double-apply state.
- Paid cancellation creates/records refund workflow correctly.
- Integration tests cover success/failure/retry/refund races.

## 5. M5 — Dispatch and Rider Workflow

**Objective:** safely move orders through fulfillment with assigned riders.

### Scope
- Rider profile/availability model.
- Dispatch assignment/offers (manual or simple auto-assign first).
- Order fields/links for rider assignment.
- Enable `READY -> PICKED_UP -> DELIVERED` for assigned rider only.
- Idempotent rider accept/decline/pickup/deliver actions.

### Exit criteria
- Only assigned rider can pickup/deliver.
- Double-accept/competing riders cannot claim same order.
- State history records rider actions.
- Dispatch decisions are auditable.

## 6. M6 — Tracking and Read Models

**Objective:** expose reliable delivery progress.

### Scope
- Rider location ping ingestion (bounded rate).
- ETA calculation service (simple distance/time heuristic first).
- Order timeline projection/read model for customer/restaurant/admin.
- Optional websocket/SSE channel (after polling baseline).

### Exit criteria
- Location updates authenticated and authorized.
- Stale/out-of-order pings handled safely.
- Timeline matches status history and assignment events.

## 7. M7 — Production Hardening

### Scope
- Rate limiting (auth, order create, status updates).
- Structured logging, metrics, tracing, alerting.
- Load/perf tests for order-create and status-transition hot paths.
- Keyset pagination for future list endpoints.
- Idempotency-key retention/cleanup policy.
- Backup/restore and migration runbooks.
- Security review: secrets, token TTL/rotation, dependency scanning.

### Target SLOs (initial)
- Availability: 99.9% for core order APIs.
- p95 latency: < 300ms for create/read/status (excluding external payment provider).
- Correctness: zero double-order creation for identical idempotent requests; zero invalid state transitions.

## 8. Cross-Cutting Backlog

- Order list endpoints (`GET /api/orders`, filters by role/status/date, keyset pagination).
- Admin audit endpoints and support tooling.
- Restaurant onboarding workflow and document verification (future).
- Promotions/taxes/tips/coupons and pricing rules engine.
- Notification service (SMS/push/email) via outbox.
- Multi-region/read scaling strategy after correctness baseline.

## 9. Engineering Quality Gates (Every Milestone)

- [ ] Migration added/reviewed; upgrade + downgrade path tested.
- [ ] Unit tests for domain rules.
- [ ] Real PostgreSQL integration tests for critical API flows.
- [ ] Concurrency/race tests for idempotent or stateful operations.
- [ ] OpenAPI/docs updated.
- [ ] Docker compose smoke passes.
- [ ] No secrets committed; `.env` ignored.
- [ ] Conventional commits; no push unless explicitly requested.

## 10. Suggested Next Execution Order

1. **M4.1** Payment domain model + migration + internal status API (trusted).
2. **M4.2** Provider adapter + webhook signature verification + idempotent event handling.
3. **M4.3** Refund workflow for cancelled paid orders.
4. **M4.4** Outbox + worker consumers for side effects.
5. **M5.1** Rider assignment model + admin/dispatch controls.
6. **M5.2** Enable rider pickup/delivery transitions with assignment checks.
7. **M6/M7** Tracking, pagination, rate limits, load tests, observability.
