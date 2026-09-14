# Railify

Open-source graph intelligence for Indian Railways: reproducible station and
section graphs, explainable routing, and provenance-aware analytics.

> Status: pre-release Phase 9 decision-support pilot. Runtime inputs are
> configurable but default to bounded graph and synthetic history fixtures. No
> authoritative national network, live operational feed, released forecast, or
> dispatch recommendation is shipped.

## Run locally

```powershell
uv sync --all-groups
Set-Location frontend
npm.cmd ci
npm.cmd run build
Set-Location ..
uv run python scripts/build_graph_snapshot.py
uv run uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000`. API liveness: `GET /api/health`; graph
readiness: `GET /api/ready`.

The frontend build intentionally stays in `frontend/dist` for source checkouts
and is copied into the runtime image by Docker. If it has not been built, `/`
returns a clear build-required response rather than serving a misleading stale
page. The graph-build command materialises the declared artifact; a clean
checkout can still validate and rebuild the same graph in memory at startup.

For the containerised path:

```powershell
docker compose up --build
```

Set `RAILIFY_DEPLOYMENT_MODE=production` and `RAILIFY_ALLOWED_HOSTS` to only
the public hostname(s) before operational deployment. Production startup
rejects local/wildcard hosts, demo-scoped manifests, and synthetic graph,
history, or forecast inputs. The default remains `local`.

## Principles

- Decision support only; never railway dispatch or safety control.
- Open code does not mean every upstream data source is redistributable.
- Every future dataset and derived result must retain provenance and licence.
- Build static, reproducible graph intelligence before live integrations or ML.

Read [implementation plan](docs/IMPLEMENTATION_PLAN.md),
[data policy](data/POLICY.md), [demo-data boundary](data/README.md),
[OSM import runbook](data/OSM_IMPORT.md), and
[contributing guide](CONTRIBUTING.md). Maintainers: see the
[architecture](docs/ARCHITECTURE.md), [API contract](docs/API.md),
[database runbook](docs/DATABASE.md), [phase audit](docs/COMPLETION_AUDIT.md),
[operations runbook](docs/OPERATIONS.md), and [SBOM instructions](docs/SBOM.md).
Use `scripts/verify_deployment.py` to capture live dataset, checksum, endpoint,
and security-header evidence from a release.

`GET /api/metrics` exposes low-cardinality Prometheus text for uptime, response
status totals, aggregate duration count/sum, and local rate-limit events. It
contains no query values, client identifiers, or path labels.

For a static-only Alpha run, set `RAILIFY_HISTORY_PATH=none` and
`RAILIFY_FORECAST_EVALUATION_PATH=none` (an empty value also works when the
environment preserves empty variables). Routing, station search, and graph
provenance remain available; analytics, forecasts, scenarios, and their UI
cards show an explicit unavailable state. Production mode still requires
approved non-synthetic history and forecast inputs.

## Declared graph API

- `GET /api/graph` - graph checksum, source provenance, and coverage limits.
- `GET /api/network/current` - configured network records and validation state.
- `GET /api/stations?q=delhi&limit=20&offset=0` and `GET /api/stations/{code}`
  - provenance-aware station search and profiles.
- `GET /api/stations/nearby?latitude=28.64&longitude=77.22&limit=20&offset=0`
  - radius-limited nearby station lookup.
- `GET /api/routes?from_code=NDLS&to_code=CSB&alternatives=1` - deterministic,
  declared-distance routing. Responses explain their method and retain section
  provenance.

All public API queries are bounded. The process-local rate limiter and request
telemetry record only method, path, status, and duration; they never record
search or route query values. These endpoints describe the configured declared graph,
not timetables, passenger demand, or live operations. Search and nearby
responses provide `offset`, `limit`, and `next_offset` for deterministic
continuation. Public responses carry baseline browser security headers; CORS is
not enabled because the explorer and API share one origin.

## Alpha explorer

The `/` explorer uses MapLibre to pan and inspect only the coordinates and
links in Railify's declared snapshot. It provides station search, state/zone
filters, profiles, route comparison, record-level source evidence, keyboard
focus, and clear loading/error states. It intentionally loads no external map
tiles, so it cannot imply broader geographic coverage than the fixture.

## Operational analytics fixture

`GET /api/analytics/summary` derives section utilisation, station density, and
bottleneck rankings from the versioned `north-central-history.v1.json` fixture.
It returns the input checksum, formulae, and uncertainty notice. The fixture is
synthetic, bounded to the demo corridor, and is not live railway history or a
representative operational sample.

Approved deployments can replace the default inputs with
`RAILIFY_GRAPH_MANIFEST`, `RAILIFY_HISTORY_PATH`, and
`RAILIFY_FORECAST_EVALUATION_PATH`. Paths must remain inside the checkout;
checksums, provenance, licences, and cross-dataset identities are validated at
startup. Operational graph manifests also require an approval reference.
Configuration does not grant permission to use upstream data.

Use `scripts/prepare_graph_release.py` to validate a reviewed canonical bundle
and generate its checksum-pinned graph plus manifest. Approved non-committed
inputs belong under ignored `data/local/`; Compose mounts `RAILIFY_DATA_DIR`
read-only at `/app/data/local`.

`scripts/import_osm_network.py` creates that canonical bundle from a
checksum-pinned OSM extract and reviewed station-master CSV. It preserves
unknown gauge, enforces a station-coverage gate, and does not turn open
geography into operational authority.

If a station master is not ready, `scripts/extract_osm_station_candidates.py`
emits a checksum-pinned OSM review queue and quality report. Its rows remain
unapproved and require independent identity, state, zone, currency, and licence
review before import.

Validated bundles can be imported transactionally into the versioned
PostgreSQL/PostGIS canonical store, then materialized back into a pinned graph
snapshot. See `docs/DATABASE.md`; the database never enters the API request
path.

## Controlled connector boundary

`GET /api/connectors/status` is disabled by default. It exposes only connector
state, retention and retry policy; it never returns credentials or controlled
payloads. No approved provider integration ships in this repository, so static
graph and synthetic-history functionality remains the default deployment.

## Forecast evaluation

`GET /api/forecasts/evaluation` compares historical-median, rolling-mean, and
gradient-boosting baselines on a time-ordered synthetic holdout. It publishes
zone/horizon MAE, regression error bins, model-card and inactive-registry
evidence. The boosting baseline passes the fixture metric gate but remains
`not_released` because synthetic evidence cannot authorize a model.

Rebuild the checked-in evaluation with
`uv run --group forecast python scripts/build_forecast_evaluation.py --force`.
See the [model card](docs/FORECAST_MODEL_CARD.md).

## Scenario estimates

`POST /api/scenarios/evaluate` evaluates bounded new-train, maintenance-block,
or new-link inputs against immutable fixture snapshots. Responses expose only
estimated deltas and never mutate source data or represent dispatch advice.

For frontend development, run the API in one terminal and Vite in another:

```powershell
uv run uvicorn app.main:app --reload
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

## Verification

```powershell
uv run ruff check .
uv run mypy app
uv run pytest
uv run python scripts/benchmark_route_api.py --runs 100
Set-Location frontend
npm.cmd run lint
npm.cmd run build
```

See [performance evidence](docs/PERFORMANCE.md) for the scope and methodology
of the local route-latency measurement.
