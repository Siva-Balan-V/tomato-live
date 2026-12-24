# Development checkpoint

Current milestone: M8 AI order support and delay classification. Implementation complete and verified with HTTP provider mocks. M7 is committed at `548167d`. Alembic remains at `a7f3d91c0b42` (single head, no drift); M8 adds no migration.

## M8 verification

- Completed: owner-only `POST /api/support/ask`, six read-only tools, deterministic answers and delay thresholds, and an opt-in OpenAI Chat Completions tool loop. The provider receives normalized topics and minimized facts, not raw user text or private location details.
- M7 baseline: 233 passed. Initial M8 verification: 337 Docker tests and 104 focused evaluations passed. After review fixes, **340 passed, 0 failed, 0 skipped, 1 reported warning in 182.51 seconds** in the rebuilt Docker image without a source mount. The focused run passed 124 cases: 107 support evaluations and 17 tracking tests. Endpoint tests used real PostgreSQL and Redis; all provider traffic was mocked. `alembic current`, `heads`, and `check` passed.
- Pending: live model compatibility and quality have not been verified. No paid API request was made. Known limitations: single-turn English topic matching, no cross-store snapshot transaction, no production load or provider cost measurements, and no inferred cause when evidence is missing.
- Exact next action: when M9 is requested, verify the live provider before final challenge acceptance. Use a separate application key and explicit authorization to spend. Do not start M9 automatically.

## M7 verification

- M6 baseline: 208 passed. Initial M7 verification: 232 passed, 0 failed, 0 skipped. Final review added a regression test for JWT expiry under response backpressure. The rebuilt Docker image without a source bind mount passed 233 tests, 0 failed, 0 skipped, with 1 reported warning in 165.19 seconds.
- Real Uvicorn/HTTPX streams with PostgreSQL and Redis covered authorization, initial and changed snapshots, two simultaneous customers, stale coordinates, simulated Redis and PostgreSQL errors, expiry of an open token, reconnection, terminal EOF, and disconnect cleanup.
- Disposable Compose end-to-end run with real Celery and relay: seven tracking frames, four location updates, and EOF 0.9 ms after the delivered frame. Ping request start to SSE receipt: 14.3, 19.6, 15.8 and 14.7 ms. Status request start to SSE receipt: pickup 33.6 ms, delivery 29.7 ms. ETA samples: 1041 to 881 seconds before pickup and 241 to 81 seconds after. These are single-run local measurements, not SLOs.
- Limits: Pub/Sub has no replay, intermediate updates can coalesce, and refresh work grows with open streams. High fanout, proxy buffering and a full infrastructure outage were not separately exercised. ETA is a geographic heuristic, not road routing.
- The authorized `load_snapshot(order_id, customer_id)` interface is reused in M8. Challenge specification unchanged.

## M6 takeover matrix (historical)

| Requirement | Starting status | Evidence |
| --- | --- | --- |
| Persistent workflow, offer and assignment schema | IMPLEMENTED BUT UNVERIFIED | Models and migration existed; integration fixture migrated successfully, business behavior not tested. |
| Atomic paid READY trigger | NOT STARTED | No status-service hook. |
| Transactional outbox and relay | PARTIALLY IMPLEMENTED | Draft outbox exists; no relay process. |
| Reliable claims | DEFECT IDENTIFIED | Draft finalization does not check claim ownership after lease expiry. |
| Real Celery dispatch | NOT STARTED | Echo stub only. |
| Redis GEO discovery | COMPLETED AND VERIFIED | M5 tests passed; dispatch consumption not started. |
| Sequential offers, 30-second expiry, next rider, durable retry | PARTIALLY IMPLEMENTED | Schema only, TTL overridable. |
| Offer HTTP contract | DEFECT IDENTIFIED | Draft uses `id`, not `offer_id`; router empty. |
| Assignment creation, capacity, pickup/delivery, cancellation, reconciliation | NOT STARTED | No service integration. |
| Docker regression | DEFECT IDENTIFIED | 192 passed, 1 failed; migration test expects prior head. PostgreSQL 16.15 and Redis reachable. |

## M6 verification (historical)

- Completed: atomic paid `READY` handoff, lease-based relay, Celery search/expiration, persisted retries and reconciliation, sequential offers, transactional capacity and assignment, assigned-rider fulfillment and cancellation integration.
- Current database revision and sole source head: `a7f3d91c0b42`. `alembic check`: no new upgrade operations detected. Migration downgrade/re-upgrade tests passed.
- Latest full regression: **208 passed, 0 failed, 0 skipped, 1 reported warning in 145.14s** in the built `tomato-live-api` image without a source bind mount. Includes 13 PostgreSQL dispatch concurrency cases and two real Redis/Celery cases.
- Recovery evidence: natural 30-second expiration and next rider; expired relay claim replayed a delivery without double effects; reconciliation restored a simulated lost published task. A separate live Compose smoke stopped the relay, then stopped the worker, and observed PostgreSQL pending work, Redis queueing, resumed assignment, and completed delivery.
- Pending / limits: no abrupt process-kill or full infrastructure outage drill against the Compose stack; no dense-radius scale benchmark or outbox retention policy. Dispatch reads the full GEO radius to avoid starving farther riders, then checks eligibility in configured batches. Existing rules do not permit cancellation at `READY`. Admin deactivation is rejected while assignments consume capacity.
