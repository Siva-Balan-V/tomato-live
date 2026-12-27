# Tomato Live API in Bruno

This native collection is for **sequential manual testing on the isolated Local Evaluation stack**. Do not select **Run All**: several requests deliberately contradict each other, change state, or require a live offer or stream. The numbered walkthrough below is the end-to-end workflow; it reuses the request files instead of duplicating them.

## Open the collection

1. In Bruno Desktop choose **Open Collection** (or **File > Open Collection**, depending on the version).
2. Select the repository's `bruno/` folder, which contains `bruno.json`. Do not import the OpenAPI JSON as a second collection.
3. Pick **Local Evaluation** in the environment selector. Keep **Safe Mode** if available. In `01 - Infrastructure`, open **Health** and click **Send**; repeat with **Readiness**. The response and Tests tabs should show `200` and passing assertions.
4. In the selected environment's editor, set the **secret-marked** `paymentWebhookSecret` to the existing local mock `PAYMENT_WEBHOOK_SECRET` privately. Leave `adminEmail` and `adminPassword` empty unless testing admin endpoints. Never put literal secrets in `.bru` files or export the environment with secret values. Bruno does not need a Gemini key.

| Environment | API origin | Usage |
| --- | --- | --- |
| Local Development | `http://127.0.0.1:8000` | Default port in `docker-compose.yml`; eval actors are not enabled by default. |
| Local Evaluation | `http://127.0.0.1:18090` | Isolated end-to-end walkthrough and synthetic actors. |
| Cloud Evaluation | `https://cloud-evaluation.invalid` | Non-resolving placeholder in the collection; unchanged by R5. |
| Production | `https://tomato-live.sbvdev.tech` | Historical environment name; this origin now serves the dedicated public synthetic evaluator. Use the [public quick-start](../README.md#evaluator-quick-start) for authorized judging, not this local suite. |

Use an origin without `/api` or a trailing slash. After switching origins, close and reopen the collection or clear runtime variables before sending requests so credentials captured for one stack are not reused on another.

## Requests and variables

- `01` to `13` contain Infrastructure, Authentication, Evaluation Actors, Administration, Restaurants, Menu Management, Orders, Payments, Riders, Dispatch and Offers, Live Tracking, AI Support, and Negative Testing. The [coverage matrix](COVERAGE.md) maps all 27 OpenAPI operations to requests. FastAPI's `/docs`, `/redoc`, and `/openapi.json` are outside the documented API operations; open [Swagger](http://127.0.0.1:18090/docs) in your browser.
- **Authentication** runs independently: register a new customer (`201`), log in (`200`), then check the current user (`200`). Invalid credentials or missing/invalid tokens return `401`. For the main workflow, the evaluator provisions a fresh customer, restaurant owner and rider and captures their IDs and `customerToken`, `restaurantOwnerToken`, and `riderToken`. Provision a second distinct set only for ownership denials. The rider profile ID is not the rider user ID.
- **Administration** is optional for checkout. The evaluator does not provide an admin token. Bootstrap a disposable admin with the existing CLI and its interactive password prompt, then fill the two secret fields and run **Login Admin**:

  ```bash
  docker compose -p tomato-local-eval --env-file .env -f compose.eval.yml exec api \
    python scripts/bootstrap_admin.py --email bruno-admin@example.com --full-name 'Bruno Test Admin'
  ```

- Response scripts capture IDs, role tokens, menu selection, pickup/delivery coordinates, order total, offer/assignment IDs, and other fixture details with `bru.setVar`. Order creation generates a new `idempotencyKey` and keeps the original payload for replay. Payment setup creates a new `paymentEventId`; the signer sets the timestamp and signature for each send. These values live in the active Bruno session and are not written to the tracked environments. Keep the same session, leave scripts enabled, and don't share token-bearing history/response exports.
- Repeat a run with **Provision Checkout Actors**, then discovery, order creation, and payment setup again. Do not reuse the documented R2.5.5 smoke orders. This creates independent rows and does not delete any database or volume.

## Numbered Walkthrough

Use a new checkout fixture. Open the payment and offer requests in advance so you can send them promptly. Keep AI disabled in the evaluator. Run optional negative and admin requests separately unless a step explicitly calls for them.

| Step | Send or do | Expected result |
| --- | --- | --- |
| 1 | **Health**, **Readiness** | `200` for both; PostgreSQL and Redis ready. |
| 2 | **Provision Checkout Actors** | `200`; new customer, owner, restaurant and rider; tokens captured. |
| 3 | **List Restaurants**, **Get Checkout Restaurant**, **Discover Orderable Menu Item** | `200`; pickup, distinct nearby delivery point and available item captured. |
| 4 | **Ping Rider Location Near Pickup** | `200`; rider is available and location is fresh. |
| 5 | **Create Order** (optionally **Fallback - Order Status** now) | `201`; `PLACED / PENDING`. The optional support request expects `PLACED` and `source: fallback`. |
| 6 | **Replay Order Creation** | `201` and the same original response under the same key and payload. |
| 7 | **Reject Unpaid Order Acceptance** | `409`; order unchanged. |
| 8 | Open **Track Order SSE** or use `curl -N` in a separate terminal | Initial `tracking` snapshot with no rider assignment. |
| 9 | **Read Order for Payment**, **Webhook - Confirm Payment** | `200`, webhook `processed`; order still `PLACED`, now `SUCCEEDED`. |
| 10 | **Webhook - Replay Payment** | `200`, `already_processed`. Do not repeat the payment lookup between steps 9 and 10. |
| 11 | **Accept Paid Order** | `200`, `ACCEPTED`. |
| 12 | Refresh the pickup ping, then **Mark Order Ready** | `200`, `READY`; worker is notified asynchronously. |
| 13 | Keep the rider fresh and poll **List Rider Offers** every 1-2 seconds for up to about 25 seconds | `200` with zero or more offers. Look for an offer for this `orderId`, not just any offer. If none appears within that window, troubleshoot rather than polling indefinitely. |
| 14 | When the poll captures a match, check `offerExpiresAt` | The offer must still be pending. It expires 30 seconds after it was issued, not 30 seconds after you saw it. |
| 15 | **Accept Rider Offer** | `200`, `ACTIVE` assignment; order remains `READY`. Optional immediate **Replay Rider Offer Acceptance** must return the same assignment; don't poll between acceptance and replay. |
| 16 | **Ping Rider Location Near Pickup** and observe tracking | `200`; location/ETA available when fresh. |
| 17 | **Pick Up Order** as the assigned rider | `200`, `PICKED_UP`. |
| 18 | **Ping Rider Location Toward Delivery**; wait for the next tracking snapshot | `200`; coordinates change and ETA now refers to delivery. Stop any pickup ping helper before this step. |
| 19 | **Deliver Order** as the assigned rider | `200`, `DELIVERED`. |
| 20 | **Verify Delivered Order** as the owner | `200`, matching ID and `DELIVERED / SUCCEEDED`. |
| 21 | Check the tracking terminal frame and EOF | `DELIVERED / COMPLETED`, `location_state: terminal`, coordinates `null`, `eta_seconds: 0`, then the connection closes. |
| 22 | **Fallback - Delivered Tracking** | `200`, `source: fallback`, with facts grounded in the delivered order. |

## Payment, Tracking, and Negatives

- [Payment and tracking instructions](PAYMENTS-TRACKING.md) explain the exact raw-byte HMAC-SHA256 format, signature/timestamp/amount/replay tests, and the `curl -N` command. Sign only with the local mock secret. A `401` usually means the wrong secret, raw-body mutation, or clock skew; `409` can mean an amount mismatch or reuse of an event ID with different data. A validly signed unknown-order event returns `404`. If a Bruno build cannot run the script, the repository signer `scripts/mock_payment_provider.py` can send the confirmation/replay using the local environment (see [local API testing](../docs/local-api-testing.md#proposed-manual-sequence-not-executed)).
- For SSE, keep the stream open in another tab or terminal. Watch the initial snapshot, status/assignment changes, location/ETA, idle heartbeat comments, and terminal closure. Desktop buffering on your installed build has not been verified. Use the documented `curl -N` command if frames do not appear incrementally. Wrong customer gives `404`, missing token gives `401`, and an authenticated admin gives `403`.
- Use [the rider and dispatch guide](RIDERS.md) for the bounded, foreground location helper (Ctrl-C to stop), offer expiry, and capacity checks. Location goes stale after 60 seconds by default; ping about every 5 seconds while waiting. If offers never appear, check rider availability/capacity/location near pickup and confirm the outbox relay and Celery worker are running. If an offer expired before you clicked Send, capture a fresh eligible offer or start a new order rather than reusing stale IDs.
- Use a separate **Create Cancellation Order** fixture for cancellation and separate fresh fixtures for expiry and destructive negatives. Run same-key conflict and unpaid tests before payment. The wide-longitude check uses the admin-created restaurant, not the checkout restaurant. `401` means check the selected role token or token expiry; `403` means verify role and ownership; a `404` may intentionally conceal someone else's resource. Unresolved `{{...}}` normally means an earlier request did not run or its test did not capture the value.
- The AI Support folder has stage-specific fallback assertions: run payment-pending before payment, assignment/live ETA after assignment with a fresh ping, terminal tracking after delivery, and delay classification on a suitably aged disposable order. Unsupported and injection cases must not reveal ungrounded facts. Leave **Live Gemini - Order Status Smoke** disabled. A future separately authorized run requires both `allowLiveGemini=true` in Bruno and API-only `EVAL_SUPPORT_AI_ENABLED=true` with Gemini provider, model, and private backend key; use a synthetic `PLACED` order, send individually, and restore both switches afterward. Bruno's setting alone cannot enable or disable the backend provider.

## Verification Boundary

The [offline verifier](tools/README.md) checks native Bruno syntax, JavaScript syntax, variable declarations, OpenAPI coverage and JSON body compatibility. Representative scripts and webhook wire bytes were checked offline with Bruno CLI 4.4.0 and stubbed responses. Manual execution verifies how this desktop build, Docker stack, scheduler and SSE stream behave together. Automated integration tests, not sequential Bruno requests, cover double-accept races, concurrent idempotency and payment replay, expiry-vs-accept timing, lock contention, capacity races, and outbox rollback/recovery. The full Bruno workflow and live Gemini request were not run in R2.5.6.
