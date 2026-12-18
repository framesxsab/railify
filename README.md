# Railify

Open-source, provenance-aware rail intelligence for Indian Railways: curved OSM
corridor graphs, causal as-of live radar with honest uncertainty bands,
bidirectional Trackside Radar, corridor ripple risk, and a 3D Chenab Bridge
engineering ride.

> Status: `v1.0.0-rc.1` release candidate. Defaults to the committed
> `dual_corridor` pilot (`NDLS–CNB–PRYJ` & `SVDK–SINA` / Chenab Bridge) and
> supports a fast lazy `national_sqlite` runtime (`8,391` stations / `33,358`
> sections / `12,400` mixed real + synthetic trains) and `postgres` PostGIS
> persistence. No live external operational feed or dispatch control is
> enabled by default.

## Quickstart (`dual_corridor` default)

```powershell
uv sync --all-groups
Set-Location frontend
npm.cmd ci
npm.cmd run build
Set-Location ..
uv run python scripts/build_graph_snapshot.py --declaration data/manifests/dual-corridor.graph.v1.json
uv run uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000`. Liveness: `GET /healthz` (`GET /api/health`);
readiness: `GET /readyz` (`GET /api/ready`).

The frontend build stays in `frontend/dist` for source checkouts and is
packaged into `/app/app/static` inside the Docker runtime image. If it has not
been built, `/` returns `503` with build instructions rather than serving a
stale page.

## Runtime modes (`dual_corridor`, `national_sqlite`, `postgres`)

Select the backend via `RAILIFY_RUNTIME_BACKEND`:

1. **`dual_corridor` (default):** Boots from committed `data/phase2/dual-corridor.v1.json`
   and `data/phase2/dual-corridor-schedules.v1.json` (`NDLS–CNB–PRYJ` trunk and
   `SVDK–SINA` USBRL / Chenab Bridge 3D corridor).
2. **`national_sqlite`:** Boots an 8,391-station, 33,358-section, 12,400-train
   lazy `__slots__` runtime from `data/local/railify-national.db` in ~2 seconds
   at `< 300 MB` RSS, paired with PMTiles v3 vector tiles
   (`data/local/india-rail.pmtiles`) and USBRL Terrarium DEM terrain
   (`data/phase5/usbrl-terrain.sqlite`):
   ```powershell
   $env:RAILIFY_RUNTIME_BACKEND = "national_sqlite"
   uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
3. **`postgres`:** Connects to a migrated PostgreSQL/PostGIS database configured
   via `RAILIFY_DATABASE_URL` (`pool_pre_ping`, `RAILIFY_DB_POOL_SIZE`,
   `RAILIFY_DB_MAX_OVERFLOW`).

## Docker Compose deployment profiles

`compose.yaml` (plus `compose.prod.yaml` and `deploy/Caddyfile`) supports two
hardened profiles (`read_only: true`, non-root user, `cap_drop: [ALL]`,
`no-new-privileges:true`):

```powershell
# Lean single-node VPS mode (national_sqlite + read-only DB/PMTiles/terrain + Caddy)
docker compose --profile sqlite-lite up -d --build

