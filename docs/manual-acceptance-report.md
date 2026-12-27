# R2.5.8 manual acceptance report

This is a historical record of local closure. For the later public deployment, functional acceptance and live Gemini smoke, see the [R5 submission evidence](submission.md#release-evidence).

## Scope and evidence

Closure date: 2026-12-26. Release milestone: R2.5.8; application OpenAPI version: `0.1.0`. Tested source baseline: `73a870d77a4e96044162a5deeead991fc81bcae0`, with release packaging hardening applied for the final automated rerun. The local evaluator used Bruno Desktop 4.4.0, Compose project `tomato-local-eval`, `http://127.0.0.1:18090`, and isolated PostgreSQL, Redis, Celery worker and transactional outbox relay. Manual payments used the local mock sender; manual support normally used deterministic fallback. This report does not establish public or official evaluator acceptance.

**Developer-confirmed:** all 13 modules, 34 core steps and 10 Negative Testing requests were completed and verified. **Independently observed:** the earlier read-only recovery probes and separate Gemini smoke described below; the final regression, schema, collection and configuration checks. The final closure did not replay the manual workflow, launch the simulator, or call Gemini. No screenshots or manual transcripts were available in the current worktree for credential review and inclusion. Raw request history and session exports are not release evidence. The tables list expected results, not reconstructed HTTP logs or timings.

## Manual modules

| Module | Developer status | Scope |
| --- | --- | --- |
| 01 Infrastructure | Complete | Health and dependency readiness |
| 02 Authentication | Complete | Registration, login, identity, authentication errors |
| 03 Evaluation Actors | Complete | Synthetic actors, distinct ownership credentials and capacity validation |
| 04 Administration | Complete | Admin login and authorized restaurant/rider management |
| 05 Restaurants | Complete | Catalog reads, owner edits and role checks |
| 06 Menu Management | Complete | Item discovery, creation, updates and validation |
| 07 Orders | Complete | Creation, idempotency, ownership and lifecycle transitions |
| 08 Payments | Complete | Mock webhook signature, settlement and replay |
| 09 Riders | Complete | Profile, availability, fresh location and ownership |
| 10 Dispatch and Offers | Complete | Asynchronous matching, timed offer, assignment and replay |
| 11 Live Tracking | Complete | Owner-authorized SSE through terminal state |
| 12 AI Support | Complete | Grounded fallback and authorization; live Gemini evidence is separate |
| 13 Negative Testing | Complete | All ten requests, including two successful controls |

## Core workflow: 34 checkpoints

This is a 34-checkpoint mapping of the developer-reported core coverage to the native collection and its [grouped walkthrough](../bruno/README.md#numbered-walkthrough), not a timestamped execution trace. Admin and other standalone checks use disposable identities separate from the checkout. Per-request observed responses are not available unless called out in the evidence section.

| # | Request or checkpoint | Expected |
| --- | --- | --- |
| 1 | Health | `200`, liveness OK |
| 2 | Readiness | `200`, PostgreSQL and Redis ready |
| 3 | Register Customer | `201`, customer created |
| 4 | Login Customer | `200`, customer bearer issued |
| 5 | Get Current Customer | `200`, matching customer identity |
| 6 | Provision Checkout Actors | `200`, separate customer, owner and rider credentials |
| 7 | Provision Other Actors | `200`, distinct identities for authorization checks |
| 8 | Login Admin | `200`, disposable admin authenticated |
| 9 | Provision Restaurant as Admin | `201`, separate restaurant and owner |
| 10 | List Restaurants | `200`, paginated catalog |
| 11 | Get Checkout Restaurant | `200`, capture checkout restaurant and pickup coordinates |
| 12 | Discover Orderable Menu Item | `200`, available item captured |
| 13 | Create Menu Item as Owner | `201`, eligible item created |
| 14 | Update Menu Item as Owner | `200`, authorized item update |
| 15 | Get My Rider Profile | `200`, token matches the rider profile |
| 16 | Set Rider Available | `200`, profile available |
| 17 | Ping Rider Location Near Pickup | `200`, fresh location accepted |
| 18 | Create Order | `201`, `PLACED / PENDING` |
| 19 | Replay Order Creation | `201`, same response with the same key and body |
| 20 | Reject Unpaid Order Acceptance | `409`, order unchanged |
| 21 | Track Order SSE | Initial owner stream snapshot, no assignment |
| 22 | Read Order for Payment | `200`, authoritative total captured |
| 23 | Webhook Confirm Payment | `200`, `processed`; payment `SUCCEEDED` |
| 24 | Webhook Replay Payment | `200`, `already_processed` |
| 25 | Accept Paid Order | `200`, `ACCEPTED` |
| 26 | Mark Order Ready after refreshing rider location | `200`, `READY`; dispatch asynchronous |
| 27 | List Rider Offers and check deadline | `200`; only use a fresh offer for this checkout |
| 28 | Accept Rider Offer | `200`, `ACTIVE` assignment; order still `READY` |
| 29 | Replay Rider Offer Acceptance without another poll | `200`, same assignment |
| 30 | Pick Up Order | `200`, `PICKED_UP` |
| 31 | Ping Rider Location Toward Delivery and observe stream | `200`; live snapshot updates when fresh, ETA targets delivery |
| 32 | Deliver Order | `200`, `DELIVERED` |
| 33 | Verify Delivered Order and terminal SSE | `200`, `DELIVERED / SUCCEEDED`; stream snapshot `DELIVERED / COMPLETED`, terminal, null coordinates, ETA zero, then EOF |
| 34 | Fallback - Delivered Tracking | `200`, `source: fallback`, grounded in the delivered order |

## Negative Testing requests

These expectations are taken from the [native request assertions](../bruno/13%20-%20Negative%20Testing/). The module is developer-confirmed; the HTTP responses were not recaptured in R2.5.8.

| # | Case | Expected |
| --- | --- | --- |
| 1 | Invalid restaurant longitude | `422` |
| 2 | Invalid restaurant latitude | `422` |
| 3 | Valid restaurant longitude above 90 (positive control) | `201` |
| 4 | Create unavailable menu fixture (setup control) | `201` |
| 5 | Order with unavailable menu item | `409` |
| 6 | Order with unknown menu item | `404` |
| 7 | Order with malformed menu item UUID | `422` |
| 8 | Invalid order quantity | `422` |
| 9 | Over-length idempotency key | `422` |
| 10 | Live offer acceptance by another rider | `403`; legitimate rider can still accept a fresh offer |

## Independent and historical evidence

- **Bruno session mismatch (R2.5.7):** The original offer was issued for the paid checkout and intended rider, never accepted and expired after 30 seconds. A separate unpaid order created with a different idempotency key shortly before issuance strongly supports a runtime `orderId` overwrite, but the old Desktop runtime values were not captured. Polling cleared the previous offer variables and populated them only for the matching checkout; the acceptance guard stopped locally when `offerId` was empty. An HTTP `200` from polling did not prove capture. No backend dispatch defect was established. Recovery revalidated the original checkout and actors without replaying checkout, prepared the correct runtime variables and fresh local sessions, and left rider assignment to the developer. Using the original IDs and fresh rider location/offer, without another poll between acceptance and replay, was the documented resume procedure.
- **Observed recovery probes:** `/health` and `/ready` returned `200`; the existing checkout read returned `200`, `READY / SUCCEEDED`, total `23.50`; checkout restaurant read and rider self-profile each returned `200`, with the expected identities and available rider. This was pre-assignment evidence, not proof of later manual fulfillment.
- **Coordinate regression (R2.5.6):** Restaurant create/update and order delivery validate latitude within `[-90, 90]` and longitude within `[-180, 180]` before rounding to six decimals. Just-outside values must not round back into range; nonfinite inputs are rejected. Tests cover both axes and boundaries, restaurant create/update endpoints, and stored order precision. Rider location retains Redis GEO's narrower latitude range. See [unit boundaries](../tests/unit/test_restaurant_coordinates.py), [restaurant integration](../tests/integration/test_restaurants.py), and [order integration](../tests/integration/test_orders.py). No migration was required.
- **Live Gemini (R2.5.5):** A separately authorized one-case smoke against synthetic evaluator data used `gemini-3.1-flash-lite`. Two successful provider requests demonstrated genuine tool calling: the first selected a tool, and the second answered using its result. The evaluator was returned to fallback with no provider key. This does not validate hosted configuration, broader live scenarios, daily quota or production spend. See the [fixture and smoke notes](local-api-testing.md#bounded-live-ai-smoke-fixtures-r255).
- **Final regression:** The fresh, hardened Docker image passed **384 tests, zero failures and zero skips** in **192.06 s** on a private Docker network with dedicated PostgreSQL 16.15 and Redis 7.4.11. Provider access was disabled and the network had no external egress. `pip check`, `alembic upgrade head`, `alembic current --check-heads` and `alembic check` passed; single migration head `a7f3d91c0b42`, no detected schema drift. Pytest reported a TestClient deprecation and also emitted a pytest-asyncio fixture-scope notice at startup.
- **Bruno offline verification:** Fresh OpenAPI generated from the hardened image: 25 paths and 27 operations. Verifier passed 119 files, 125 JavaScript blocks/files, five local environments (including one ignored private environment), 101 requests and 27/27 operation coverage. JSON body checks: 58 schema-compatible, six expected negatives, ten script-generated bodies not checked on the wire. This does not re-execute Desktop scripts or certify incremental streaming in that UI; `curl -N` remains the documented alternative.

## Repository and credential audit

- At entry `master` matched the locally recorded `origin/master`; no outgoing commits, staged files or visible untracked changes. The five earlier developer edits were already committed as `73a870d` (pre-request setup in three actor and two admin requests) and were preserved. The tracked local evaluator environment contained secret declarations, not the earlier plaintext admin fields. Local env and Bruno recovery files are sensitive data, not release inputs; Python caches, the virtualenv and Node dependencies are generated/local. The previously seen screenshot directory was not present during closure.
- Scoped secret checks covered the tracked snapshot, pending and staged changes, the recent Bruno commit and outgoing changes; no suspected credential leak was detected in those Git checks. This is not an exhaustive Git-history or device audit. The local `.env` and two recovery artifacts were mode `0600`, ignored and untracked; the Bruno profile DB was outside Git, in a user-only directory. A cleartext pattern scan did not surface a match in that database, but did not clear encoded history or other local exports. Do not publish histories or screenshots without reviewing headers, variables and response bodies for credentials and personal data.
- **Packaging exposure:** Git ignore did not keep the two Bruno recovery files out of Docker's initial local image. The test image tag was removed, the build context was restricted to runtime/migration/test inputs and the rebuilt image was independently checked to exclude the session and workspace artifacts. The initial image was not pushed. This does not remove old BuildKit cache layers or attest to every older image/export; do not distribute them. Review or purge affected local artifacts under separate authorization. Ignore rules now explicitly cover the screenshot location, Bruno session artifacts, collection history and HAR exports.
- **Rotation required before reuse:** Replace the disclosed disposable webhook secret on both the local mock sender and evaluator; change or retire the exposed local admin password, including any reused copy. Retire the session artifacts after needed evidence is saved safely. If still-valid sessions need immediate invalidation, schedule an evaluator-only signing-key rotation; recovery tokens had a 30-minute lifetime, and exposure of a token is not evidence of exposure of the JWT key itself. Do not reuse local database passwords, webhook secrets, JWT keys, admin passwords or provider credentials in production. Set fresh environment-specific credentials and rotate any provider key only if exposed or required by policy, with owner approval. No credentials were rotated or revoked in this closure.

## Deployment readiness

Development, loopback evaluator, production base and production plus evaluator overlay all rendered successfully using disposable inputs. The production template covers all 56 Compose interpolation inputs. Required inputs are `CADDY_SITE`, `POSTGRES_PASSWORD`, `SECRET_KEY` and `PAYMENT_WEBHOOK_SECRET`; the public evaluator overlay also requires a nonempty `EVAL_DEPLOYMENT_ACK`, which is an operator acknowledgement, not authentication. Production pins actor provisioning off even when the shell requests it; the overlay explicitly enables it. Only the API receives an AI key when supplied; AI is off by default. Only Caddy publishes production ports; PostgreSQL and Redis have no host bindings and use the internal backend network. Caddy validated offline for `tomato-live.sbvdev.tech`; neither public DNS nor TLS issuance was tested. Development Compose publishes database and Redis ports and is not a public deployment configuration.

| Gate | Required before public deployment or official submission |
| --- | --- |
| GCE host | Developer reports the free trial active. With authorization, confirm quota, billing and estimate for `e2-standard-2` (2 vCPU, 8 GB), Ubuntu 24.04 LTS in an `asia-south1` Mumbai zone and a 50 GB balanced persistent disk. Reserve a stable external IPv4 address and define VM access, patching and recovery. This is a rehearsal size, not a capacity claim. |
| Ingress | Install maintained Docker Engine/Compose; restrict SSH (e.g. IAP or trusted source ranges) and allow intended TCP 80/443 to Caddy. Set Cloudflare DNS for `tomato-live.sbvdev.tech`; add AAAA only if usable. Start DNS-only for certificate/endpoint checks, or plan proxy validation with Full (strict) and a verified origin certificate. Check HTTPS, readiness and incremental SSE externally once authorized. |
| Release and operations | Use an approved checkout and unique image tag; secure a mode-`0600` production env outside the build context, migrate and verify readiness, rehearse encrypted off-host backup and restore, and set alerts for disk, TLS, readiness and outbox age. This single host is not HA. Review current dependency and image findings before rollout; this credential audit is not an image vulnerability scan. Hosted CI at the release commit and target-VM capacity are not independently verified. |
| Official evaluator and payments | Obtain original brief, evaluator access and webhook secret from authorized sources. Confirm URL/access rules, required API and fixture contract, event schema and amount units, exact signing header/raw bytes, tolerance, replay/acknowledgement behavior and submission criteria. The local mock HMAC flow does not prove official compatibility. Ordinary production needs its own authorized sender configuration. |
| Public evaluator isolation | If explicitly required and authorized, use a separate hostname, Compose project, private env, signing and webhook keys, and fresh volumes, with separate ingress that does not conflict with production ports. Use synthetic data only, agree on access and abuse controls compatible with the evaluator, and turn off unauthenticated actor provisioning after judging. |
| Gemini opt-in | Keep fallback enabled and provider calls off until the application key, model, quota and spend are approved. If enabled later, inject the key only into the API and keep the Redis-shared Gemini request limiter (default 12 RPM, or lower if needed); confirm daily quota, billing alerts and failure fallback. A cloud trial does not establish provider quota. |

**Decision: GO for local acceptance closure and release preparation; NO-GO for public deployment or official submission until the applicable gates are closed and authorization is given.** No cloud resources or DNS were changed, and no live provider requests were made during R2.5.8. See the [deployment runbook](deployment.md) and [submission gates](submission.md).
