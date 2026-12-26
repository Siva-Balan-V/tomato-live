# Orders, Riders, and Dispatch

Use an isolated test API with PostgreSQL, Redis, the dispatch worker, and the outbox relay running. Use one Bruno desktop session for these manual steps; separate CLI invocations do not share runtime variables. Do not run these folders as a single sequence: some requests require unpaid state, a live offer, or an intentionally expired offer.

## Checkout and Fulfillment

1. Follow [actor setup](ACTORS.md): run **Provision Checkout Actors**, **Provision Other Actors** for the ownership tests, **Get Checkout Restaurant**, and **Discover Orderable Menu Item**. The restaurant must be active and open, and the menu item must be active, available, and belong to it. The rider must be active, available, within the dispatch search radius of the restaurant (5 km by default), have fresh Redis location, and have spare capacity. Keep the other rider unpinged so they do not compete for the checkout order.
2. Run **Create Order**. Before confirming payment, run **Replay Order Creation**, **Reject Idempotency Conflict**, **Reject Missing Idempotency Key**, **Get Order as Customer**, **Hide Order from Other Customer**, **Reject Invalid Order Transition**, and **Reject Unpaid Order Acceptance**. A same-customer, same-key replay with the same normalized payload returns the original `201` snapshot, even after the order state changes. Same key plus a different quantity returns `409`; another customer's read gets `404`, not `403`.
3. In `08 - Payments`, run **Read Order for Payment** and **Webhook - Confirm Payment** for this `orderId`. Payment setup is owned by that folder; it initializes `paymentEventId` and uses the same authoritative total. Successful payment leaves the order `PLACED` and sets `payment_status` to `SUCCEEDED`. Then run **Accept Paid Order** as the owning restaurant.
4. Run **Get My Rider Profile**, **Set Rider Available**, and **Ping Rider Location Near Pickup**. Repeat the ping about every 5 seconds while waiting for dispatch if needed; the server does not schedule heartbeats, and defaults mark a location stale at 60 seconds. Pinging alone does not set availability. Run **Mark Order Ready** as the owning restaurant. `READY` commits the dispatch job and outbox event; the worker processes them asynchronously.
5. Poll **List Rider Offers** every 1-2 seconds until it captures an offer for `orderId`. A `200` with `offers: []` is valid, as is a list containing no matching order; neither leaves a captured offer. If no match arrives, check the worker and relay, rider availability and capacity, pickup coordinates, and freshness. Offers expire 30 seconds after `offered_at`. Optionally send **Reject Live Offer Acceptance by Other Rider** from `13 - Negative Testing` immediately after capture and before **Accept Rider Offer**. The wrong rider gets `403`; the intended rider can still accept the same `offerId` before it expires. Acceptance creates an `ACTIVE` assignment but leaves the order `READY`. **Replay Rider Offer Acceptance** returns the same assignment; don't poll again before replaying, since the accepted offer is no longer pending.
6. Optionally run **Reject Pickup by Unassigned Rider** with the distinct `otherRiderToken` while `READY`. Then run **Pick Up Order** and **Deliver Order** as the assigned rider. Delivery completes the assignment and frees capacity; becoming unavailable does not free capacity. **Get Order as Customer** can be used at any stage. An offer alone does not grant order access.

## Separate Checks

