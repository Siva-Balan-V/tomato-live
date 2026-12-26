# Payments and live tracking

These Bruno requests cover task 8 (`08 - Payments`) and task 10 (`11 - Live Tracking`). Use a disposable local or explicitly authorized isolated test stack and synthetic actors. Do not run the payment confirmation against a real order.

## Prerequisites and handoff

- Select the parent collection environment with `baseUrl` (origin only, no `/api` or trailing slash). Set its secret-marked `paymentWebhookSecret` privately to the same effective value as the API's `PAYMENT_WEBHOOK_SECRET`. Do not commit, log, or export its value. The server returns `503` if that secret is not configured; authorization negatives assume a configured server.
- In the same Bruno session or runner, use the upstream `customerToken`, `customerId`, `restaurantId`, `menuItemId`, `deliveryLat`, and `deliveryLng` to create a fresh order in `07 - Orders`. `Create Order` sends `Idempotency-Key` from `idempotencyKey`, `restaurant_id`, `items[].menu_item_id` and `quantity`, `delivery_address`, `delivery_latitude`, and `delivery_longitude`. The response has top-level `id`, `total`, `status`, and `payment_status`; it is not wrapped in `order`. The Orders request captures `id` as `orderId` and `total` as `orderTotal`. Payments uses `orderId` and re-reads the authoritative total from that order, not from the menu item price or a manually entered amount.
- Keep the runtime variables in memory. `Read Order for Payment` stores a snapshot for the current `orderId` (`paymentOrder`) and generates a new runtime `paymentEventId` on each successful lookup. A failed lookup clears the previous snapshot. Do not run the lookup again between confirmation and replay. For a retry after changing orders, start with a fresh lookup; for a retry of the same event, keep the same runtime state.
- Use the owning `customerToken` for the stream. The finite authorization probes also use an active `adminToken` and `otherCustomerToken` from a distinct active customer (the same variable used in `07 - Orders`; `Provision Other Actors` can populate it on an eval-enabled stack).

## Task 8: payment confirmation

Start with a fresh order in `PLACED` / `PENDING`. Optionally run `Reject Unpaid Order Acceptance` from `07 - Orders` first: the owning `restaurantOwnerToken` gets `409` (`Payment not confirmed`). Then run the payment folder in sequence, or send the requests individually in this order:

| Request | Expected result |
| --- | --- |
| Read Order for Payment | `200`; captures the order's positive `total` at two decimal places and generates an event ID. |
| Webhook - Missing Signature | `401`; no `X-Signature` is sent. |
| Webhook - Tampered Body | `401`; adds a leading space after signing. The JSON has the same meaning but different bytes. |
| Webhook - Stale Timestamp | `401`; valid HMAC for a timestamp one day in the past. |
| Webhook - Amount Mismatch | `409`; signed correctly, but the positive amount differs from the order total. Run this before confirmation; after confirmation, sending different data with the same event ID is an event-ID conflict instead. |
| Webhook - Confirm Payment | `200` with `{"status":"processed"}` for the fresh order and event. |
| Webhook - Replay Payment | `200` with `{"status":"already_processed"}` using the same event ID, order ID, and amount, with the signature recomputed at send time. |
| Webhook - Unknown Order | `404` for a validly signed event referencing `missingOrderId`. Uses a separate event ID; does not alter the confirmation/replay pair. |

The webhook has no bearer auth and does not use the order creation `Idempotency-Key`. The folder script constructs `{"id":...,"type":"payment.succeeded","data":{"order_id":...,"amount":...}}` with a JSON number in currency units, not cents. It uses Bruno's bundled `crypto-js` to compute HMAC-SHA256 over `<t>.<raw JSON>` using UTF-8 and sets `X-Signature: t=<unix seconds>,v1=<hex>`. The script sends a UTF-8 `Buffer` as the raw `application/json` body so neither formatting nor interpolation changes the signed bytes. Use a synchronized clock (the server defaults to a 300-second tolerance), and don't add inherited auth or body-mutating scripts to these requests.

After the negatives, `Get Order as Customer` should still show `PLACED` / `PENDING`. After confirmation and replay it should show `PLACED` / `SUCCEEDED`. Payment does not accept the order, dispatch it, or transfer funds. Continue with `Accept Paid Order` and `Mark Order Ready` using the owning restaurant token when ready to test tracking.

