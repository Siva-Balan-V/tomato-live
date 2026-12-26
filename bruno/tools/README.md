# Offline Bruno verification

From the repository root, install the locked Node dependencies once (Node 22 or
later). The verifier itself needs no network. `npm ci --offline` also works if
the package tarballs are already cached.

```sh
npm --prefix bruno/tools ci --ignore-scripts --no-audit --no-fund
PYTHON="$PWD/.venv/bin/python" npm --prefix bruno/tools run verify
```

Use the Python environment with the repository's `requirements.txt` installed.
The verifier calls the current FastAPI app's `app.openapi()` directly, with a
clean environment, an empty working directory, synthetic settings and socket
access blocked. It does not start ASGI, import the repo `.env`, or need any
credentials. To compare against a deployed revision instead, use an existing
OpenAPI 3.1 JSON export: `npm --prefix bruno/tools run verify -- --openapi /absolute/path/to/openapi.json`.
No OpenAPI URL or business API is fetched.

Use `--write-coverage` to regenerate [`COVERAGE.md`](../COVERAGE.md) after a
change. Without that flag, the verifier fails if the matrix is stale. Use
`--partial` only during the infrastructure handoff: it relaxes missing
collection metadata, absent environment files and the two infrastructure
operations. It does not relax malformed files or undeclared references in
environments that exist.

- `.bru` requests, folders, collection settings and environments are parsed
  with the same official `@usebruno/lang` version as Bruno CLI 4.4.0. Inline
  scripts, tests and standalone JavaScript are syntax-checked, never executed.
- Variable checks cover interpolation and literal `bru.getVar`/`getEnvVar`
  reads against declared variables or runtime producers. Known optional inputs
  are reported when absent; known credentials must be marked secret if declared.
  Values are not printed or used as JSON fixtures. This is a declaration check,
  not proof of runtime initialization, ordering, or computed variable names.
- Static JSON bodies use synthetic replacements and Draft 2020-12 validation
  against the OpenAPI request schema. Named schema negatives must still fail
  for the specified reason. Script-generated bodies (admin login, payment
  webhooks, and Gemini smoke) are counted separately; they are not exercised.
- Coverage is method/path matching, not proof of auth, query/header semantics,
  status assertions, script sandbox support, wire compatibility or side effects.
  The helper that sends rider pings is not executed.
