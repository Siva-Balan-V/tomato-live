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
| M5 | Complete (M5.1 location/availability) | Rider location & availability foundation | Rider provisioning/profile, availability, Redis GEO last-known location and freshness, internal nearby lookup |
| M6 | Complete | Dispatch & order assignment | Paid `READY` trigger, outbox relay and Celery search, expiring offers, rider acceptance, assigned-rider pickup/delivery |
| M7 | Complete | Live customer tracking and ETA | Owner-only SSE snapshots, fresh rider location, ETA, tracking smoke script; production hardening deferred |
| M8 | Implementation complete | AI order support and delay classification | Owner-only support, six factual tools, optional provider and local fallback; 340 Docker tests passed; live model verification pending |
| M9 | Local evaluation verified; final acceptance blocked | Evaluator compatibility and performance | Isolated actor bootstrap, real HTTP workflow, load and recovery evidence, CI. Official evaluator and live provider pending. |
| M10 | Locally verified; external gates pending | Deployment and submission | Single-VPS HTTPS stack, release runbook, submission draft and JWT dependency remediation. No public rollout or release commit. |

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
- **State machine:** centralized transitions, payment-confirmed acceptance, cancellation reason/policy. Rider transitions were deferred until M6.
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
- Transactional outbox and dispatch event publication (introduced in M6).
- Admin/support payment lookup APIs.

## 5. M5 — Rider Location and Availability (Complete, M5.1)

**Objective:** provide trustworthy rider presence/location inputs for dispatch.

### Delivered scope
- `riders` table (1:1 to rider user) with `max_capacity` (1..20), active/available flags, timestamps; Alembic `bee48ccbfa50`.
- Admin provisioning (`POST /api/admin/riders`) and admin rider updates; rider self profile/availability endpoints; ownership/admin authorization.
- `POST /api/riders/{rider_id}/location` with strict lat/lng validation, rider-only ownership, Redis-only atomic Lua update (GEO + last_seen ZSET + location HASH), server-controlled timestamps, older-update protection.
- Freshness rule: eligible only when last_seen age < `RIDER_LOCATION_TTL_SECONDS` (default 60s); missing heartbeat/inactive/unavailable/Redis unavailable excluded (fail closed).
- Internal `find_nearby_eligible_riders` helper: capped `GEOSEARCH` with eligibility/freshness filtering and no assignment or capacity reservation. M6 uses the underlying location store and freshness rule, not this capped helper.
- Simulator `scripts/simulate_riders.py` with diagnostics/JSON summary; Docker/Postgres/Redis integration + unit tests.

### Verification (2026-12-23)
- Full suite: 192 passed, 0 failed, 0 skipped (Dockerized PostgreSQL 16.15 + Redis 7; local Python 3.14 / Docker Python 3.12.16).
- 20 riders / 60s / 5s: 240/240 first-attempt success, p95 40.19ms, p99 72.33ms, max 101.83ms.
- 100 riders / 60s / 5s (concurrency 50, timeout 20s): 1200/1200 first-attempt success, p95 390.72ms, p99 1211.93ms, max 2584.21ms. Initial 100-rider burst at concurrency 100/10s timeout produced 6 initialization ReadTimeouts (diagnostics captured); no silent success.
- Offline recovery: stopped riders excluded after TTL; active riders remained eligible; resumed riders became eligible after fresh ping.

## 6. M6 — Dispatch and Order Assignment

**Objective:** assign paid `READY` orders asynchronously and limit fulfillment to the assigned rider.

### Implemented in the worktree
- Migration `a7f3d91c0b42` adds jobs, offers, assignments, and the transactional outbox. The paid `READY` transition records the job and initial event together, with no inline search or broker publish. The relay publishes due events to Celery and reconciles overdue work.
- The worker searches the complete Redis GEO radius before evaluating bounded candidate batches for fresh location, availability, active rider/account, and remaining capacity. Unsuccessful searches schedule another attempt.
- Riders can list and accept their own offers. Offers expire exactly 30 seconds after creation, do not reserve capacity, and cannot be accepted at or after the deadline. Acceptance atomically assigns the order; pickup and delivery use the existing order status API.
- `ACTIVE` and `PICKED_UP` assignments occupy capacity. Availability changes never release assignments. Admin deactivation requires zero capacity-consuming assignments, and capacity cannot be reduced below their count. Workflow locks follow order → job → offer → assignment → rider → user, skipping absent or unneeded levels.

### Verification
- The built Docker image passed 208 tests without skips. Alembic reported one head, `a7f3d91c0b42`, with no drift. The real Redis/Celery tests covered natural offer expiration and replacement, duplicate delivery, and retry recovery. A separate Compose smoke verified resumption after relay and worker restarts. See [development checkpoint](development-checkpoint.md).

### Out of scope
- Public decline, manual reassignment, route optimization, ETA, and live tracking.

## 7. M7 — Live Order Tracking

### Delivered scope
- Customer-only `GET /api/orders/{order_id}/track` with bearer authentication, initial and changed SSE snapshots, idle heartbeats, and terminal closure. Reconnect reads current state; no event IDs or replay.
- PostgreSQL order/payment/assignment projection, Redis rider freshness, and Haversine ETA before and after pickup. Redis Pub/Sub hints supplement periodic refresh. No new migration.
- [Tracking demo](../README.md#tracking-demo) against a disposable stack with the real worker and relay.

### Verification
- Full Docker image regression: 233 passed, no skips. Live Compose smoke: seven tracking events, including four location updates; delivery produced a terminal event and EOF. See the [development checkpoint](development-checkpoint.md) for timings and limitations.

### Deferred hardening
- Durable tracking timeline, location history, and any additional transport (e.g. WebSockets).
- Rate limiting (auth, order create, status updates, tracking) and stream admission limits.
- Structured logging, metrics, tracing, alerting.
- Load/perf tests for order-create and status-transition hot paths.
- Keyset pagination for future list endpoints.
- Idempotency-key retention/cleanup policy.
- Backup/restore and migration runbooks.
- Security review: secrets, token TTL/rotation, dependency scanning.

### Initial SLO targets (not verified)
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

1. **M9 acceptance gate:** Verify the live provider with a separate application key and explicit authorization to spend before final challenge acceptance. Start M9 only when requested.
2. **Production hardening:** Pagination, rate limits, load tests, and observability.
3. **Payments backlog:** Real provider and refund execution for cancelled paid orders.
