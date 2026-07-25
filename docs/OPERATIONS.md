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

Before public release: configure production `RAILIFY_ALLOWED_HOSTS`, enable
GitHub private vulnerability reporting or publish a monitored contact, run a
clean-clone check, publish SBOM/audit evidence, and record deployment rollback
evidence. These account/host actions cannot be proven from this checkout.
