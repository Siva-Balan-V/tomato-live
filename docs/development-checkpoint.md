# Development checkpoint

## R5 release status

| Milestone | Status and evidence |
| --- | --- |
| M1–M10 | Development complete. The sections below preserve the verification and constraints recorded at each milestone. |
| R1–R3 | Completed per developer release status: release preparation, local acceptance and public rollout. [Local acceptance](manual-acceptance-report.md) recorded 384 passing tests, zero failed or skipped, and 27/27 OpenAPI operation coverage in Bruno. |
| R4.1 | External functional acceptance passed. The inspected log contains both harness PASS markers; the developer reported exit code `0`. An initial payment webhook `401` was resolved by installing the challenge-issued environment value and recreating the API container. The retest passed without any application code change. |
| R4.2 | The developer reported the external Gemini smoke passed six assertions in one case (exit code `0`): `llm_tool_calling`, `get_order_status`, grounded `PLACED`. No claim of full six-case evaluation or independent provider trace verification. |
| R5 | Documentation and submission preparation. Public read-only endpoint probes returned `200`; [hosted CI](https://github.com/Siva-Balan-V/tomato-live/actions/runs/51983680398) succeeded on the deployed commit `278d00e8e10b6c968064dfacbb486807caad4994`. R5 does not change the deployment. |

See [release evidence](submission.md#release-evidence) and the [submission checklist](submission.md#submission-checklist). The R5 addendum records the [official brief](challenge-specification.md), [traceability and scoring audit](evaluation-compliance.md), and [technical walkthrough](technical-walkthrough.md). The portal later supplied a December 21, 2026 midnight cutoff; the repository creation timestamp is after that cutoff in UTC and IST. The official evaluator result remains unverified. The rest of this file is historical; earlier branch tips and pending gates describe the status at the time, not current rollout status.

## M10 audit

- Local baseline `a6be9d558763775e6f3db85a3e490cb8f29d8599`: 357 passed, zero failed or skipped. Public GitHub repository: `https://github.com/Siva-Balan-V/tomato-live`, created `2026-12-21T07:41:23Z`; default branch `master` still points to `2efdb421487bb9b7b3e089aa7ae487061a998340`. No hosted Actions runs found.
- Original brief and unlock timestamp unavailable. Timing, original mandatory and bonus coverage, and final submission fields cannot be certified against the reconstructed specification alone. No public deployment or paid provider verification authorized.
- The subsequent local preparation and verification are recorded below. Do not commit, push, deploy, or provision resources without explicit authorization.

## M10 deployment preparation and external gates

- `compose.prod.yml` provides Caddy, a migration gate, FastAPI, Celery, the outbox relay/reconciler, PostgreSQL and Redis. Only Caddy publishes ports. `compose.prod.eval.yml` explicitly enables synthetic actor provisioning for a separate deployment; ordinary production keeps it disabled. Deployment and rollback commands are in [the runbook](deployment.md).
- Final local image: **367 passed, 0 failed, 0 skipped** in 189.06 seconds. A full black-box workflow passed through certificate-verified loopback Caddy TLS with the evaluation overlay; `/health`, `/ready`, `/docs`, and `/openapi.json` responded. Real worker, relay, dispatch, payment with a disposable secret, assignment capacity, SSE and support fallback were exercised. Ordinary production returned 404 for eval provisioning in the separate base-stack smoke. This is not a public TLS or official evaluator run.
- Alembic remains at `a7f3d91c0b42`, single head, no drift. A disposable PostgreSQL dump restored into a separate database at that revision with three delivered orders. The drill does not establish production restore time or recovery objectives.
- Replaced `python-jose` with `PyJWT==2.15.1`, removed `ecdsa` and unused transitive crypto packages, and retained HS256-only validation. The two M9 advisory packages are no longer installed. `pip check` and `pip-audit --disable-pip --no-deps -r requirements.txt` passed in the isolated image; the latter reported no known vulnerabilities for the pinned Python requirements, not the operating system images. Targeted Git-history secret-pattern and artifact-path checks found no matches other than committed environment templates; this is not proof that all secret formats are absent.
- External verification is blocked until the original brief and unlock timestamp are provided, the official webhook setting and evaluator are confirmed, and the user authorizes a push and the specific VPS/hostname. Live AI additionally requires a separate application key, provider/model confirmation, and explicit approval of the bounded request count and spend. The local M10 release does not establish a public URL, hosted CI result, live model result or official acceptance.

## M10 release review

- Rebuilt the release image: **367 passed, 0 failed, 0 skipped**, one reported warning in 184.34 seconds. Alembic current/head are `a7f3d91c0b42` with no drift. `pip check` and the pinned Python requirements audit passed; OS and image layers were not scanned.
- Verified the production Compose flag stays off with a contrary shell value, the evaluator overlay requires an explicit acknowledgment, and PostgreSQL, Redis and the direct API have no published ports. Runbook corrections keep ingress stopped until internal upgrade checks pass, fail the public smoke on the first failed probe, and separate public evaluator bindings from ordinary production.

Current milestone: M9 local evaluator compatibility, load and recovery verification. M8 is committed at `eeb69ba`; the committed baseline was 340 tests (the earlier M8 run was 337). M9 adds no migration. Official evaluator and paid live-model acceptance remain blocked pending the required access and authorization.

## M9 verification

- Contracts: gated, default-off `POST /api/eval/actors` provisions usable actor IDs, JWTs and menus. The public HTTP harness passed on isolated Compose with real workers and relay, including real offer expiry, next-rider selection, concurrent capacity, tracker reconnect, and grounded fallback. `/docs` returned 200. Payment was signed with an injected disposable secret, not the challenge's actual secret.
- Regression: initial M9 run 355 passed; final review run **357 passed, 0 failed, 0 skipped**, 1 reported warning in 182.30 seconds, in a Docker image without a source mount. CI workflow commands and skip gates were checked locally; hosted CI did not run. Source and database migration head are `a7f3d91c0b42`, with no drift.
- Load: two local runs each delivered 200/200 orders for 100 riders, 20 customers, two restaurants, capacity two, five-second pings, 32 client slots and 24 concurrent tracking streams. The timed run (`e3ccd6d78cec4503b43e3751bcc01d63`) took 161.541 seconds including run preflight (about 1.24 assignments/s over elapsed time). Both scoped SQL audits reported zero violations. The timed run observed 228 expired offers and 228 retry events, 3,226 successful pings and 10 successful fallback support checks. Two selected offers were intentionally ignored; all five paused riders resumed. The first run also observed six handled `409` acceptance races. No unexpected request errors were recorded; polls cancelled at workload shutdown are not counted as successful HTTP responses.

| Timed run latency (ms) | P50 | P95 | P99 |
| --- | ---: | ---: | ---: |
| Create order | 264.61 | 667.38 | 775.70 |
| Signed payment webhook | 149.46 | 297.49 | 335.68 |
| READY to first offer observed | 5721.14 | 7725.55 | 8123.51 |
| Accept offer | 58.06 | 203.36 | 252.51 |
| Rider location ingestion | 126.65 | 416.30 | 585.40 |
| Location request start to SSE | 285.86 | 714.33 | 930.29 |
| Pickup request start to SSE | 109.96 | 393.64 | 409.47 |
| Delivery request start to SSE | 44.28 | 107.87 | 109.72 |

- Benchmark context: local Linux Docker host reported 8 CPUs and approximately 6.5 GiB RAM; Python 3.12.16, two API processes and a Celery concurrency of four. Location SSE latency matches 60 observed frames to simulator pings and includes client queueing; unobserved/coalesced updates have no latency sample. All 24 streams saw location changes, terminal state and EOF; client active count returned to zero. DB query pressure was not independently profiled; existing query-budget tests and short snapshot sessions remain in place. Batch provisioning avoids the old per-actor admin/login fanout; no initialization failures were observed, but the M5 concurrency timeout was not reproduced under identical conditions. P95 first offer remained 7–8 seconds under this workload; polling is included, and no numeric official cutoff or 50,000 orders/day claim is established.
- Recovery: isolated SIGKILL relay claim replay observed in 60.030 s; worker reconciliation in 32.916 s (not broker redelivery); Redis interruption recovered in 3.437 s, PostgreSQL in 4.978 s. These are individual drills, not a guarantee under combined faults. The relay also has bounded retention for old published terminal/resolved events, with pending and claimed work excluded.
- Final artifact review: SQL READY-to-first-persisted-offer P50/P95/P99 was 2.324/3.653/3.696 s on the first run and 2.279/3.986/4.018 s on the timed run (200 orders each; discrete percentiles). These subtract stored `ready_at` from the first stored offer time and include possible app/DB clock skew. Client observation begins at client request start and additionally includes queueing, HTTP and polling; do not subtract aggregate percentiles to infer polling latency.
- Expiration attribution on the timed run, joining by offer ID: 130 expired offers had an `offline_deferred` action, 2 were `ignored`, and 96 were observed but not attempted. The latter are consistent with client-side capacity gating and scheduling; the report did not record the exact skip reason. No expiry in that run was attributed to a recorded acceptance conflict. Retry requests were counted independently in the database; both counts were 228. Final review rejects non-`DELIVERED` terminal frames in the simulator and requires outbox records for fresh dispatches/offers in the audit. Both saved runs passed the stricter audit.
- Security: checkout accepts one-character keys and rejects oversize streamed webhook bodies before full buffering. See [dependency risk review](evaluation-compliance.md#dependency-risk-review). The retention policy deliberately keeps active-workflow events; a permanently waiting READY order can accumulate published retry history. Monitor backlog and review safe superseded-event retention before public deployment. Rate limiting, surge scoring and route-aware batching are deferred.
- Exact next action: obtain the original brief, official evaluator and webhook configuration; separately authorize the application key and live provider test. Official execution, live tool calling, public HTTPS deployment and hosted GitHub Actions CI remain pending. Do not claim final acceptance or production readiness. Do not start M10 automatically.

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
