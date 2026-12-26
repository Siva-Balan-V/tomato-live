# Local API testing: R2.5.2

**Ready for manual testing.** Open [local Swagger](http://127.0.0.1:18090/docs). Use project `tomato-local-eval` and keep credentials and tokens out of URLs, reports, and terminal transcripts. Infrastructure was verified at commit `1f62e6b`. No business endpoint was called in this verification.

## Runtime evidence

Docker Engine 29.6.2 and Compose v5.3.1 were reachable without elevated permissions. The `api`, `worker`, and `outbox-relay` containers were running with zero restarts; PostgreSQL 16.15 and Redis 7.4.11 were healthy with zero restarts. All five use `tomato-local-eval_default`. Only the API publishes a host port (`127.0.0.1:18090`); neither PostgreSQL nor Redis does. Dedicated volumes are `tomato-local-eval_eval_db` and `tomato-local-eval_eval_redis`.

- Actual SQLAlchemy login succeeded to `postgres:5432`, database `tomato_eval`, role `tomato`. The role has `USAGE` and `CREATE` on `public`; migrations exercised schema writes. Alembic upgraded a fresh database to `a7f3d91c0b42`; only one head and no drift. Inspected 15 tables including `alembic_version`, assignment and offer uniqueness indexes, foreign keys, and check constraints. Users, orders, and outbox rows were all zero.
- Container and application Redis `PING` passed. The Celery broker connection and result backend `PING` passed against `redis:6379/0`. The server recognizes `GEOADD`, `GEOSEARCH` and `GEOPOS`; no location keys were created. Effective rider key prefix is `tomato` on this isolated Redis.
- The worker responded to `inspect ping` and registered `dispatch.run_attempt`, `dispatch.expire_offer`, and `dispatch.reconcile`. The relay runs polling and periodic reconciliation in one process. Scan counters increased on the empty outbox and dispatch tables while the stack was idle, consistent with these loops. A crash recovery or dispatch workflow was not exercised. Redacted startup-log examination found no app, worker, or relay error markers, and no database or Redis connectivity errors in sampled logs.
- All three application containers loaded internal service names, a valid evaluator JWT signing configuration, and a present mock webhook secret. JWT round trips succeeded without outputting tokens. Evaluation actors are enabled in this evaluator, AI and debug are off, and the AI key is not required. The host `.env` uses host addresses, its normal JWT key, actors off, debug on, and 60-minute JWT expiry. The evaluator maps `EVAL_JWT_SECRET`, uses 30-minute expiry and otherwise uses the application defaults for settings that it does not explicitly inject.
- Effective timings: rider TTL 60 s; advertised ping interval 5 s (clients schedule pings); search defaults 5 km / 50 km maximum / 50 candidates; Redis socket timeout 2 s; dispatch retry 2 s, search radius 5 km; outbox lease 60 s, batch 50, polling 1 s; tracking 25 km/h, road factor 1.25, refresh 5 s and heartbeat 15 s. Support thresholds are listed below. No live provider call was made.

| HTTP probe | Status | Time | Evidence |
| --- | ---: | ---: | --- |
| `GET /health` | 200 | 116.66 ms | `{"status":"ok"}` |
| `GET /ready` | 200 | 43.52 ms | `{"status":"ready","services":{"postgresql":"healthy","redis":"healthy"}}` |
| `GET /docs` | 200 | 1.91 ms | Swagger UI HTML |
| `GET /openapi.json` | 200 | 164.46 ms | OpenAPI 3.1.0, 25 paths and 27 operations; evaluator request and response schema present |

These are single local observations, not percentiles. An idle `docker stats --no-stream` snapshot showed API 0.40% CPU / 127.1 MiB, worker 0.21% / 178 MiB, relay 0.29% / 81.38 MiB, PostgreSQL 3.01% / 39.27 MiB, Redis 1.19% / 6.31 MiB: approximately 432 MiB total memory. Shared app image 383 MB, PostgreSQL image 420 MB, Redis image 57.8 MB (Docker display sizes; not additive disk usage). Volume usage was 46.8 MiB for PostgreSQL and 20 KiB for Redis. Host: 8 logical CPUs, 6.5 GiB total RAM, 1.1 GiB available at sampling, nearly full swap, and about 76 GiB disk free. A 2-vCPU/8-GB VM is a reasonable starting point for an isolated smoke run, not proven adequate for production, simultaneous SSE or the earlier benchmark workload. No load test was run.

## Endpoint inventory

This maps the running `/openapi.json` to the server's role/ownership rules. Unless stated otherwise, every named role requires an active account and `Authorization: Bearer <token>`. JSON requests require `Content-Type: application/json` and path IDs are UUIDs. Common responses below include runtime errors not necessarily documented in OpenAPI. See [full API schemas and examples](api-contracts.md).

| Group / method and path | Authentication and role | Request and special headers | Success; common errors | Earlier calls or state needed |
| --- | --- | --- | --- | --- |
| Infrastructure: `GET /health` | Public | None | 200 liveness | None |
| Infrastructure: `GET /ready` | Public | None | 200 readiness; 503 dependency unavailable | PG and Redis, not a worker progress check |
| Infrastructure: `GET` / `HEAD /docs` | Public | None | 200 Swagger HTML on GET | Browser access to configured UI assets for rendering |
| Infrastructure: `GET` / `HEAD /openapi.json` | Public | None | 200 OpenAPI JSON on GET | None |
| Infrastructure: `GET` / `HEAD /redoc` | Public | None | 200 ReDoc HTML on GET | Browser access to configured UI assets for rendering |
| Infrastructure: `GET` / `HEAD /docs/oauth2-redirect` | Public | None | 200 redirect-helper HTML on GET | Swagger helper, not an auth endpoint |
| Auth: `POST /api/auth/register` | Public | `full_name`, `email`, `password` | 201 customer; 409 duplicate, 422 invalid | None |
| Auth: `POST /api/auth/login` | Public | `email`, `password` | 200 bearer token; 401 bad/inactive account, 422 | Existing password-backed account |
| Auth: `GET /api/auth/me` | Any active account | None | 200 user; 401 | Register/login or evaluator token |
| Evaluation: `POST /api/eval/actors` | Public only when enabled | Optional `riders`, `restaurants`, `customers` (0-100 each), `near:{lat,lng}`, `rider_capacity` (1-20) | 200 actor arrays with resource IDs and tokens; 404 disabled, 422 invalid | Dedicated evaluator; no Redis rider location seeded |
| Admin: `POST /api/admin/restaurants` | Admin | `full_name`, `email`, `password`, `name`, `address`, `latitude`, `longitude`, optional `description` | 201 restaurant; 401, 403, 409 duplicate, 422 | Bootstrap admin and log in |
| Admin: `POST /api/admin/riders` | Admin | `full_name`, `email`, `password`, optional `max_capacity` (1-20) | 201 rider; 401, 403, 409 duplicate, 422 | Bootstrap admin and log in |
| Admin: `PATCH /api/admin/riders/{rider_id}` | Admin | Optional `is_active`, `is_available`, `max_capacity` | 200 rider; 401, 403, 404, 409 incompatible occupied capacity, 422 | Rider profile created |
| Restaurants: `GET /api/restaurants` | Any active account; admin for inactive list | Query `limit` (1-100, default 20), `offset` (default 0), `include_inactive` (default false) | 200 paginated list; 401, 403, 422 | Token; seed or create restaurants to see items |
| Restaurants: `GET /api/restaurants/{restaurant_id}` | Any active account for active restaurant; owner/admin for inactive | Path ID | 200 restaurant; 401, 404 hidden/missing, 422 | Restaurant ID |
| Restaurants: `PATCH /api/restaurants/{restaurant_id}` | Owner or admin; only admin changes `is_active` | Optional `name`, `description`, `address`, `latitude`, `longitude`, `is_open`, `is_active` | 200 restaurant; 401, 403, 404, 422 | Restaurant ID and owner/admin token |
| Menu: `GET /api/restaurants/{restaurant_id}/menu` | Any active account that can see restaurant | Query `limit` (1-100, default 50), `offset` (default 0) | 200 paginated menu; 401, 404, 422 | Restaurant ID |
| Menu: `POST /api/restaurants/{restaurant_id}/menu` | Owner or admin | `name`, `price`, optional `description`, `is_available` | 201 menu item; 401, 403, 404, 422 | Restaurant ID |
| Menu: `PATCH /api/restaurants/{restaurant_id}/menu/{item_id}` | Owner or admin | Optional `name`, `description`, `price`, `is_available`, `is_active` | 200 menu item; 401, 403, 404, 422 | Item within restaurant |
| Orders: `POST /api/orders` | Customer | `Idempotency-Key` (1-128 allowed characters); `restaurant_id`, `items:[{menu_item_id,quantity}]`, `delivery_address`, `delivery_latitude`, `delivery_longitude` | 201 order or original replay; 401, 403, 404, 409 conflict/unavailable, 422 | Open restaurant and its available menu items |
| Orders: `GET /api/orders/{order_id}` | Owning customer/restaurant, admin, or rider with own qualifying active/picked-up/completed assignment | Order ID | 200 order; 401, 404 hidden/missing, 422 | Order created; an offer alone does not grant rider access |
| Orders: `POST /api/orders/{order_id}/status` | Depends on transition | `status`; nonblank `reason` (up to 500 chars) for cancellation | 200 updated order; 401, 403, 404, 409 invalid state/unpaid, 422 invalid body or cancellation reason | Paid `PLACED` to `ACCEPTED`, then `READY` by owning restaurant; assigned rider picks up and delivers. Customer cancels `PLACED`; owner restaurant/admin cancel `PLACED` or `ACCEPTED` |
| Payments: `POST /api/payments/webhook` | No bearer; provider HMAC | `X-Signature: t=<unix seconds>,v1=<hex HMAC>`; exact raw `{id,type:"payment.succeeded",data:{order_id,amount}}`, max 65,536 bytes | 200 processed/replay/duplicate; 401 signature, 404, 409 conflict, 413, 422, 503 | Order exists; signature matches raw bytes and local secret; amount equals order total |
| Riders: `GET /api/riders/me` | Rider | None | 200 rider profile; 401, 403, 404 | Rider token |
| Riders: `GET /api/riders/{rider_id}` | Owning rider or admin | Profile ID (not user ID) | 200 rider; 401, 403, 404, 422 | Profile created |
| Riders: `PATCH /api/riders/{rider_id}/availability` | Owning rider | `is_available` | 200 rider; 401, 403, 404, 409 inactive, 422 | Active profile; unavailable does not cancel assignments |
| Riders: `POST /api/riders/{rider_id}/location` | Owning rider with active profile | `lat`, `lng` in Redis GEO range | 200 updated; 401, 403, 404, 422, 503 | Rider profile and Redis; ping near pickup and repeat before TTL |
| Dispatch: `GET /api/riders/{rider_id}/offers` | Owning rider | Profile ID | 200 offers array, possibly empty; 401, 403, 404, 422 | Paid READY, fresh eligible rider, working worker and relay |
| Dispatch: `POST /api/riders/{rider_id}/offers/{offer_id}/accept` | Owning rider | Both IDs, no body | 200 assignment/replay; 401, 403, 404 hidden/missing, 409 expired/capacity/conflict, 422 | Active pending offer; accept before deadline |
| Tracking: `GET /api/orders/{order_id}/track` | Owning customer | Order ID; `Accept: text/event-stream` optional | 200 SSE; 401, 403, 404, 422, 503 before stream; a PG error after start emits `tracking_error` and closes | Owning customer and order; start even before rider assignment |
| AI support: `POST /api/support/ask` | Owning customer | `order_id`, `question` (trimmed 1-1000 chars) | 200 grounded `fallback` here; 401, 403, 404, 422, 503 | Owned order; `SUPPORT_AI_ENABLED=false` and no provider key in this evaluator |

The documentation paths are FastAPI routes outside OpenAPI. The [R2.5.6 Bruno collection](../bruno/README.md) signs mock webhooks, keeps separate bearer credentials in memory, and documents unbuffered SSE via `curl -N`. Menu reads exclude inactive items for all roles. R2.5.6 corrected the restaurant create/update and order coordinate conversion to enforce +/-90 latitude and +/-180 longitude without changing six-decimal precision. Rider location is still subject to Redis GEO's narrower latitude range.

## Proposed manual sequence (not executed)

1. Register a disposable customer, log in, and check `/api/auth/me`. Separately run the CLI below when ready to exercise admin-only endpoints; the evaluator does not mint admin tokens. Log in as that admin, provision a restaurant and rider, then exercise admin rider PATCH, profile access, catalog reads and owner/admin edits, including menu create/patch.
2. Use the evaluator actor POST for a separate synthetic checkout cycle. Keep customer, restaurant-owner, and rider tokens separate. Discover a menu item; send rider availability and location updates near the restaurant. Remember that rider offer deadlines are short and fresh locations must be refreshed.
3. Create an order, replay the same key and payload, then try a conflicting payload under the same key. Read the order as owner and attempt an unauthorized read separately. Open the customer's SSE stream before assignment. Test transition rejection for an unpaid order.
4. Sign a mock `payment.succeeded` event with the exact order total and replay it using the same event ID. Use the owning restaurant token to accept then mark READY. Poll rider offers quickly and accept a live offer. Pick up and deliver as the assigned rider; watch SSE reach a terminal frame and close.
5. Ask support questions as the customer before and after delivery and expect `source: fallback`. Use a separate disposable order for cancellation and any negative state transitions; never cancel the main flow accidentally.

Later admin bootstrap (interactive password prompts) and signed mock payment:

```bash
dc=(docker compose -p tomato-local-eval --env-file .env -f compose.eval.yml)
"${dc[@]}" exec api python scripts/bootstrap_admin.py --email local-admin@example.com --full-name 'Local Admin'
.venv/bin/dotenv -f .env run -- .venv/bin/python scripts/mock_payment_provider.py \
  --api-url http://127.0.0.1:18090 --order-id "$ORDER_ID" --amount "$ORDER_TOTAL" --repeat 2
```

## Bounded live AI smoke fixtures (R2.5.5)

The authorized one-case Gemini smoke (`--smoke --acknowledge-live-calls`, two outbound model requests) used dedicated synthetic rows in the isolated `tomato_eval` database, labelled `Synthetic AI smoke fixture (pending)` and `Synthetic AI smoke fixture (assigned)`:

- Customer: `1f2b06e4-d7d5-49aa-b554-508049e142a5`
- Restaurant: `dbe486c5-6b36-4919-b251-13f2fb617648`
- Rider profile: `8543378d-94c7-4039-beb1-f90cfc5b41ec`
- Pending order (`PLACED`, `PENDING`, aged 10 minutes): `af994887-ec0d-41c2-b6cf-5f5cbfa19c77`
- Assigned order (`READY`, `SUCCEEDED`, `ACTIVE` assignment `e185081d-56a5-4c6e-af9f-736a6e807bdc`): `296f9725-f17d-4f7a-8bb0-b9dc8c908385`

The evaluator API was returned to `SUPPORT_AI_ENABLED=false` with no AI key immediately after the smoke, so manual API testing uses deterministic `fallback` support. These rows are isolated from new actors/orders created by the manual sequence; clear them before manual testing only by truncating the disposable `tomato_eval` tables if a clean slate is preferred.

## Production settings not forwarded

The stock production and public-evaluator Compose files forward the defaults below. None is required to start or exercise the standard workflow. Wire explicit overrides only when operational requirements demand a change, and keep shared rider/dispatch settings aligned. R2.5.5 closed the earlier production pass-through gaps for these settings.

| Variables | Affected services | Defaults and impact |
| --- | --- | --- |
| `APP_NAME` | API, worker, relay, migrate | `tomato-live`, title only |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | API, worker, relay, migrate | 30 minutes; login and evaluator token lifetime also bounds authenticated SSE |
| `RIDER_LOCATION_PING_INTERVAL_SECONDS` | None at runtime | 5 s, declaration only; does not schedule or enforce pings |
| `RIDER_REDIS_KEY_PREFIX` | API and worker | `tomato`, location keys and tracking channel, not broker isolation |
| `RIDER_SEARCH_DEFAULT_RADIUS_KM`, `RIDER_SEARCH_MAX_RADIUS_KM`, `RIDER_SEARCH_MAX_CANDIDATES` | Worker dispatch and API-side internal rider helper where used | 5 km default, 50 km max, 50 candidates. Dispatch has its own 5 km default and uses candidate count as a batch size, not a cap on the whole GEO result |
| `SUPPORT_PAYMENT_DELAY_SECONDS`, `SUPPORT_ACCEPTANCE_DELAY_SECONDS`, `SUPPORT_PREPARATION_DELAY_SECONDS`, `SUPPORT_DISPATCH_DELAY_SECONDS`, `SUPPORT_PICKUP_DELAY_SECONDS`, `SUPPORT_DELIVERY_DELAY_SECONDS` | API support | 300, 600, 1200, 300, 900, 1800 s respectively; classifications, not timers, dispatch retry policy, or ETA promises |

Public deployment, hosted CI, official evaluator and live provider verification (Gemini free tier or paid OpenAI) remain separate. R2.5.4 updates the API opt-in env defaults to Gemini and adds a shared Redis Gemini RPM limit; keep it disabled until explicitly authorized. No credentials or runtime API artifacts were written to this document.