- **Cancellation:** Run **Create Cancellation Order**, **Reject Cancellation Without Reason**, then **Cancel Disposable Order**. This branch only touches `cancelOrderId`. The owning customer can cancel `PLACED`; the owning restaurant or admin may also cancel `ACCEPTED`. All cancellations require a nonblank reason (up to 500 characters). `READY` or later cannot be cancelled. A paid cancellation flags refund review, not an actual refund.
- **Rider profile and presence:** Run **Get Rider by ID**, then the wrong-rider profile, availability, location, and offer-listing checks if `otherRiderToken` is available. Run **Set Rider Unavailable** before **Set Rider Available** if exercising both toggles, and send a fresh ping after restoring availability. **Reject Invalid Rider Location** sends latitude `86`, outside Redis GEO's `[-85.05112878, 85.05112878]` bounds; valid longitudes are `[-180, 180]`. Successful pings return server `last_seen_at`; Redis failure returns `503`.
- **Admin:** `04 - Administration` covers admin rider provisioning and capacity updates on the separate `adminRiderId` fixture. An admin can use **Get Rider Profile as Admin** to read the checkout `riderId`; the evaluator does not mint `adminToken`. Without evaluator actors, use an admin-provisioned password-backed rider whose credentials you know, authenticate via `POST /api/auth/login` to obtain `riderToken`, then run **Get My Rider Profile**. Admin capacity is 1-20 and cannot drop below occupied assignments; admins cannot deactivate a rider with occupied assignments.
- **Expiry:** Use a fresh checkout order after the main flow. Prepare payment, readiness, and rider presence as above. When a matching offer is captured, do not accept or poll again; wait until past its server `expires_at` (use a synchronized clock), then run **Reject Expired Rider Offer**. Expect `409` whether the accept request or the expiry worker detects expiry first. The worker can retry and offer to another eligible rider. There is no public decline or reassignment endpoint.
- **Restaurant and order negatives:** Send requests individually in `13 - Negative Testing`. The three coordinate cases require `adminToken`; the `201` positive control creates a separate restaurant and owner. For order checks, use the open, active checkout restaurant, authenticated customer, and valid delivery coordinates from step 1. Run **Create Unavailable Menu Fixture** as the owner before **Reject Order with Unavailable Menu Item**; it creates a new item without changing `menuItemId`. The other order checks require no new fixture; use the normal `menuItemId` for the quantity and key checks. These requests do not write the checkout order ID or idempotency key.

## Foreground Location Helper

Use [the Python 3 helper](helpers/ping_rider_location.py) instead of manually repeating the Bruno ping. After **Set Rider Available**, run it in a separate terminal on the same isolated test stack. Set `RIDER_TOKEN` privately in that terminal to the intended rider's bearer token (without `Bearer `); do not pass it on the command line. Substitute the selected `baseUrl`, profile `riderId`, and the pickup coordinates:

```bash
python3 bruno/helpers/ping_rider_location.py --base-url "$BASE_URL" \
  --rider-id "$RIDER_ID" --lat "$PICKUP_LAT" --lng "$PICKUP_LNG"
```

The first ping is immediate. By default the helper sends 24 pings with a 5-second pause between them. Use `--count` (1-120) and `--interval` (1-30 seconds) to adjust. It stays in the foreground, stops on the first HTTP or connection failure, and can be stopped early with Ctrl-C. It only posts location; it does not change availability. To observe a stale location, stop pings and wait past the server's stale threshold.

## Variables

| Variables | Source and use |
| --- | --- |
| `baseUrl` | Selected environment; API origin, no trailing slash. |
| `customerId`, `customerToken`, `restaurantId`, `restaurantOwnerToken` | Actor setup or equivalent provisioned accounts. Use the customer user UUID and restaurant resource UUID with the corresponding bearer tokens. |
| `riderId`, `riderToken` | Actor setup or authenticated rider; **Get My Rider Profile** captures `rider.id`, the profile UUID, never `rider.user_id`. |
| `otherCustomerToken`, `otherRiderToken`, `adminToken` | Independent credentials for ownership-denial or admin cases. Skip those requests if the corresponding actor is unavailable. |
| `menuItemId` | Orderable menu item UUID from the selected restaurant. |
| `pickupLat`, `pickupLng`, `deliveryLat`, `deliveryLng` | Numeric coordinates from restaurant/order setup; pickup is used for rider pings, delivery for the order body. |
| `idempotencyKey`, `orderId`, `orderTotal` | **Create Order** generates a fresh key and captures `id` and top-level `total` from `POST /api/orders` (`201`). The API returns `total` as a JSON number in USD, including delivery fee. `orderTotal` is `total.toFixed(2)`, a string such as `22.50` in dollars, not cents. Preserve the string when preparing the payment amount. |
| `paymentEventId` | Set and replayed by `08 - Payments`; not written here. |
| `offerId`, `offerExpiresAt` | **List Rider Offers** captures the matching `offers[].offer_id` and `expires_at`, and clears both before each poll. |
| `assignmentId`, `cancelOrderId` | **Accept Rider Offer** captures `assignment.id` for replay. **Create Cancellation Order** captures the separate fixture ID. |

All captures and resets in these folders use `bru.setVar`; they do not write environment files. The cases follow the API routers and service behavior, with coverage drawn from `test_orders.py`, `test_riders.py`, `test_rider_location.py`, `test_dispatch_worker.py`, and `test_dispatch_concurrency.py` in `tests/integration/`.
