# Tomato Live submission

**India AI Open, Round 2, organized by AccioJob.** Tomato Live is the Order Dispatch and Live Tracking Backend problem for the Software Engineer (Backend) track at the Build level. The synthetic evaluator is publicly deployed. The repository's external functional harness and a separate live Gemini smoke passed. Neither is a verdict from the official evaluator.

| Field | Value |
| --- | --- |
| Source | [Siva-Balan-V/tomato-live](https://github.com/Siva-Balan-V/tomato-live) |
| Public backend | [tomato-live.sbvdev.tech](https://tomato-live.sbvdev.tech) |
| API documentation | [Swagger UI](https://tomato-live.sbvdev.tech/docs) · [OpenAPI JSON](https://tomato-live.sbvdev.tech/openapi.json) |
| Service status | [Health](https://tomato-live.sbvdev.tech/health) · [Readiness](https://tomato-live.sbvdev.tech/ready) |
| Deployed application | [`278d00e8e10b6c968064dfacbb486807caad4994`](https://github.com/Siva-Balan-V/tomato-live/commit/278d00e8e10b6c968064dfacbb486807caad4994), as reported by the deployer; API schema version `0.1.0` |
| R5 documentation | Documentation-only revision prepared separately from the deployed application; it does not require a redeploy |
| Infrastructure (deployer-reported) | Google Compute Engine `asia-south1-a` (Mumbai), `e2-standard-2` (2 vCPU, 8 GB), Ubuntu 24.04 LTS, 50 GB balanced persistent disk, static public IPv4, Caddy with trusted HTTPS. PostgreSQL and Redis are not publicly exposed. |

## Technical walkthrough

FastAPI is a modular monolith backed by PostgreSQL 16 and Redis 7. PostgreSQL is authoritative for order history, payment confirmation, assignments, and outbox work. A relay publishes due work to Celery; workers use Redis GEO and fresh heartbeats plus database eligibility and capacity checks. Caddy terminates HTTPS without buffering the SSE stream. See the [architecture diagram](../README.md#architecture), [endpoint reference](../README.md#endpoint-reference), and [API contracts](api-contracts.md).

| Requirement area | Implementation and evidence |
| --- | --- |
| Foundation, authentication, roles, catalog | Health/readiness, JWT customer/restaurant/rider/admin roles, scoped catalog and admin operations. Local regression, public read probes, and [Bruno manual acceptance](manual-acceptance-report.md). |
| Order consistency | Idempotency keys, priced item snapshots, and guarded state transitions. External functional harness covered conflicting retries and concurrent replay. |
| Payment | Timestamped raw-body HMAC, exact total verification, persistent event replay protection. External harness passed after injecting the challenge-issued verifier setting. No actual settlement/refunds. |
| Dispatch, location, capacity | Paid `READY` transaction creates a job and outbox event; leased publication and reconciliation recover stalled work. Fresh GEO candidates, 30-second offers, concurrency-safe capacity/assignment. The external harness covered natural expiry, reassignment, duplicate acceptance and cross-order capacity/release. |
| Tracking | Owner-only SSE, location freshness, distance-based ETA and terminal EOF. External functional harness covered fulfillment and stream behavior. |
| AI support | Fact-grounded tools and deterministic fallback. External fallback checks passed; a separate one-case public Gemini smoke passed per developer evidence. |

See the [official problem statement](challenge-specification.md), [requirement traceability and scoring audit](evaluation-compliance.md#official-requirement-traceability), and [technical walkthrough](technical-walkthrough.md). The earlier [reconstructed specification](challenge-specification-reconstructed.md) is historical only.

## Evaluator instructions

Follow the [public evaluator quick-start](../README.md#evaluator-quick-start) for actual request bodies, roles, signed webhook format and the complete order/dispatch/tracking flow. Provision synthetic actors only. Do not publish tokens or the challenge-issued webhook credential. The unauthenticated actor endpoint is intentionally enabled for judging and should be disabled afterward. Ordinary production keeps it off.

The external client invoked the repository harness as follows, with `PAYMENT_WEBHOOK_SECRET` supplied privately:

```bash
python -u scripts/eval_workflow.py \
  --api-url https://tomato-live.sbvdev.tech \
  --dispatch-timeout 120 \
  --event-timeout 30
```

This is the recorded invocation, not a recommendation to rerun it on the current live-AI profile: it creates synthetic data and asserts `source: fallback` for supported questions. Reproduce it on a disposable, fallback-configured environment using the [local evaluation guide](../README.md#isolated-evaluation-m9). The public live Gemini smoke was a separate test; do not make additional live requests without authorization.

## Release evidence

| Check | Evidence and provenance |
| --- | --- |
| Public HTTPS (R5, read-only) | `/health`, `/ready`, `/docs` and `/openapi.json` independently returned HTTP `200` with normal TLS verification. Readiness reported PostgreSQL and Redis healthy; the schema has 25 paths and 27 operations. HTTP probes do not attest the image SHA, VM configuration, or firewall rules. |
| Hosted CI (R5) | [GitHub Actions run 51983680398](https://github.com/Siva-Balan-V/tomato-live/actions/runs/51983680398) succeeded on the deployed SHA; the Docker build and dependencies/migrations/full test suite steps passed. This is independent of the external harness. |
| Local regression and manual acceptance | [R2.5.8 local evidence](manual-acceptance-report.md): 384 passed, zero failed or skipped, on isolated PostgreSQL/Redis; Alembic head `a7f3d91c0b42` with no detected drift; 101 Bruno requests cover 27/27 operations. The developer confirmed 13 modules, 34 core checkpoints and 10 Negative Testing requests. |
| Historical load and recovery | [M9 local benchmarks and drills](development-checkpoint.md#m9-verification): two local 200-order runs and isolated recovery checks. These were not tests of the cloud VM or evidence of 50,000 orders/day. |
| Pre-submission live link | Swagger rendered in a fresh headless Chrome incognito context without signing in or calling application endpoints. Normal TLS validation succeeded for `/health`, `/ready`, `/docs` and `/openapi.json`, all HTTP `200`; the bare `/` returned `404`. |
| Pre-submission contracts | The public and locally generated OpenAPI documents matched. Required route methods, actor and offer fields, `Idempotency-Key`, SSE media type and the webhook header were verified without mutating data. The official brief requires grounded tool use but does not prescribe tool identifiers; the existing names are listed in [ARCHITECTURE.md](../ARCHITECTURE.md#ai-support). |

### R4.1 external functional acceptance

The inspected `/tmp/tomato-external-evaluation.log` contains both harness success markers:

```text
PASS: order idempotency, signed mock payment, 30s worker expiry, duplicate acceptance, SSE, support
PASS: concurrent cross-order capacity and release after delivery
```

The developer reported exit code `0`. The first attempt returned payment webhook HTTP `401`; the challenge-issued credential was set in the deployment environment, the API container was recreated, and the harness passed on retry. This was a configuration correction, not a code change. The log confirms the success markers, not the earlier failure or process exit code. This is external functional acceptance against public HTTPS, not an official evaluator run.

### R4.2 live Gemini smoke

The developer verified `SUPPORT_AI_ENABLED=true`, `SUPPORT_AI_PROVIDER=gemini`, `SUPPORT_AI_MODEL=gemini-3.1-flash-lite`, `SUPPORT_AI_GEMINI_MAX_REQUESTS_PER_MINUTE=12`, and `ENABLE_EVAL_ACTORS=true`; the API key was configured and the challenge webhook credential matched. No credential values are recorded.

Reported public smoke: readiness, actor provisioning, restaurant discovery and menu discovery each returned `200`; checkout returned `201` for a synthetic `PLACED / PENDING` order totaling `12.50`; support returned `200` to “What is the current status of my order?” The answer was “Your order was placed and has not been accepted yet.” The response reported `source: llm_tool_calling`, `get_order_status`, and grounded status `PLACED`.

All six **assertions in this one smoke** passed: correct order, nonempty answer, live tool-calling source, expected tool, tools/facts consistency, and grounded status. The developer reported `SUCCESS: LIVE GEMINI SMOKE TEST PASSED`, exit code `0`. This is not the six-case live AI suite or independent provider trace verification.

## Known limitations

- Single-host synthetic evaluator; no cloud load or HA claim. SSE sends current snapshots, not durable replay, and ETA is approximate.
- Support is single-turn and limited to stored facts; provider availability and quota can trigger fallback. No full live suite or cost/quality guarantee.
- GitHub confirms the repository is public and was created at `2026-12-21T07:41:23Z` (`13:11:23` IST). That is after the portal's December 21, 2026 midnight cutoff under either UTC or IST; the supplied cutoff does not specify a timezone. No official evaluator verdict or result for 100 riders and 300 orders in two minutes is recorded. See the [scoring audit](evaluation-compliance.md#official-scoring-checklist) for implementation discrepancies.

## Submission checklist

- [x] Public HTTPS evaluator, Swagger and OpenAPI accessible; deployed application SHA recorded separately.
- [x] External functional harness passed; separate public live Gemini smoke reported passed.
- [x] Local regression, migration evidence, Bruno coverage and hosted CI recorded.
- [x] Document synthetic-only actor provisioning and post-judging shutdown of the public actor route.
- [x] Record the organizer-supplied brief and verify public repository visibility.
- [x] Record the portal's creation cutoff, verify the repository creation timestamp, and document the [README](../README.md) and root [architecture](../ARCHITECTURE.md) requirements.
- [ ] Confirm the portal's final URL fields and evaluator access before submitting. The links lock after submission. Use [Swagger UI](https://tomato-live.sbvdev.tech/docs) for a browser-facing live link if the portal accepts a path; the bare API origin returns `404` at `/`.
- [ ] Keep the deployment operational through January 31, 2027. A current health check does not establish future availability.
- [ ] Obtain and record an official evaluator verdict if required; submit through the official channel.
