# Operations and release runbook

## Scope

Railify ships a bounded static graph, synthetic history, and no controlled-data
provider. It is decision support, not dispatch control.

## Release checks

```powershell
uv sync --all-groups --frozen
uv run ruff check .
uv run mypy app
uv run pytest
uv run python scripts/build_graph_snapshot.py
uv run python scripts/benchmark_route_api.py --runs 100
uv run pip-audit
Set-Location frontend
npm.cmd ci
npm.cmd run lint
npm.cmd run build
Set-Location ..
docker compose config --quiet
docker build -t railify:release .
```

The CI workflow scans the complete reachable Git history with an immutable-pinned
Gitleaks action before the build job. Treat a finding as a release blocker: revoke or rotate the
credential outside the repository, remove it from the current state and any
required reachable history under an approved incident process, then rerun CI.
The scan does not replace secret management, deployment access controls, or
independent security review.

Run browser route and station smoke plus an axe-core audit against the built
image before publishing. For a static-only Alpha, set both derived input paths
to `none` and confirm analytics, forecast, and scenario endpoints report `503`
while `/api/health`, `/api/ready`, routing, and station evidence remain usable.
When derived inputs are enabled, include analytics and scenario smoke as well.
Confirm the operations endpoints and security headers from the deployed
hostname.

Capture machine-readable live release evidence:

```powershell
uv run python scripts/verify_deployment.py `
  --base-url https://railify.example `
  --expected-dataset-id india-approved `
  --expected-graph-checksum "<checksum from approved build>"
```

Production verification refuses HTTP, local deployment mode, synthetic inputs,
dataset/checksum drift, non-200 health/readiness/graph/homepage responses, and
missing CSP, permissions, referrer, MIME, frame, or HSTS headers. Save emitted
JSON with release records. `--allow-local` exists only for local smoke proof.

## Two deployment profiles (`compose.yaml` + `compose.prod.yaml` + `deploy/Caddyfile`)

Railify ships two hardened Docker Compose profiles (`read_only: true`, non-root
user, `cap_drop: [ALL]`, `no-new-privileges:true`, `/tmp` tmpfs):

1. **`sqlite-lite` profile (single-node lean VPS):** Runs
   `RAILIFY_RUNTIME_BACKEND=national_sqlite` (`--workers 1`, `mem_limit: 512m`)
   with `data/local/railify-national.db`, `data/local/india-rail.pmtiles`, and
   `data/phase5/usbrl-terrain.sqlite` mounted read-only behind Caddy
   (`deploy/Caddyfile`):
   ```powershell
   $env:RAILIFY_ALLOWED_HOSTS = "railify.example"
   $env:RAILIFY_SITE_ADDRESS = "railify.example"
   docker compose -f compose.yaml -f compose.prod.yaml --profile sqlite-lite up -d --build
   ```
2. **`postgres` profile (multi-worker PostGIS):** Starts
   `postgis/postgis:17-3.5`, runs `alembic upgrade head`, coordinates sweeps via
   `SweeperLeaseManager` (`sweeper_leases` table), and runs multiple Uvicorn
   workers behind Caddy:
   ```powershell
   $env:RAILIFY_ALLOWED_HOSTS = "railify.example"
   $env:RAILIFY_SITE_ADDRESS = "railify.example"
   $env:RAILIFY_POSTGRES_PASSWORD = "<strong-secret>"
   $env:RAILIFY_DATABASE_URL = "postgresql+psycopg://railify:<strong-secret>@database:5432/railify"
   docker compose -f compose.yaml -f compose.prod.yaml --profile postgres up -d --build
   # Idempotently bulk-load national data into PostGIS:
   uv run python scripts/load_national_to_postgres.py --run-migrations
   ```

Validate all Compose configurations:
```powershell
docker compose config --quiet
docker compose --profile sqlite-lite config --quiet
docker compose --profile postgres config --quiet
```

