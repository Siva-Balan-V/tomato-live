# Tomato Live — API Contracts (M3-M5.1)

## 1. Conventions

- Base URL (local): `http://localhost:8000`
- Content type: `application/json` unless noted.
- Authentication: `Authorization: Bearer <JWT>` for protected endpoints.
- Timestamps: ISO-8601 UTC (`datetime`).
- IDs: UUID strings.
- Money: JSON numbers with two-decimal precision (USD). Decimal-safe client parsing recommended.
- Coordinates: JSON numbers; latitude `[-90, 90]`, longitude `[-180, 180]`.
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

Customers see active+available items only. Owner/admin may see unavailable/inactive items.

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
**Required header:** `Idempotency-Key: <8-128 chars, [A-Za-z0-9._:-]+>`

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
  "subtotal": 23.5,
  "delivery_fee": 2.5,
  "total": 26.0,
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

**Authorization:** order customer, owning restaurant owner, or admin. Riders/other users receive `404`.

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

**Errors:** `401`, `403` unauthorized actor, `404` missing order, `409` invalid/stale transition, payment not confirmed, rider assignment required, missing cancellation reason, `422` validation.

## 6. State Machine Contract

| Current | Target | Actor | Additional rule |
|---|---|---|---|
| PLACED | ACCEPTED | Owning restaurant | `payment_status` must be `SUCCEEDED` |
| PLACED | CANCELLED | Customer owner, owning restaurant, admin | reason required |
| ACCEPTED | READY | Owning restaurant | — |
| ACCEPTED | CANCELLED | Owning restaurant, admin | reason required |
| READY | PICKED_UP | Assigned rider only | blocked in M3 public API |
| PICKED_UP | DELIVERED | Assigned rider only | blocked in M3 public API |

Terminal: `DELIVERED`, `CANCELLED`. No transitions out of terminal states.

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
Request: `{"is_available": false}`. Rejects inactive riders (`409`). On unavailable, best-effort Redis geo/heartbeat cleanup is attempted. Errors: `401/403/404/409/422`.

### PATCH `/api/admin/riders/{rider_id}` (admin)
Request may include `is_active`, `is_available`, `max_capacity`. Admin deactivation also deactivates linked user account. Inactive/unavailable profiles are removed from Redis candidate structures best-effort. Errors: `401/403/404/422`.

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
- coordinates validated: lat `[-90,90]`, lng `[-180,180]`, finite numeric.
- Redis is source of truth for latest known location/freshness; no PostgreSQL write on location ping.
- writes are atomic (GEO + last_seen ZSET + rider location hash) via Redis Lua; server timestamp is authoritative.
- out-of-order/older timestamp updates do not overwrite newer stored location.
- Redis unavailable => `503` (`Location service temporarily unavailable`), no success response.

Errors: `401`, `403`, `404`, `422`, `503`.

### Nearby/eligibility lookup (internal M6 contract)
`find_nearby_eligible_riders(lat, lng, radius_km, limit, now)` (service/internal, no public M5 endpoint):
- uses Redis `GEOSEARCH` bounded by configured max radius/candidate count.
- excludes stale riders (`age >= RIDER_LOCATION_TTL_SECONDS`), missing heartbeat, inactive/unavailable rider/user, and Redis-unavailable cases (fails closed).
- returns deterministic nearest-first eligible candidates with `rider_id`, coords, `distance_km`, `last_seen_at`, `max_capacity`.
- does not assign orders, mutate order state, reserve capacity, or create dispatch records (M6).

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

**State integration:** confirming payment sets `orders.payment_status=SUCCEEDED` while leaving `orders.status=PLACED`. Restaurant acceptance then becomes permitted. Paid cancellations set `payments.refund_required=true`; no actual refund is executed.

## 10. Compatibility Notes

- M3/M4 have no public payment status mutation endpoint; `payment_status` is changed only by the verified webhook.
- Rider pickup/delivery endpoints are intentionally unavailable until dispatch assignment (M5).
