# Development checkpoint

Current milestone: M6 dispatch. M5 commit: `9c3576d`. Live database at takeover: `bee48ccbfa50`; source migration head: `a7f3d91c0b42`.

## Takeover matrix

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

## Current state

- Completed: atomic paid `READY` handoff, lease-based relay, Celery search/expiration, persisted retries and reconciliation, sequential offers, transactional capacity and assignment, assigned-rider fulfillment and cancellation integration.
- Current database revision and sole source head: `a7f3d91c0b42`. `alembic check`: no new upgrade operations detected. Migration downgrade/re-upgrade tests passed.
- Latest full regression: **208 passed, 0 failed, 0 skipped, 1 reported warning in 145.14s** in the built `tomato-live-api` image without a source bind mount. Includes 13 PostgreSQL dispatch concurrency cases and two real Redis/Celery cases.
- Recovery evidence: natural 30-second expiration and next rider; expired relay claim replayed a delivery without double effects; reconciliation restored a simulated lost published task. A separate live Compose smoke stopped the relay, then stopped the worker, and observed PostgreSQL pending work, Redis queueing, resumed assignment, and completed delivery.
- Pending / limits: no abrupt process-kill or full infrastructure outage drill against the Compose stack; no dense-radius scale benchmark or outbox retention policy. Dispatch reads the full GEO radius to avoid starving farther riders, then checks eligibility in configured batches. Existing rules do not permit cancellation at `READY`. Admin deactivation is rejected while assignments consume capacity.
- No commit or push. Challenge specification unchanged. Exact next action: review the M6 worktree and decide whether to commit it; do not start M7 until requested.
