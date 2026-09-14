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
