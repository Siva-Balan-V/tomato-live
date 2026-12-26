# Bruno actor fixtures

Use a disposable evaluator instance with `ENABLE_EVAL_ACTORS=true` and select the Bruno environment that defines `baseUrl` (no trailing slash). Do not send the provisioning requests to production. With the evaluator disabled, `/api/eval/actors` returns `404` before parsing its body.

## Provisioning

1. `02 - Authentication` registers a password-backed test customer with a generated email and password. Run Register, Login, and Get Current Customer in order to exercise normal authentication. The public registration request never creates a privileged account.
2. `03 - Evaluation Actors` creates a new checkout customer, restaurant owner, and rider. This deliberately replaces the authentication demo's `customerId` and `customerToken`. The second provisioning request creates a different customer and rider for ownership denials; it does not replace the checkout actors. The evaluator provides bearer tokens directly and does not return passwords or create admins.
3. For checkout, `Get Checkout Restaurant` in `05 - Restaurants` reads the stored pickup coordinates. `Discover Orderable Menu Item` in `06 - Menu Management` finds the seeded item. `Create Menu Item as Owner`, if selected, replaces `menuItemId` with the new item; the price update keeps that item orderable. The rider starts available but without a Redis location. Send a fresh location ping near the stored pickup before expecting an offer; provisioning the second rider alone does not make that rider eligible for dispatch.

Chained requests need the same Bruno runtime context. Independently launched CLI invocations do not share captured values. Treat runtime tokens, request histories, and response transcripts as private; use fresh fixtures when tokens expire rather than saving tokens to environment files.

## Optional admin bootstrap

The checkout fixture path does not require `04 - Administration`. Deselect it if you have no private test admin. An operator can bootstrap one in the intended disposable database using the repository CLI. For the local evaluation Compose deployment documented in [Local API testing](../docs/local-api-testing.md), the interactive form is:

```bash
docker compose -p tomato-local-eval --env-file .env -f compose.eval.yml exec api \
  python scripts/bootstrap_admin.py --email bruno-admin@example.com --full-name 'Bruno Test Admin'
```

Use a private disposable password at the prompt. In the selected Bruno environment, fill in `adminEmail` and `adminPassword` using the parent collection's secret fields. Do not commit their values or reuse a production admin. `Login Admin` captures `adminToken`; the two admin provision requests generate disposable credentials and store the resulting IDs separately as `adminRestaurantId` and `adminRiderId`. Admin deactivation and capacity updates touch only those fixtures.

## Variable contract

| Variables | Source and meaning |
| --- | --- |
| `baseUrl` | Selected parent environment; API origin. |
| `adminEmail`, `adminPassword` | Private environment secrets; only the optional admin login reads them. |
| `customerId`, `customerToken` | Auth demo first; checkout provision replaces both with an evaluation customer user UUID and bearer token. |
| `restaurantId`, `restaurantOwnerToken` | Checkout provision; restaurant UUID and its owner's bearer token. |
| `riderId`, `riderToken` | Checkout provision; rider **profile** UUID, not user UUID, and the rider's bearer token. |
| `otherCustomerToken`, `otherRiderToken` | Second evaluation provision; independent bearer tokens for ownership denials. |
| `adminToken` | Optional admin login; admin bearer token. |
| `pickupLat`, `pickupLng`, `deliveryLat`, `deliveryLng` | Numeric coordinates set by restaurant detail; delivery is a nearby synthetic point. |
| `menuItemId` | Available item's UUID from menu discovery or owner creation. |
| `idempotencyKey`, `orderId`, `paymentEventId`, `offerId` | Downstream runtime values from order creation, payment, or dispatch; not initialized by folders 02-06. |

All generated or captured variables in these folders are written with `bru.setVar` only. `authCustomerEmail`, `authCustomerPassword`, `adminRestaurantId`, and `adminRiderId` are local to the respective request chains, not downstream workflow inputs.
