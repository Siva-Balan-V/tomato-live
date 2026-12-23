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
| M4 | Complete | Payments | Payment model, persistent webhook events, raw-body HMAC verification, idempotent processing, cancellation reconciliation |
| M5 | Complete (M5.1 location/availability; dispatch deferred) | Rider location & availability foundation | Rider provisioning/profile, availability, Redis GEO last-known location + freshness, nearby-eligible lookup for M6 dispatch |
| M6 | Planned | Dispatch & order assignment | Offers/assignment, rider accept/decline, pickup/delivery by assigned rider using M5 eligibility |
| M7 | Planned | Tracking & customer experience / hardening | Tracking timeline/ETA, rate limits, observability, load tests, ops runbooks |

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

## 4. M4 — Payments (Complete)

**Objective:** make payment state trustworthy and auditable.

### Delivered scope
- `payments` table: one authoritative payment per order (`order_id` unique), `provider`, `amount` (`Numeric(12,2)`), currency derived from order, existing `payment_status` enum, `provider_event_id`, `paid_at`, `refund_required`, timestamps.
- `payment_webhook_events` table: durable deduplication on `(provider, provider_event_id)`, semantic payload fingerprint, processing status, linked payment, safe outcome detail, timestamps.
- `POST /api/payments/webhook`: exact raw-body HMAC-SHA256 verification with `X-Signature: t=...,v1=...`, timestamp tolerance (default 300s), Decimal amount verification against `orders.total`, atomic payment + order-payment + event commit.
- Idempotent replay, conflicting event-ID rejection, duplicate-confirmation handling, row-level order locking consistent with order transitions/cancellation, rollback-safe retry behavior.
- Cancellation/payment race handling with `refund_required` reconciliation flag (no actual refund execution).
- `scripts/mock_payment_provider.py` simulator and full unit/real-PostgreSQL integration coverage.
- Verification (2026-12-23): full automated suite **165 passed / 0 failed / 0 skipped** in Dockerized API against PostgreSQL 16.15 + Redis 7 (migration `5c52804fecc7`, single head, `alembic check` clean). Dockerized live smoke passed (order create → pre-payment 409 → signed webhook → replay → conflict → single payment → `ACCEPTED` → `READY`). `/health` 200, `/ready` 200 with both deps healthy; `/ready` returned 503 when Redis was stopped. Local `.env` intentionally omits `PAYMENT_WEBHOOK_SECRET` (evaluation secret must be injected via deployment environment).

### Deferred by design
- Real payment provider integration, actual fund transfers and refund execution.
- Transactional outbox and dispatch event publication (introduced with M5 dispatch architecture).
- Admin/support payment lookup APIs.

## 5. M5 — Rider Location and Availability (Complete, M5.1)

**Objective:** provide trustworthy rider presence/location inputs for dispatch.

### Delivered scope
- `riders` table (1:1 to rider user) with `max_capacity` (1..20), active/available flags, timestamps; Alembic `bee48ccbfa50`.
- Admin provisioning (`POST /api/admin/riders`) and admin rider updates; rider self profile/availability endpoints; ownership/admin authorization.
- `POST /api/riders/{rider_id}/location` with strict lat/lng validation, rider-only ownership, Redis-only atomic Lua update (GEO + last_seen ZSET + location HASH), server-controlled timestamps, older-update protection.
- Freshness rule: eligible only when last_seen age < `RIDER_LOCATION_TTL_SECONDS` (default 60s); missing heartbeat/inactive/unavailable/Redis unavailable excluded (fail closed).
- Internal `find_nearby_eligible_riders` for M6: bounded GEOSEARCH, over-fetch + eligibility/freshness filtering, nearest-first deterministic ordering, no assignment/capacity reservation.
- Simulator `scripts/simulate_riders.py` with diagnostics/JSON summary; Docker/Postgres/Redis integration + unit tests.

### Verification (2026-12-23)
- Full suite: 192 passed, 0 failed, 0 skipped (Dockerized PostgreSQL 16.15 + Redis 7; local Python 3.14 / Docker Python 3.12.16).
- 20 riders / 60s / 5s: 240/240 first-attempt success, p95 40.19ms, p99 72.33ms, max 101.83ms.
- 100 riders / 60s / 5s (concurrency 50, timeout 20s): 1200/1200 first-attempt success, p95 390.72ms, p99 1211.93ms, max 2584.21ms. Initial 100-rider burst at concurrency 100/10s timeout produced 6 initialization ReadTimeouts (diagnostics captured); no silent success.
- Offline recovery: stopped riders excluded after TTL; active riders remained eligible; resumed riders became eligible after fresh ping.

### Deferred to M6+
- Dispatch assignment/offers/accept-decline, order-rider binding, pickup/delivery transition enablement, capacity reservation/consumption, route optimization, tracking timeline/websocket.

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
