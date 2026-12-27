# Tomato Live — Reconstructed Specification (Historical)

This is the earlier internal reconstruction, not the challenge authority. See the [official problem statement](challenge-specification.md). Milestone numbers in these notes are internal.

## 1. Purpose

Tomato Live is a backend engineering challenge for building a production-oriented food-delivery platform as a modular monolith. The goal is to deliver correct, secure, testable domain behavior incrementally: first platform foundations, then identity and authorization, then restaurant/order workflows, and later payments, dispatch, tracking, and operational hardening.

This document is the reconstructed product/engineering specification aligned to the implemented repository state (M1–M3 complete). The original challenge brief was not present in the repository; requirements below reflect the current milestone scope and verified behavior.

## 2. Product Scope

### In scope (M1–M3)
- API service health and dependency readiness.
- PostgreSQL-backed persistence with Alembic migrations.
- User registration/login and JWT-based authentication.
- Role-based authorization (`customer`, `restaurant`, `rider`, `admin`).
- Admin-controlled restaurant provisioning and owner-scoped restaurant/menu management.
- Customer order creation with server-side pricing and idempotency.
- Order retrieval with strict ownership/visibility rules.
- Order lifecycle state machine with audit history.

### Out of scope (future milestones)
- Real payment provider integration, webhooks, refunds, and settlement.
- Rider assignment/dispatch, offer acceptance, ETA calculation, and live location tracking.
- Customer/admin order listing/search APIs.
- Notifications, chat/support workflows, promotions, surge pricing, taxes/tips/coupons.
- Multi-restaurant carts, split payments, or partial fulfillment.

## 3. Domain Actors

| Actor | Description |
|---|---|
| Customer | Registers publicly, browses active restaurants/menus, places and views own orders, may cancel own `PLACED` order. |
| Restaurant owner | Provisioned by admin, manages own restaurant/menu, accepts paid orders, marks accepted orders ready, may cancel `PLACED`/`ACCEPTED` orders. |
| Rider | Authenticated role exists; no arbitrary order access or public status transitions until dispatch assignment is implemented (M4/M5). |
| Admin | Bootstrapped explicitly via CLI, provisions restaurant accounts, can view/deactivate restaurants and view/cancel eligible orders; cannot bypass payment/state rules. |

## 4. Milestones

### M1 — Platform Foundation (complete)
**Requirements**
- FastAPI application scaffold with modular package layout.
- PostgreSQL and Redis configuration via environment variables.
- SQLAlchemy session/engine setup and Alembic migration bootstrap.
- `GET /health` liveness endpoint.
- `GET /ready` dependency readiness endpoint (PostgreSQL + Redis).
- Docker Compose for local infra and app services.
- Baseline automated tests.

**Acceptance criteria**
- App starts locally and in Docker.
- Health/ready endpoints return expected status codes.
- Alembic can upgrade to head on a clean database.

### M2 — Authentication & Authorization (complete)
**Requirements**
- `users` table with UUID PK, email uniqueness, password hash, role, active flag, timestamps.
- Public customer registration (`POST /api/auth/register`) with password hashing.
- Login (`POST /api/auth/login`) issuing JWT access token.
- Authenticated profile endpoint (`GET /api/auth/me`).
- DB-backed current-user resolution; inactive users denied.
- Role-based authorization dependencies.
- Unit and real PostgreSQL integration tests.

**Acceptance criteria**
- Duplicate registration returns conflict.
- Invalid credentials return unauthorized.
- Missing/invalid/expired token returns unauthorized.
- Role checks use current DB role, not only token claims.
- Public registration cannot create privileged roles.

### M3 — Restaurants, Menus, Orders (complete)
**Requirements**
- Restaurant/menu domain with owner ownership and admin-controlled provisioning.
- Admin bootstrap CLI (no startup auto-admin, no hardcoded credentials).
- Restaurant/menu CRUD/read APIs with strict authorization and bounded pagination.
- Order domain: order, order items, status history, idempotency key records.
- Idempotent order creation (`POST /api/orders`) requiring `Idempotency-Key`.
- Order retrieval (`GET /api/orders/{order_id}`) with anti-enumeration behavior.
- Order status transition API (`POST /api/orders/{order_id}/status`) with centralized state machine.
- Atomic transactions, row locking, and concurrency-safe behavior.
- Alembic migration for M3 schema.
- Unit, integration, migration, concurrency, and query-budget tests.

**Acceptance criteria**
- Same idempotency key + same payload replays same order response.
- Same idempotency key + different payload returns conflict and does not mutate original order.
- Concurrent identical order requests create exactly one order.
- Invalid/stale/unauthorized state transitions are rejected with correct HTTP semantics.
- Paid cancellation preserves `payment_status=SUCCEEDED`.
- Rider public transitions are blocked until assignment model exists.
- Full test suite passes; Docker/API smoke flow passes.

### M4 — Payments (planned)
- Payment intent/confirmation model, verified provider webhook handling.
- Payment status transitions (`PENDING` → `SUCCEEDED`/`FAILED`) with auditability.
- Refund workflow for eligible paid cancellations.
- Transactional outbox for payment side effects.

