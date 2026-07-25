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

Run browser route, station, analytics, and scenario smoke plus an axe-core audit
against the built image before publishing. Confirm `/api/health`, `/api/ready`,
and security headers from the deployed hostname.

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

There is no database or controlled payload store in the default deployment.
Back up the Git commit, `data/demo/` inputs, and the declared graph manifest.
Restore by checking out the release commit, rebuilding the graph snapshot, then
deploying the pinned image. Verify checksum from `/api/graph` after restore.

## Rollback

Keep the prior image tag. On a failed release, deploy that tag, verify health,
readiness, graph checksum, and homepage, then record the incident without
including controlled data or credentials.

## External release gates

Before public release: configure production mode and approved inputs, enable
GitHub private vulnerability reporting when available, publish SBOM/audit
evidence, and record deployment rollback evidence. These account/host actions
cannot be proven from this checkout.
