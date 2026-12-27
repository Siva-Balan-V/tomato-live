# Tomato Live — API Contracts

## 1. Conventions

- Bases: [public synthetic evaluator](https://tomato-live.sbvdev.tech), local development `http://localhost:8000`, loopback evaluator `http://127.0.0.1:18090`.
- Content type: `application/json` unless noted.
- Authentication: `Authorization: Bearer <JWT>` for protected endpoints.
- Timestamps: ISO-8601 UTC (`datetime`).
- IDs: UUID strings.
- Money: JSON numbers with two-decimal precision (USD). Decimal-safe client parsing recommended.
- Geographic coordinates: JSON numbers; latitude `[-90, 90]`, longitude `[-180, 180]`. Rider location and actor seeding use the narrower Redis GEO latitude range described below.
- Error shape (application/domain errors):

```json
{"detail": "Human-readable error message"}
```

Validation errors (FastAPI/Pydantic) return `422` with `detail` list.

## 2. Authentication

### POST `/api/auth/register`
Creates a **customer** account. Public registration never accepts privileged roles.

**Request**
```json
{
  "full_name": "Customer Name",
  "email": "customer@example.com",
  "password": "SecurePassword123"
}
```

**Response `201`**
```json
{
  "user": {
    "id": "uuid",
    "full_name": "Customer Name",
    "email": "customer@example.com",
    "role": "customer",
    "is_active": true,
    "created_at": "2026-12-22T12:00:00Z",
    "updated_at": "2026-12-22T12:00:00Z"
  }
}
```

**Errors:** `409` email exists, `422` validation.

### POST `/api/auth/login`
**Request**
```json
{"email": "customer@example.com", "password": "SecurePassword123"}
```
**Response `200`**
```json
{"access_token": "<jwt>", "token_type": "bearer"}
```
**Errors:** `401` invalid credentials, `422` validation.

### GET `/api/auth/me`
**Auth:** Bearer token.

**Response `200`**: same envelope as register (`{"user": {...}}`).

**Errors:** `401` missing/invalid/expired token or inactive user.

## 3. Admin / Restaurant Provisioning

### POST `/api/admin/restaurants`
Creates a restaurant owner (role `restaurant`) and restaurant profile atomically.

**Auth:** Bearer token, role `admin`.

**Request**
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

**Response `201`**
```json
{
  "id": "uuid",
  "name": "Tasty Kitchen",
  "description": "Fresh food",
  "address": "12 Main Street",
  "latitude": 11.0168,
  "longitude": 76.9558,
  "is_active": true,
  "is_open": true,
  "created_at": "2026-12-22T12:00:00Z",
  "updated_at": "2026-12-22T12:00:00Z"
}
```

**Errors:** `401`, `403` non-admin, `409` duplicate email/owner restaurant, `422`.

## 4. Restaurants and Menu

All endpoints require Bearer auth.

### GET `/api/restaurants`
**Query params:** `limit` (1-100, default 20), `offset` (>=0), `include_inactive` (bool, admin only).

**Response `200`**
```json
{"items": [/* RestaurantPublic */], "total": 1, "limit": 20, "offset": 0}
```

Non-admins always receive active restaurants only; `include_inactive=true` by non-admin returns `403`.

### GET `/api/restaurants/{restaurant_id}`
**Response `200`:** `RestaurantPublic`.

**Errors:** `401`, `404` not found or not visible.

### GET `/api/restaurants/{restaurant_id}/menu`
**Query params:** `limit` (1-100, default 50), `offset` (>=0).

**Response `200`**
```json
{"items": [/* MenuItemPublic */], "total": 1, "limit": 50, "offset": 0}
```

Customers see active and available items only. Owner/admin can also see unavailable active items; inactive items are excluded from menu lists for every role.

### PATCH `/api/restaurants/{restaurant_id}`
**Auth:** owning restaurant owner or admin.

**Request** (any subset; extra fields forbidden)
```json
{
  "name": "New Name",
  "description": "Updated",
  "address": "New address",
  "latitude": 11.0,
  "longitude": 77.0,
  "is_open": false,
  "is_active": false
}
```

`is_active` may be changed by admin only; owner attempt returns `403`.

**Response `200`:** `RestaurantPublic`. **Errors:** `401`, `403`, `404`, `422`.

### POST `/api/restaurants/{restaurant_id}/menu`
**Auth:** owning restaurant owner or admin.

**Request**
```json
{
  "name": "Paneer Bowl",
  "description": "Vegetarian",
  "price": 12.50,
  "is_available": true
}
```

**Response `201`**
```json
{
  "id": "uuid",
  "restaurant_id": "uuid",
  "name": "Paneer Bowl",
  "description": "Vegetarian",
  "price": 12.5,
  "is_available": true,
  "is_active": true,
  "created_at": "2026-12-22T12:00:00Z",
  "updated_at": "2026-12-22T12:00:00Z"
}
```

**Errors:** `401`, `403`, `404`, `422`.

### PATCH `/api/restaurants/{restaurant_id}/menu/{item_id}`
**Auth:** owning restaurant owner or admin.

**Request** (any subset)
```json
{"name": "Paneer Bowl Deluxe", "price": 13.0, "is_available": false, "is_active": true}
```
**Response `200`:** `MenuItemPublic`. **Errors:** `401`, `403`, `404`, `422`.

## 5. Orders

### POST `/api/orders`
Creates an order idempotently.

**Auth:** Bearer token, role `customer`.  
**Required header:** `Idempotency-Key: <1-128 chars, [A-Za-z0-9._:-]+>`

**Request**
```json
{
  "restaurant_id": "uuid",
  "items": [
    {"menu_item_id": "uuid", "quantity": 2},
    {"menu_item_id": "uuid", "quantity": 1}
  ],
  "delivery_address": "221B Baker Street",
  "delivery_latitude": 11.0168,
  "delivery_longitude": 76.9558
}
```

Rules:
- 1–50 item lines; quantity 1–20 per line.
- Duplicate `menu_item_id` values are normalized to one line (summed quantity); combined quantity > 20 returns `422`.
- Client must not send `status`, `payment_status`, `customer_id`, prices, or totals.

**Response `201`** (`OrderResponse`)
```json
{
  "id": "uuid",
  "customer_id": "uuid",
  "restaurant_id": "uuid",
  "status": "PLACED",
  "payment_status": "PENDING",
  "subtotal": 25.0,
  "delivery_fee": 2.5,
  "total": 27.5,
  "currency": "USD",
  "delivery_address": "221B Baker Street",
  "delivery_latitude": 11.0168,
  "delivery_longitude": 76.9558,
  "cancellation_reason": null,
  "cancelled_at": null,
  "accepted_at": null,
  "ready_at": null,
  "picked_up_at": null,
  "delivered_at": null,
  "created_at": "2026-12-22T12:00:00Z",
  "updated_at": "2026-12-22T12:00:00Z",
  "items": [
    {
      "id": "uuid",
      "menu_item_id": "uuid",
      "item_name": "Paneer Bowl",
      "unit_price": 12.5,
      "quantity": 2,
      "line_total": 25.0
    }
  ],
  "status_history": [
    {
      "id": "uuid",
      "previous_status": null,
      "new_status": "PLACED",
      "changed_by_user_id": "uuid",
      "reason": null,
      "created_at": "2026-12-22T12:00:00Z"
    }
  ]
}
```

**Idempotency behavior**
- Same customer + same key + equivalent payload => replay original `201` snapshot (same order ID).
- Same customer + same key + different payload => `409`.
- Different customers may reuse the same key value.

**Errors:** `401`, `403` non-customer, `404` restaurant/item missing, `409` closed/inactive restaurant, unavailable/cross-restaurant item, idempotency conflict, `422` invalid payload/header.

### GET `/api/orders/{order_id}`
**Auth:** Bearer token.

**Authorization:** order customer, owning restaurant owner, admin, or a rider with their own `ACTIVE`, `PICKED_UP`, or `COMPLETED` assignment for this order. An offer alone does not grant access. Other users receive `404`.

**Response `200`:** `OrderResponse`.

**Errors:** `401`, `404`.

### POST `/api/orders/{order_id}/status`
**Auth:** Bearer token.

**Request (accept/ready)**
```json
{"status": "ACCEPTED"}
```

**Request (cancel)**
```json
{"status": "CANCELLED", "reason": "Customer requested cancellation"}
```

`reason` is required and non-empty for cancellations. Extra fields forbidden.

**Response `200`:** updated `OrderResponse` including appended `status_history`.

**Errors:** `401`, `403` unauthorized actor (including a rider without the required assignment), `404` missing order for non-rider callers, `409` invalid/stale transition or payment not confirmed, `422` validation (including missing or blank cancellation reason). Rider callers also receive `403` for a missing order.

## 6. State Machine Contract

| Current | Target | Actor | Additional rule |
|---|---|---|---|
| PLACED | ACCEPTED | Owning restaurant | `payment_status` must be `SUCCEEDED` |
| PLACED | CANCELLED | Customer owner, owning restaurant, admin | reason required |
| ACCEPTED | READY | Owning restaurant | Payment must be `SUCCEEDED`; records dispatch job and outbox event atomically |
| ACCEPTED | CANCELLED | Owning restaurant, admin | reason required |
| READY | PICKED_UP | Assigned rider only | `ACTIVE` assignment becomes `PICKED_UP` |
| PICKED_UP | DELIVERED | Assigned rider only | `PICKED_UP` assignment becomes `COMPLETED`; frees capacity |

Terminal: `DELIVERED`, `CANCELLED`. No transitions out of terminal states. There is no `READY → CANCELLED` or post-pickup cancellation. Assignment transitions and order status/history changes commit together. The rider and linked account must remain active, but the rider need not be available for new work to finish an existing assignment.

## 7. Enums

**OrderStatus:** `PLACED`, `ACCEPTED`, `READY`, `PICKED_UP`, `DELIVERED`, `CANCELLED`  
**PaymentStatus:** `PENDING`, `SUCCEEDED`, `FAILED`  
**UserRole:** `customer`, `restaurant`, `rider`, `admin`

## 8. Headers and Security Notes

- `Authorization: Bearer <token>` on all protected routes.
- `Idempotency-Key` required only for `POST /api/orders`.
- Do not log or return passwords, JWT secrets, or full auth tokens.
- Public/admin provisioning responses never include password hashes or owner credentials.
- Order read uses `404` for unauthorized access to prevent resource enumeration.

## 9. Rider APIs (M5.1)

All rider endpoints require bearer auth. Rider identity for location/provisioning is the `rider.id` (rider profile UUID), not `user_id`.

### POST `/api/admin/riders` (admin)
Creates rider user (role `rider`) + rider profile transactionally.

Request:
```json
{"full_name":"Rider Name","email":"rider@example.com","password":"SecurePassword123","max_capacity":2}
```
Response `201`: `{"rider": {"id","user_id","full_name","email","max_capacity","is_active","is_available","created_at","updated_at"}}`.

Errors: `401`, `403` non-admin, `409` duplicate email, `422` validation (capacity 1..20).

### GET `/api/riders/me` (rider)
Returns own rider profile. Errors: `401/403/404`.

### GET `/api/riders/{rider_id}` (owner rider or admin)
Returns rider profile. Errors: `401`, `403` wrong rider, `404` missing.

### PATCH `/api/riders/{rider_id}/availability` (owner rider)
Request: `{"is_available": false}`. Rejects inactive riders (`409`). On unavailable, best-effort Redis geo/heartbeat cleanup is attempted. Availability affects new work only and never releases an assignment. Errors: `401/403/404/409/422`.

### PATCH `/api/admin/riders/{rider_id}` (admin)
Request may include `is_active`, `is_available`, `max_capacity`. Deactivation also deactivates the linked user account and is allowed only when there are no `ACTIVE` or `PICKED_UP` assignments. Deactivation with such assignments, or reducing `max_capacity` below their count, returns `409`. Setting `is_available: false` does not release assignments. Inactive/unavailable profiles are removed from Redis candidate structures best-effort. Errors: `401/403/404/409/422`.

### POST `/api/riders/{rider_id}/location` (owner rider)
Request:
```json
{"lat": 11.0168, "lng": 76.9558}
```
Response `200`:
```json
{"status":"updated","rider_id":"uuid","last_seen_at":"2026-12-23T10:00:00Z"}
```
Rules:
- only the authenticated rider who owns `rider_id` may update it; admin/customer/restaurant/other rider get `403`.
- coordinates validated for Redis GEO: latitude `[-85.05112878, 85.05112878]`, longitude `[-180, 180]`, finite JSON numbers.
- Redis is source of truth for latest known location/freshness; no PostgreSQL write on location ping.
- writes are atomic (GEO + last_seen ZSET + rider location hash) via Redis Lua; server timestamp is authoritative.
- out-of-order/older timestamp updates do not overwrite newer stored location.
- Redis unavailable => `503` (`Location service temporarily unavailable`), no success response.

Errors: `401`, `403`, `404`, `422`, `503`.

### Nearby/eligibility lookup (internal M5.1 helper)
`find_nearby_eligible_riders(lat, lng, radius_km, limit, now)` (service/internal, no public M5 endpoint):
- uses Redis `GEOSEARCH` bounded by configured max radius/candidate count.
- excludes stale riders (`age >= RIDER_LOCATION_TTL_SECONDS`), missing heartbeat, inactive/unavailable rider/user, and Redis-unavailable cases (fails closed).
- returns deterministic nearest-first eligible candidates with `rider_id`, coords, `distance_km`, `last_seen_at`, `max_capacity`.
- does not check occupied capacity, assign orders, mutate order state, reserve capacity, or create dispatch records. M6 dispatch uses the location store directly: complete-radius `GEOSEARCH`, then bounded candidate batches for freshness, eligibility, and capacity checks.

## 10. Payment Webhook (M4)

### POST `/api/payments/webhook`
Provider-to-API endpoint. **No JWT required**; authentication is the verified HMAC signature.

**Required header**
```http
X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 signature>
```
Signature is `HMAC-SHA256(PAYMENT_WEBHOOK_SECRET, "<t>.<raw body bytes>")` (hex lowercase/uppercase accepted; constant-time comparison). The timestamp must be within `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` (default `300`) of server time. The exact raw HTTP body bytes received must be signed; reserialized JSON will fail verification. Maximum body size: `65536` bytes.

**Request payload (exact challenge format)**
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
- `id`: `1-128` chars matching `^[A-Za-z0-9._:-]+$`.
- `type`: only `payment.succeeded` is supported; any other type is rejected with `422`.
- `data.order_id`: valid UUID.
- `data.amount`: positive decimal in **currency units** (e.g. `25.50` USD), at most two decimal places, finite. Numeric JSON values are parsed directly to `Decimal` (no float rounding). Decimal strings are additionally accepted for compatibility.
- Extra fields are forbidden; no client-provided currency or payment status is trusted. Currency is derived from `orders.currency`.

**Responses (`200`)**
```json
{"status": "processed"}
```
- `processed`: first authoritative confirmation for this order.
- `already_processed`: fresh signed retry of the same `(provider, provider_event_id)` with equivalent verified payload.
- `duplicate_confirmation`: authenticated distinct event ID for an already paid order; no new payment, no order lifecycle change.

**Errors**
| Status | Condition |
|---:|---|
| 401 | Missing, malformed, invalid, expired or future-out-of-tolerance signature |
| 404 | Authenticated event references an unknown order |
| 409 | Amount mismatch with `orders.total`, or same event ID reused with different payload |
| 413 | Body exceeds `65536` bytes |
| 422 | Malformed JSON, invalid/missing fields, invalid precision, unsupported event type |
| 503 | `PAYMENT_WEBHOOK_SECRET` missing or retryable transaction failure |

**Amount verification:** `data.amount` must exactly equal the authoritative `orders.total` (`Numeric(12,2)` Decimal). `25.5` and `25.50` are equivalent; `25.49`, `25.51`, `0`, `-25.50`, `25.501` are rejected. No cents/minor-unit conversion.

**Idempotency:** `payment_webhook_events` has a unique constraint on `(provider, provider_event_id)` and stores a semantic SHA-256 fingerprint of `(event_type, order_id, normalized amount)`. Fresh signature timestamps do not affect fingerprint equality. Rejected events roll back completely and remain retryable.

**State integration:** confirming payment sets `orders.payment_status=SUCCEEDED` without changing `orders.status` or starting dispatch. Restaurant acceptance then becomes permitted for a `PLACED` order. Paid cancellations set `payments.refund_required=true`; no actual refund is executed.

## 11. Dispatch APIs (M6)

Dispatch starts asynchronously when the owning restaurant moves a paid order to `READY`. The status request records the dispatch job and outbox event, but does not search for riders or publish to Celery inline. An offer lasts exactly 30 seconds from `offered_at` and is no longer valid at `expires_at`, even if the expiry worker has not run. An offer does not reserve capacity.

### GET `/api/riders/{rider_id}/offers`

**Auth:** Bearer token for the rider who owns this profile. `rider_id` is the profile UUID, not the user UUID.

**Response `200`:** `{"offers": [...]}`. Each offer contains `offer_id`, `order_id`, `status` (`PENDING`), `offered_at`, `expires_at`, `restaurant_id`, and `pickup` (`{"lat": <number>, "lng": <number>}`). Lists only unexpired pending offers for paid `READY` orders, ordered by `expires_at` then offer ID. Returns `{"offers": []}` if none match or the rider profile is inactive/unavailable.

**Errors:** `401` invalid/missing authentication, `403` wrong role/profile owner, `404` unknown rider profile, `422` invalid UUID.

### POST `/api/riders/{rider_id}/offers/{offer_id}/accept`

**Auth:** Bearer token for the rider who owns this profile. No request body is required.

**Response `200`:** `{"status": "accepted", "assignment": {...}}`. Assignment fields are `id`, `order_id`, `rider_id`, `offer_id`, `status`, `assigned_at`, `picked_up_at`, and `completed_at`. First acceptance creates an `ACTIVE` assignment with null pickup/completion timestamps. Repeating acceptance of the same successfully accepted offer returns the existing assignment in its current state. Acceptance does not change the order's `READY` status.

**Errors:** `401` invalid/missing authentication, `403` wrong role/profile owner, `404` unknown rider profile or offer not addressed to that rider, `409` offer no longer acceptable (including expiry, order not eligible, existing assignment, or rider unavailable/at capacity), `422` invalid UUID.

M6 provides no public decline or reassignment endpoint. The assigned rider uses `POST /api/orders/{order_id}/status` for pickup and delivery.

## 12. Live Order Tracking (M7)

### GET `/api/orders/{order_id}/track`

Use `Authorization: Bearer <access_token>` for the active customer who owns the order. No query-string token is supported. For a browser client, use a streaming client that can set the header (native `EventSource` cannot set it). No request body is needed. See the [curl example](../README.md#live-order-tracking-m7).

**Response `200`:** `text/event-stream`, with `Cache-Control: no-store, no-transform` and `X-Accel-Buffering: no`. The initial snapshot and subsequent changed snapshots use `event: tracking`, a single `data:` line containing the full JSON object, and a blank line after each event. Example initial snapshot of an unpaid, unassigned order:

```text
event: tracking
data: {"order_id":"018f1a62-20ea-7f89-b0af-a43f30e5812d","status":"PLACED","payment_status":"PENDING","rider_id":null,"assignment_status":null,"lat":null,"lng":null,"eta_seconds":null,"rider_online":null,"location_state":"unassigned","updated_at":"2026-12-23T10:00:00Z"}

```

`status` is the order lifecycle status, separate from `payment_status`. `rider_id` is the assigned rider's profile UUID, not the user UUID. `updated_at` is the latest relevant source timestamp (including the ping timestamp for `live` or `stale`), not the time the server sent the frame. Fields shown as `null` remain present in JSON.

| `location_state` | `rider_id` / `assignment_status` | `lat` / `lng` | `rider_online` | `eta_seconds` |
|---|---|---|---|---|
| `unassigned` | `null` / `null` (a pending offer is not an assignment) | `null` / `null` | `null` | `null` |
| `missing` | Current rider / `ACTIVE` or `PICKED_UP` | `null` / `null` | `false` | `null` |
| `stale` | Current rider / `ACTIVE` or `PICKED_UP` | `null` / `null` | `false` | `null` |
| `unavailable` | Current rider / `ACTIVE` or `PICKED_UP` | `null` / `null` | `null` | `null` |
| `live` | Current rider / `ACTIVE` or `PICKED_UP` | JSON numbers | `true` | Integer estimate, or `null` if a required input is absent |
| `terminal` | `DELIVERED`: rider / `COMPLETED` if present; `CANCELLED`: `null` / `null` | `null` / `null` | `null` | `0` for `DELIVERED`; `null` for `CANCELLED` |

`missing` means there is no usable location record; `stale` means its age is at or beyond the freshness TTL (default 60 seconds); `unavailable` means the location store could not be read. A Redis read failure does not itself fail the stream. Rider coordinates are sent only when `live`; pickup and delivery coordinates, addresses, contact details, and location history are not in the event JSON. `rider_online` reflects location freshness, not availability for new offers. See [ETA and refresh behavior](architecture.md#83-live-order-tracking-m7).

**Errors before streaming:**

| HTTP status | JSON response |
|---|---|
| `401` | `{"detail":"Not authenticated"}` without bearer credentials; `{"detail":"Invalid or expired token"}` for an invalid or expired token; `{"detail":"Active account required"}` for a missing or inactive account |
| `403` | `{"detail":"Only customers may track orders"}` for an active non-customer (including admins) |
| `404` | `{"detail":"Order not found"}` for both unknown orders and orders owned by someone else |
| `422` | FastAPI validation response with a `detail` list for an invalid order UUID |
| `503` | `{"detail":"Tracking state temporarily unavailable"}` if the initial PostgreSQL read fails |

**After streaming starts:** A PostgreSQL read failure emits the following event while the token is valid, then closes the stream. The HTTP status remains `200`.

```text
event: tracking_error
data: {"code":"state_unavailable"}

```

When the JWT expires or a refresh finds the caller no longer authorized, the stream closes without an error event. `DELIVERED` and `CANCELLED` send the final snapshot and close; an already-terminal order sends one snapshot and closes. Do not reconnect after receiving a terminal snapshot.

During idle periods the server sends `: heartbeat` comments (default 15 seconds). Snapshots have no SSE `id:`; `Last-Event-ID` is not used. On interruption, reconnect with a valid bearer token for a newly read snapshot, not replay. Intermediate states or pings can be coalesced or missed, so treat the stream as current state, not a complete history.

## 13. Order Support (M8)

### POST `/api/support/ask`

Use the active order owner's bearer token. The body accepts only `order_id` (UUID) and `question` (1 to 1,000 characters after trimming). There is no conversation state.

```json
{"order_id":"018f1a62-20ea-7f89-b0af-a43f30e5812d","question":"What is my order status?"}
```

Example response for a newly placed order when the provider is disabled:

```json
{
  "order_id":"018f1a62-20ea-7f89-b0af-a43f30e5812d",
  "answer":"Your order was placed and has not been accepted yet.",
  "source":"fallback",
  "tools_used":["get_order_status"],
  "facts":{"get_order_status":{"status":"PLACED","picked_up_at":null,"delivered_at":null,"cancelled_at":null}}
}
```

The `facts` keys match `tools_used`. Supported sections cover order status and lifecycle times, recent timeline transitions, assignment and latest offer, location freshness and estimated remaining seconds, payment and refund review, and delay classification with evidence and threshold details. Offers are not assignments. `PAST_DEADLINE` means a stored pending offer passed its deadline but has not yet been recorded as `EXPIRED`. ETA can be `null`; it is an estimate, not a delivery promise. Refund review does not confirm a refund. No rider coordinates, contact details, or private timeline text are returned.

`source` is `llm_tool_calling` only when the provider selected validated sections via tools; factual text is rendered by the server in either mode. Unsupported questions return `200` with a scope reminder, `source: fallback`, and empty tools and facts. Provider failures fall back to local facts without failing the request.

Errors: `401` for invalid authentication, `403` for an authenticated non-customer, identical `404` for another customer's order or a missing order, `422` for invalid input, and `503` if backend facts cannot be read or the request deadline is exhausted.

## 14. Evaluation Actors (M9)

### POST `/api/eval/actors`

`404` by default. With `ENABLE_EVAL_ACTORS=true` on an isolated evaluation stack, no bearer or extra secret is required. Counts are bounded individually to 0–100, and `rider_capacity` is 1–20. `near` must be within Redis GEO coordinate bounds. Batches are atomic and unique.

```json
{"riders":10,"restaurants":2,"customers":5,"near":{"lat":11.0168,"lng":76.9558},"rider_capacity":2}
```

The response uses `Cache-Control: no-store`. Shape (one illustrative entry per array):

```json
{
  "riders":[{"id":"uuid","token":"jwt","capacity":2}],
  "restaurants":[{"id":"uuid","token":"jwt"}],
  "customers":[{"id":"uuid","token":"jwt"}]
}
```

IDs are the rider profile, restaurant profile, and customer user IDs respectively. Pass `token` as a bearer credential. Discover seeded items at `GET /api/restaurants/{id}/menu`. Restaurants are open and riders start available; use the rider token to send location pings before expecting dispatch offers. See the [isolated evaluator workflow](../README.md#isolated-evaluation-m9).
