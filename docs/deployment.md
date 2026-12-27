# Single-VPS deployment runbook

The [public synthetic evaluator](https://tomato-live.sbvdev.tech) serves trusted HTTPS through Caddy. The developer reports a GCE `e2-standard-2` VM in `asia-south1-a` (Mumbai), Ubuntu 24.04 LTS, a 50 GB balanced persistent disk and a static IPv4 address, with no public PostgreSQL or Redis bindings. See [submission evidence](submission.md#release-evidence) for the deployed revision, external checks and their limits. The commands below are for authorized setup or maintenance, not instructions to change the running evaluation deployment.

## Host and configuration

Use a maintained Linux VPS with Docker Engine, Compose v2, persistent storage and reliable time synchronization. An initial rehearsal budget is 4 vCPU and 4–8 GiB RAM, not a production capacity claim. Keep SSH restricted and allow inbound TCP 80/443 to Caddy only. Point the chosen hostname's A record (and AAAA only if reachable) at the VPS. Single-host PostgreSQL and Redis are not high availability; arrange encrypted off-host backups. Managed PostgreSQL and Redis are alternatives but require adapting network, TLS, secrets and health probes.

Use [`deploy/production.env.example`](../deploy/production.env.example) as the schema for a mode-0600 environment file outside the checkout, such as `/etc/tomato-live/production.env`. Use independent random hex values for `POSTGRES_PASSWORD` and `SECRET_KEY`. Compose derives the internal `DATABASE_URL` and `REDIS_URL`. Set `CADDY_SITE` to the real hostname and `APP_IMAGE` to a unique release tag. Never print resolved `docker compose config` or export secrets to logs; use `config --quiet`. Docker administrators can read container environments and must be trusted.

Ordinary production forces `ENABLE_EVAL_ACTORS=false`, even if it is set to `true` in the shell or environment file. For an authorized challenge evaluation, use a separate hostname, project, private environment file and empty data volumes, then add `-f compose.prod.eval.yml` and set `EVAL_DEPLOYMENT_ACK`. The overlay sets `ENABLE_EVAL_ACTORS=true`. Use a separate VPS for simultaneous public production and evaluation with the defaults: two Caddy containers cannot both bind `0.0.0.0:80/443` on one host. An alternative is distinct public IPs with explicit non-overlapping bind addresses and matching DNS. Set the official `PAYMENT_WEBHOOK_SECRET` only in the private evaluation environment; confirm the value and header contract against the original brief before using it publicly. Do not use the evaluator credential on the ordinary production stack. Public access to the unauthenticated actor route is limited to the explicitly authorized synthetic evaluator deployment; disable it after judging. Keep `SUPPORT_AI_ENABLED=false` until the application key, model and spend are explicitly authorized. R2.5.4 targets Gemini free tier through its OpenAI-compatible endpoint by default (`gemini-3.1-flash-lite`, shared Redis limit 12 RPM); daily quota is unconfirmed. The separate [`eval_live_ai.py`](../scripts/eval_live_ai.py) harness runs no-provider preflight, a bounded one-case smoke (at most three outbound requests), or six checks capped at 18 outbound requests with pacing.

## Start and verify

Run from an approved release checkout, not an unreviewed branch. Only Caddy publishes ports. The API, worker and relay wait for the one-shot Alembic migration and healthy dependencies. The relay also reconciles overdue jobs; there is no separate scheduler. Caddy obtains public TLS automatically with working DNS and inbound ports, and streams `text/event-stream` without response buffering or compression.

```bash
dc=(docker compose -p tomato-production --env-file /etc/tomato-live/production.env -f compose.prod.yml)
"${dc[@]}" config --quiet
"${dc[@]}" build migrate
"${dc[@]}" up -d --no-build --wait --wait-timeout 120
"${dc[@]}" ps -a
"${dc[@]}" exec -T api alembic current --check-heads
"${dc[@]}" exec -T api alembic check
```

For authorized verification, use a separate machine and normal certificate validation. `BASE_URL` must be the actual HTTPS origin. The black-box workflow creates synthetic data and requires provider-disabled support fallback and the matching webhook credential supplied via environment. Use it only on an isolated, fallback-configured evaluator. Do not rerun it against the current live-Gemini profile or toggle that profile just to repeat the historical run. The [recorded external command and results](submission.md#evaluator-instructions) are separate from the live smoke.

```bash
(
  set -e
  for path in health ready docs openapi.json; do
    curl --fail --silent --show-error --output /dev/null "$BASE_URL/$path"
  done
  python scripts/eval_workflow.py --api-url "$BASE_URL"
)
```

For loopback rehearsal only, set `CADDY_SITE=localhost`, bind `127.0.0.1`, use distinct ports and a disposable Compose project. Obtain the smoke CA via `docker compose cp` from `caddy:/data/caddy/pki/authorities/local/root.crt`, and pass it to `curl --cacert` or `eval_workflow.py --ca-file`. Never disable TLS verification. Loopback results are not public acceptance evidence.

## Upgrade, backups and rollback

Keep the previous image tag, checkout and private configuration. Take a PostgreSQL backup before upgrading, encrypt it before off-host storage, and periodically verify recovery onto a disposable database. Use restrictive permissions and verify the dump command exits successfully before uploading. The following redirection writes outside the repository; run on the trusted host:

```bash
umask 077
"${dc[@]}" exec -T postgres pg_dump -U tomato -Fc tomato_live > "$BACKUP_PATH"
"${dc[@]}" exec -T postgres pg_restore --list < "$BACKUP_PATH" > /dev/null
```

For a schema-changing upgrade, stop Caddy and the application writers, leave PostgreSQL up, and back up. With the new release environment, build the new tag and remove the stopped `migrate` container. Start application services without Caddy, then check migrations and internal readiness before reopening ingress:

```bash
"${dc[@]}" stop caddy api worker outbox-relay
# Take the backup above before continuing with the new release environment.
"${dc[@]}" build migrate
"${dc[@]}" rm -f migrate
"${dc[@]}" up -d --no-build --wait --wait-timeout 120 api worker outbox-relay
"${dc[@]}" exec -T api alembic current --check-heads
"${dc[@]}" exec -T api alembic check
"${dc[@]}" ps -a
# Only after those checks pass:
"${dc[@]}" up -d --no-build --wait caddy
```

Run the external probes after opening ingress. Rehearse the full synthetic workflow on a separate evaluator stack, not the production database. Roll back only to a binary compatible with the current schema. With no schema change, restore the previous `APP_IMAGE` and configuration and recreate services using `up -d --no-build --wait`. For a restore rehearsal, load the backup into a new database on an isolated PostgreSQL instance (never the live database):

```bash
# restore_dc is the Compose command for the isolated restore stack.
"${restore_dc[@]}" exec -T postgres createdb -U tomato tomato_restore
"${restore_dc[@]}" exec -T postgres pg_restore -U tomato --exit-on-error \
  -d tomato_restore < "$BACKUP_PATH"
"${restore_dc[@]}" exec -T postgres psql -U tomato -d tomato_restore \
  -c 'SELECT version_num FROM alembic_version;'
```

Check the restored revision and data before an approved switch-over. Writes after that backup require reconciliation. Never use `down --volumes` on a real deployment.

Rotate the JWT secret and recreate the API; all existing tokens become invalid. Coordinate webhook secret rotation with its sender because the app accepts one secret at a time. Rotate the active support provider credential at the provider, update the private file, recreate the API and revoke the old credential. For PostgreSQL, changing `POSTGRES_PASSWORD` alone does not rotate an existing role: change it through a trusted interactive `psql` session (`\password tomato`), update the file and recreate clients in a maintenance window.

## Monitoring and recovery

Alert on external `/ready` failures, certificate expiry, disk saturation, memory pressure, database/Redis errors, and growing or old due outbox rows. `/health` is liveness only. The relay's container probe verifies dependencies, not backlog freshness. Use these read-only inspections after a failure:

```bash
"${dc[@]}" ps -a
"${dc[@]}" logs --since 15m --tail 200 api worker outbox-relay caddy
"${dc[@]}" exec -T worker celery -A app.workers.celery_app:celery_app inspect ping
"${dc[@]}" exec -T redis redis-cli LLEN celery
"${dc[@]}" exec -T postgres psql -U tomato -d tomato_live -c \
  "SELECT status, count(*), min(created_at) AS oldest FROM outbox_events WHERE status <> 'PUBLISHED' GROUP BY status;"
```

Queue length is not the number of running or unacknowledged tasks. Restore dependencies first, then restart the worker or relay with `"${dc[@]}" restart worker outbox-relay` if needed. Check active jobs again after at least the lease and reconciliation windows. Do not clear Redis queues, delete claims or edit assignment state as a first response. PostgreSQL preserves authoritative workflow and outbox state; Redis AOF preserves broker/location data across ordinary restarts, and reconciliation recovers due work if a delivery is lost. Riders must reping if live location data was lost. Check the [recovery evidence](development-checkpoint.md#m9-verification) for measured local timings, not availability guarantees.