## Task 10: live tracking

Open `Track Order SSE` individually in a Bruno Desktop version with [REST SSE support](https://docs.usebruno.com/send-requests/REST/sse). It sends `GET /api/orders/{{orderId}}/track` with `Accept: text/event-stream` and the owning customer's bearer token. Expect `200`, `Content-Type: text/event-stream`, and an immediate `event: tracking` frame containing a full JSON snapshot. To see the initial unpaid, unassigned snapshot, open the stream before payment and leave it open while running the lifecycle steps in other tabs.

1. Confirm payment, then accept and ready the order as the owning restaurant. Dispatch needs the API, PostgreSQL, Redis, the outbox relay, and a Celery worker. The intended rider needs an active, available profile, free capacity, and a fresh location within dispatch range of the restaurant's pickup coordinates (`pickupLat` / `pickupLng`, restaurant `latitude` / `longitude`). Use nearby synthetic delivery coordinates (`deliveryLat` / `deliveryLng`).
2. In the rider and dispatch requests, use `riderToken` with `riderId` (profile ID, not user ID). Send `POST /api/riders/{rider_id}/location` with numeric `lat` / `lng`. Poll `GET /api/riders/{rider_id}/offers` for this `orderId` and accept the matching `offerId` within its 30-second window. An offer alone is not an assignment; after acceptance expect `rider_id` and `assignment_status: ACTIVE`, with order status still `READY`.
3. Send fresh rider pings at distinct points and check for `location_state: live`, numeric `lat`/`lng`, and `rider_online: true`. When the required inputs exist, `eta_seconds` is an estimate to pickup before `PICKED_UP` and to delivery afterward. Pings can be coalesced; wait for each frame before sending the next if comparing ETA. If an assigned location grows stale (60 seconds by default), coordinates and ETA become `null`.
4. As the assigned rider, run `Pick Up Order` and `Deliver Order` in `07 - Orders`. Expect `PICKED_UP`, then a final `DELIVERED` / `COMPLETED` frame with `location_state: terminal`, no coordinates and `eta_seconds: 0`, followed by EOF. `CANCELLED` also closes the stream with a terminal snapshot, but its ETA is `null`.

Idle `: heartbeat` comments are not snapshots. Use **Cancel** in Bruno to disconnect an active stream. If interrupted before a terminal frame, reconnect with a valid owner token to get the current snapshot; there is no event replay. The SSE request is skipped in collection runs and CLI. The finite requests deliberately use `Accept: application/json`: no token returns `401`, an active admin returns `403`, and another active customer returns the same `404` as an unknown order.

Bruno documents desktop SSE support, but the installed desktop build's unbuffered behavior was not exercised. For a reliable manual check, open a separate Bash terminal and run the following. The token is entered without echo and passed on stdin rather than in curl's command line; do not enable shell tracing.

```bash
read -rp 'Order UUID: ' ORDER_ID
read -rsp 'Customer bearer token (without Bearer): ' CUSTOMER_TOKEN
printf '\n'
printf 'Authorization: Bearer %s\nAccept: text/event-stream\n' "$CUSTOMER_TOKEN" |
  curl -fsS -N -H @- "http://127.0.0.1:18090/api/orders/${ORDER_ID}/track"
unset CUSTOMER_TOKEN ORDER_ID
```

## Verification scope

Verified the core confirmation/replay and signature negative cases locally with `@usebruno/cli` 4.4.0 in Safe and Developer modes, an in-memory Axios adapter and blocked network access. The app's `verify_webhook_signature` checked the adapter's final request bytes and headers: confirmation and replay passed, missing/tampered/stale signatures failed, and the wrong-amount request passed signature verification with the intended wrong numeric amount. The adapter supplied business and tracking authorization responses to check the Bruno assertions; it did not run the database, dispatch workers, or a live SSE connection. No real requests were sent.

Sources: [API contracts](../docs/api-contracts.md#10-payment-webhook-m4), [order schema](../app/modules/orders/schemas.py), [payment signature verifier](../app/modules/payments/signature.py), [payment integration tests](../tests/integration/test_payments.py), [tracking stream tests](../tests/integration/test_tracking_stream.py), and [Bruno scripting libraries](https://docs.usebruno.com/testing/script/inbuilt-libraries).