`deploy/Caddyfile` enforces HSTS, CSP, `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, preserves
HTTP `Range` / `206 Partial Content` without proxy gzip on
`/api/tiles/india-rail.pmtiles` and `/api/terrain/*`, and **blocks `/api/metrics`
unconditionally at the public edge** (internal Prometheus scrapes
`http://railify:8000/api/metrics` directly over the Docker network, where
FastAPI also enforces its internal-CIDR + `X-Forwarded-For` guard). Both Caddy
and FastAPI (`RAILIFY_TRUSTED_PROXIES=172.29.0.0/24`) extract `X-Forwarded-For`
strictly from trusted internal proxy hops.

## Live junction-board adapter configuration

`HttpJunctionBoardProvider` is disabled by default
(`RAILIFY_LIVE_JUNCTION_HTTP_ENABLED=false`). When enabling against an approved
upstream feed:

- `RAILIFY_LIVE_JUNCTION_HTTP_ENABLED=true`
- `RAILIFY_LIVE_JUNCTION_BASE_URL=https://boards.approved.example`
- `RAILIFY_LIVE_JUNCTION_ADAPTER=railify_standard_v1` (strict Pydantic schema)
- `RAILIFY_LIVE_JUNCTION_AUTH_HEADER=Authorization` (optional)
- `RAILIFY_LIVE_JUNCTION_API_KEY=<secret>` (injected via env/secret manager;
  strictly redacted from logs, metrics, `repr()`, and error payloads)
- `RAILIFY_SWEEPER_ENABLED=true`
- `RAILIFY_SWEEPER_BATCH_SIZE=4` (rotates across top Indian Railways hubs:
  `NDLS`, `CNB`, `PRYJ`, `HWH`, `CSMT`, `SBC`, `MAS`, `SVDK`, `BZA`, `BRC`,
  `PUNE`, `LKO`)
- `RAILIFY_SWEEPER_INTERVAL_SECONDS=300`
- `RAILIFY_SWEEPER_LEASE_TTL_SECONDS=120`

Upstream failures trigger exponential backoff (`RetryPolicy`) and trip the
per-source `CircuitBreaker` (`sweeper_state: degraded_circuit_open` on `/readyz`
and `/api/radar/pulse`), gracefully falling back to historical/schedule tiers
with zero API downtime. In-memory `run_events` are evicted on a rolling 48-hour
window to keep RSS under `300 MB`.

## Automated post-deploy smoke verification

```powershell
uv run python scripts/verify_deployment.py `
  --base-url https://railify.example `
  --expected-provenance real_timetable `
  --verify-metrics-blocked
```

Optionally pass `--expected-dataset-id` and `--expected-graph-checksum` to also
assert `/api/ready` and `/api/graph` checksum identity. Use `--allow-local` only
for local HTTP smoke checks.

## Observability and pilot SLOs

Scrape `GET /api/metrics` only from the monitoring network. The endpoint has no
application credential and must not be exposed as a substitute for edge access
control. Metrics use bounded labels and contain no request path, query value,
client identity, or railway payload. Structured logs provide method, path,
status, and duration without query values.

Pilot targets after deployment:

- monthly API availability at least 99.5%, excluding recorded maintenance;
- p95 declared-route response below two seconds on the deployed approved
  dataset and hardware;
- 5xx response rate below 1% over five minutes;
- readiness failure, graph-checksum drift, or an enabled connector becoming
  stale/unavailable alerts the maintainer.

These are targets until deployed monitoring records evidence. The local
fixture benchmark does not prove production SLO attainment.

## Production mode

Set `RAILIFY_DEPLOYMENT_MODE=production`, list only deployed hostnames in
`RAILIFY_ALLOWED_HOSTS`, and configure approved graph, history, and forecast
paths. Production startup fails closed unless the graph manifest has
`use_scope: operational`, a non-empty `approval_reference`, and every configured
dataset declares `synthetic: false`. Production responses add HSTS; TLS must
still terminate at the approved edge.

The Compose service runs read-only, drops Linux capabilities, enables
`no-new-privileges`, and keeps only `/tmp` writable. Validate the resolved
configuration with `docker compose config --quiet`. Set `RAILIFY_DATA_DIR` to
the host directory containing reviewed non-committed inputs; Compose mounts it
read-only at `/app/data/local`.

## Backup and restore

Back up PostgreSQL with the host's encrypted, access-controlled `pg_dump`
workflow and retain the Git commit, approved canonical inputs, import content
hash, graph manifest, and image digest. Do not include controlled payloads in
open release evidence.

Restore into an isolated database, run `alembic upgrade head`, verify the
dataset/version content hash, materialize the graph snapshot, and compare its
checksum with the release record before rollout. Then deploy the pinned image
and verify `/api/graph`. The SQLite migration test is not a production restore
drill.

## Rollback

Keep the prior image tag. On a failed release, deploy that tag, verify health,
readiness, graph checksum, and homepage, then record the incident without
including controlled data or credentials.

## External release gates

Before public release: configure production mode and approved inputs, enable
GitHub private vulnerability reporting when available, publish SBOM/audit
evidence, repeat the migration and restore drill with the target host backup
system, and record deployment rollback evidence. These account/host actions
cannot be proven from this checkout.