# Multi-worker PostGIS mode (PostGIS 17/3.5 + Alembic + SweeperLeaseManager + Caddy)
docker compose --profile postgres up -d --build
uv run python scripts/load_national_to_postgres.py --run-migrations
```

Caddy enforces HSTS/CSP, preserves un-gzipped `206 Partial Content` byte-range
streaming on `/api/tiles/india-rail.pmtiles` and `/api/terrain/*`, and blocks
`/api/metrics` from external ingress. Both `RAILIFY_SWEEPER_ENABLED` and
`RAILIFY_LIVE_JUNCTION_HTTP_ENABLED` default to `false`; see
[docs/OPERATIONS.md](docs/OPERATIONS.md) for `compose.prod.yaml`,
`railify_standard_v1` live-adapter wiring, and backup/restore steps.

## Reproducible artifacts & checksums

Heavy local datasets (`data/local/*.osm.pbf`, `data/local/*.db`,
`data/local/india-rail.pmtiles`, `data/builds/`, and
`data/phase5/*.sqlite`) are excluded from Git and Docker build contexts. Binary
packaging artifacts are reproducibly generated and pinned in `SHA256SUMS.txt`:

- `data/phase5/usbrl-terrain.sqlite` (`9.9 MB`, `230` Terrarium RGB PNG tiles
  across `z8–z12`; deterministic fallback renderer also runs in-memory when
  absent):
  ```powershell
  uv run python scripts/build_phase5_terrain.py
  ```
- `data/local/india-rail.pmtiles` (`12.3 MB`, `2,660` MVT v2 vector tiles
  across `z4–z10` built from `data/local/railify-national.db`):
  ```powershell
  uv run python scripts/build_national_corridors.py
  uv run python scripts/build_national_schedules.py
  uv run python scripts/build_national_tiles.py
  ```

## Principles

- Decision support only; never railway dispatch or safety control.
- Open code does not mean every upstream data source is redistributable.
- Every dataset and derived result retains source provenance and licence.
- Build static, reproducible graph and schedule intelligence before live
  operational connectors or ML releases.

Read [implementation plan](docs/IMPLEMENTATION_PLAN.md),
[implementation status](IMPLEMENTATION_STATUS.md),
[data policy](data/POLICY.md), [demo-data boundary](data/README.md),
[OSM import runbook](data/OSM_IMPORT.md), and
[contributing guide](CONTRIBUTING.md). Maintainers: see the
[architecture](docs/ARCHITECTURE.md), [API contract](docs/API.md),
[Phase 2 vertical slice spec](docs/PHASE2_VERTICAL_SLICE.md),
[database runbook](docs/DATABASE.md), [phase audit](docs/COMPLETION_AUDIT.md),
[operations runbook](docs/OPERATIONS.md), [performance evidence](docs/PERFORMANCE.md),
and [SBOM instructions](docs/SBOM.md). Use `scripts/verify_deployment.py` to
capture live dataset, checksum, endpoint, and security-header evidence.

## Key API endpoints

- **Operations & metrics:** `GET /healthz`, `GET /readyz`, `GET /api/health`,
  `GET /api/ready`, `GET /api/metrics` (low-cardinality Prometheus counters +
  request/radar/tile/terrain latency histograms), `GET /api/connectors/status`.
- **Network & routing:** `GET /api/graph`, `GET /api/network/viewport`,
  `GET /api/stations`, `GET /api/stations/facets`, `GET /api/stations/nearby`,
  `GET /api/stations/{code}`, `GET /api/routes`.
- **Live radar, trackside & ripple:** `GET /api/radar/active` (zoom-tiered +
  `data_provenance` filter), `GET /api/radar/pulse`,
  `GET /api/trains/{number}/runs`,
  `GET /api/trains/{number}/runs/{start_date}/position`,
  `GET /api/trains/{number}/runs/{start_date}/elevation`,
  `GET /api/sections/live-state`, `GET /api/sections/{section_id}/ripple`,
  `GET /api/trains/nearby`, `POST /api/sightings`.
- **Vector & 3D terrain tiles:** `GET /api/tiles/india-rail.pmtiles` (HTTP
  `Range` `206`), `GET /api/tiles/{z}/{x}/{y}.mvt`, `GET /api/terrain/config`,
  `GET /api/terrain/{z}/{x}/{y}.png` (`ETag` / `304`).
- **Optional derived layers:** `GET /api/analytics/summary`,
  `GET /api/analytics/stations/{code}`, `GET /api/forecasts/evaluation`,
  `POST /api/scenarios/evaluate` (set `RAILIFY_HISTORY_PATH=none` and
  `RAILIFY_FORECAST_EVALUATION_PATH=none` for static-only `503` behaviour;
  automatic in `national_sqlite`/`postgres` unless configured).

Public responses carry baseline CSP, frame, MIME, referrer, and permissions
headers; CORS remains disabled because the explorer and API share one origin,
and `X-Forwarded-For` is honoured only from `RAILIFY_TRUSTED_PROXIES`.

## Explorer highlights

The MapLibre explorer renders curved OSM corridors, National Pulse HUD
(`All Schedules` / `Real Schedules Only` filter and top bottleneck fly-to),
livery-coded moving trains with along-track uncertainty halos, a `-12h` to
`+4h` Time-Scrub bar, bidirectional Trackside Radar (`Just Passed` &
`Approaching Next` + corroborated `"I Saw This Train"` sightings), and a 3D
Chenab Bridge Ride (`pitch: 62`, Terrarium DEM terrain, elevated custom WebGL
viaduct, single-`rAF` camera follow, and synchronized Elevation/Grade HUD).

## Verification & release preflight

Run the single-command release gate (Ruff, strict Mypy, Alembic check, Pytest,
ESLint, Vite production build, national SQLite latency/RSS probe if present, and
Playwright Chromium E2E across both `dual_corridor` and `national_sqlite`):

```powershell
uv run python scripts/release_preflight.py
```

Capture desktop (`1440x900`) and mobile (`390x844`) Playwright screenshots into
gitignored `artifacts/rc1-screenshots/`:

```powershell
Set-Location frontend
npm.cmd run capture:screenshots
Set-Location ..
```
