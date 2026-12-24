# Tomato Live M10 Submission

**Status: draft for review.** Local M9 verification is recorded below. This is not a final submission or a claim of official acceptance, public deployment, or production readiness.

| Field | Recorded value |
| --- | --- |
| Public source repository | [Siva-Balan-V/tomato-live](https://github.com/Siva-Balan-V/tomato-live) |
| GitHub creation time | `2026-12-21T07:41:23Z` |
| Confirmed remote `master` | `2efdb42`; does not contain the verified local M9 baseline |
| Verified local baseline | M9 `a6be9d5`: 357 passed, 0 failed, 0 skipped in Docker |
| M10 release commit | Resolve the local `feat(deployment): prepare production infrastructure and release verification` commit before an authorized rollout. It has not been published. |
| Hosted CI | No hosted GitHub Actions runs confirmed; the [workflow](../.github/workflows/ci.yml) was checked locally at M9 |
| Public deployment URL | None available; see the [single-VPS deployment guide](deployment.md) for the separate deployment work |
| Public Swagger URL | Not verified; expected path is `/docs` on the verified HTTPS origin |
| Original brief, unlock timestamp, and authoritative good-to-have criteria | Not supplied; submission timing, mandatory and bonus coverage, and required submission fields cannot be certified |

## Technical Walkthrough

Start with the [runtime diagram](architecture.md#2-runtime-components), [complete endpoint table](../README.md#endpoint-reference), and [API contracts](api-contracts.md). The [local evaluation instructions](../README.md#isolated-evaluation-m9) run the black-box workflow on a disposable Compose stack, not the public deployment.

1. [Checkout and state machine](architecture.md#6-key-workflows): A customer submits an order with `Idempotency-Key`. PostgreSQL commits the order, priced item snapshots, initial history, and replay record together. An equivalent retry returns the original response; a conflicting reuse is rejected.
2. [Payment](../README.md#payment-webhooks-m4): The signed mock webhook verifies the raw body and exact amount and records confirmation idempotently. Payment does not advance the order status; the owning restaurant accepts and readies the paid order. A paid cancellation can flag a refund for reconciliation, but no funds are transferred or refunded.
3. [Dispatch and fulfillment](architecture.md#82-dispatch-and-assignment-m6): Paid `READY` commits a job and outbox event together. The relay publishes to Celery, and the worker uses Redis GEO and freshness data with PostgreSQL eligibility checks. Offers expire after 30 seconds; row locks make acceptance capacity-safe, and only the assigned rider can pick up and deliver.
4. [Tracking](architecture.md#83-live-order-tracking-m7) and [support](architecture.md#84-customer-support-m8): The owning customer gets SSE snapshots with fresh rider coordinates and a distance-based ETA, or can ask a single-turn question answered from stored facts. Support has a deterministic fallback; live paid model tool calling has not been verified.

## Local Evidence and Benchmarks

| Evidence | Recorded result |
| --- | --- |
| [M9 regression and black-box run](development-checkpoint.md#m9-verification) | 357 passed, zero failures or skips; one migration head, no drift. End-to-end HTTP/SSE ran against real PostgreSQL, Redis, Celery, and the outbox relay with signed mock payments and paid AI disabled. |
| [M9 load and latency percentiles](development-checkpoint.md#m9-verification) | Two local runs each delivered 200/200 orders with 100 riders, 24 SSE streams reaching terminal state and EOF, no unexpected errors, and no violations in the scoped SQL audits. The timed run took 161.541 s including preflight. See the linked table for P50/P95/P99 and the distinction between client-observed and persisted offer latency. |
| [M5 rider heartbeat benchmark](../README.md#rider-simulator) | Local 100-rider run: 1,200/1,200 successful first-attempt pings at 20 requests/s, p95 390.72 ms, with bounded client concurrency. The earlier initialization timeouts are documented alongside the result. |
| [M9 recovery drills](development-checkpoint.md#m9-verification) | Observed approximately 60 s for relay lease recovery, 33 s for worker reconciliation, 3.4 s for Redis recovery, and 5.0 s for PostgreSQL recovery in separate isolated drills. |

These are local observations, not production capacity or availability guarantees, sustained-load targets, or official evaluator results. The [evaluation compliance matrix](evaluation-compliance.md) maps implementation and evidence against the [reconstructed specification](challenge-specification.md), not the missing original brief.

## Verified

- [x] Public repository URL, creation timestamp, and remote `master` revision confirmed; the tested revision is local and distinct from the public branch tip.
- [x] Local M9 Docker regression, migration checks, black-box workflow, simulations, SQL audits, and isolated recovery drills recorded at `a6be9d5`.
- [x] M10 endpoint reference checked against generated OpenAPI and the registered FastAPI documentation routes; architecture, walkthrough, and benchmark evidence linked.
- [x] Single-VPS configuration passed local Caddy TLS and end-to-end SSE smoke; 367 Docker tests passed. The historical JWT dependency advisories were addressed by removing the affected packages; see the [dependency review](evaluation-compliance.md#dependency-risk-review).

## Pending or Blocked

- [ ] Obtain the original brief, unlock timestamp, authoritative good-to-have criteria, and final submission instructions. Verify timing and required/bonus coverage before claiming compliance.
- [ ] Publish the intended submission revision with authorization, confirm the public branch tip, and record a hosted CI result. Local checks do not substitute for a hosted run.
- [ ] Public HTTPS rollout, public smoke, and actual deployment URL are pending.
- [ ] Obtain the official evaluator and challenge webhook secret via authorized channels, run the official evaluation, and record the result. The local harness and disposable secret do not establish official compatibility.
- [ ] Obtain a separately authorized application key and explicit permission for paid calls, then run the live AI acceptance harness and record its results. Mocked provider and fallback checks are not live acceptance.