### M5 — Dispatch & Delivery (planned)
- Rider availability, assignment/offers, acceptance.
- Assigned-rider-only pickup/delivery transitions.
- Dispatch idempotency and conflict handling.

### M6 — Tracking & Operations (planned)
- Rider location pings, ETA, order timeline projections.
- Observability, rate limits, operational dashboards, load testing.

## 5. Functional Requirements (M3 Detail)

### 5.1 Restaurant provisioning
- Only admins can provision restaurants.
- Provisioning creates/validates owner account with role `restaurant` and creates restaurant profile atomically.
- Owner may own at most one restaurant.
- Public restaurant response must not expose owner credentials or sensitive internal fields.

### 5.2 Restaurant/menu management
- Public/authenticated users can list active restaurants and active/available menu items.
- Owners/admins can view their inactive/unavailable resources as permitted.
- Owners can update only their own restaurant/menu.
- Only admins may set restaurant `is_active`.
- Prices must be positive; coordinates must be valid latitude/longitude.

### 5.3 Order creation
- Only active customers can create orders.
- Request requires `Idempotency-Key` header.
- Server validates restaurant is active/open, menu items exist, belong to restaurant, and are active/available.
- Quantities: 1–20 per line; 1–50 lines per order.
- Duplicate menu-item IDs are normalized into one line with summed quantity; combined quantity > 20 is rejected.
- Server computes subtotal/total using Decimal arithmetic; client cannot submit prices/totals/status/payment fields.
- Order is created as `PLACED` with `payment_status=PENDING` and initial status-history row.

### 5.4 Order retrieval
- Customer can read own orders.
- Restaurant owner can read orders for own restaurant.
- Admin can read all orders.
- Rider cannot read arbitrary orders until dispatch assignment exists.
- Unauthorized reads return `404` to avoid order ID enumeration.

### 5.5 Order status transitions
Allowed transitions:
- `PLACED -> ACCEPTED` (owning restaurant only, requires `payment_status=SUCCEEDED`)
- `PLACED -> CANCELLED` (customer owner / restaurant owner / admin, reason required)
- `ACCEPTED -> READY` (owning restaurant only)
- `ACCEPTED -> CANCELLED` (restaurant owner / admin, reason required)
- `READY -> PICKED_UP` (assigned rider only; blocked in M3 public API)
- `PICKED_UP -> DELIVERED` (assigned rider only; blocked in M3 public API)

Rules:
- Terminal states: `DELIVERED`, `CANCELLED`.
- Repeated same-state transition returns conflict and creates no history row.
- Invalid/stale transition returns conflict.
- Unauthorized mutation returns forbidden.
- Cancellation does not change a successful payment to refunded.

## 6. Non-Functional Requirements

### Security
- Passwords hashed with bcrypt; never logged or returned.
- JWT secret from environment; no hardcoded secrets.
- Strict request schemas (`extra=forbid`) for state-changing endpoints.
- Least-privilege authorization and anti-enumeration for order reads.

### Data integrity
- PostgreSQL is source of truth for order/payment state.
- Foreign keys use `RESTRICT` for historical integrity.
- Check constraints enforce coordinate ranges, positive prices/quantities, and total consistency.
- Enum/status values are constrained at DB and application layers.

### Consistency & concurrency
- Order creation and status transitions run in DB transactions.
- Row locks (`SELECT ... FOR UPDATE`) protect critical order/restaurant/menu rows.
- Idempotency enforced by DB unique constraint + fingerprint.
- No Python in-memory locks for correctness.

### Performance (design target)
- Design target: support growth toward 50,000 orders/day with safe headroom.
- M3 evidence: indexed lookup paths, bounded list endpoints, no N+1 on order detail, short transactions.
- No load-test claim is made in M3; production load simulation is future work.

### Reliability / operability
- Deterministic migration path (`alembic upgrade head`).
- Dockerized local stack.
- Real PostgreSQL integration tests for critical flows.

## 7. API Error Semantics

| Status | Meaning |
|---|---:|
| 200/201 | Successful read/create/update |
| 401 | Missing/invalid/expired authentication |
| 403 | Authenticated but not authorized for action |
| 404 | Resource not found or intentionally hidden (order read anti-enumeration) |
| 409 | Business conflict (duplicate/idempotency conflict/invalid state/closed restaurant/unavailable item) |
| 422 | Request validation failure (schema, field constraints, missing/invalid idempotency header) |
| 503 | Dependency not ready (`/ready`) |

## 8. Acceptance & Verification

Minimum verification for M3:
- `pytest -q` passes.
- `alembic heads` shows single head; `alembic check` reports no drift.
- Docker stack healthy; `/health`, `/ready`, `/docs`, `/openapi.json` return 200.
- Manual smoke: admin bootstrap → provision restaurant → create menu → create order → replay idempotent request → conflict on different payload → unauthorized/invalid transitions rejected.

## 9. Risks and Open Questions

- Payment confirmation is external to M3; accepting orders requires payment status to be set by trusted internal flow/tests until M4.
- Rider assignment model is required before exposing pickup/delivery transitions.
- Money is serialized as JSON numbers for API ergonomics; clients handling currency should use decimal-safe parsing.
- No rate limiting/auth throttling yet; required before production exposure.
