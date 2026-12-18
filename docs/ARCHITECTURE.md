# Architecture

Railify is a modular monolith: one FastAPI application serves a React explorer
and reads an immutable graph snapshot or lazy national SQLite/PostGIS runtime.
Data preparation is offline and fails closed before a snapshot or tile pack
can reach runtime.

```text
reviewed open input
  -> schema and provenance validation
  -> PostgreSQL/PostGIS or national SQLite canonical stores
  -> checksum-pinned graph snapshot + PMTiles v3 MVT + Terrarium DEM pack
  -> FastAPI routing, causal radar, trackside, elevation, and tile endpoints
  -> same-origin React/MapLibre explorer (2D national follow + 3D USBRL ride)
```

## Runtime boundary

`RAILIFY_RUNTIME_BACKEND` selects the active store (`dual_corridor` default,
`national_sqlite`, or `postgres` with SQLAlchemy `pool_pre_ping`,
`RAILIFY_DB_POOL_SIZE`, and `RAILIFY_DB_MAX_OVERFLOW`). In `national_sqlite` mode,
`app/runtime.py` loads compact `__slots__` schedule/interval indices into RAM at
startup and lazy-loads full route leg polylines, section coordinates, and
inverted `section -> runs` mappings behind bounded LRU caches (`_leg_cache`,
`_train_legs_cache`, `sec_coords_cache`).

Operational endpoints separate liveness (`GET /healthz`) from readiness
(`GET /readyz`, returning `503` until indices are warm and `200` with
`backend_mode`, `data_provenance`, `sweeper_state`, `last_sweep_age_sec`,
`live_anchored_count`, and optional feature availability flags once ready).
Scheduled junction-board sweeping (`BackgroundSweeperService`) is disabled by
default (`RAILIFY_SWEEPER_ENABLED=false`), rotates across major Indian Railways
hubs, enforces a rolling 48-hour in-memory `run_events` eviction cap, and is
coordinated across multi-worker PostGIS deployments via the `sweeper_leases`
table (Alembic migration `0005_phase5_terrain_and_ops.py`).

`HttpJunctionBoardProvider` supports pluggable strict-schema adapters
(`RAILIFY_LIVE_JUNCTION_ADAPTER=railify_standard_v1`), redacted auth-header
injection (`RAILIFY_LIVE_JUNCTION_API_KEY` +
`RAILIFY_LIVE_JUNCTION_AUTH_HEADER`), `RetryPolicy` backoff, and per-source
`CircuitBreaker` failover. Production deployments run behind `deploy/Caddyfile`
with `compose.yaml` (`sqlite-lite` and `postgres` profiles) + `compose.prod.yaml`,
enforcing HSTS/CSP, un-gzipped byte-range `206` PMTiles/terrain delivery,
trusted-proxy `X-Forwarded-For` extraction (`RAILIFY_TRUSTED_PROXIES`), and
internal-only access to `/api/metrics`.

The default history and forecast evaluation are synthetic, and the controlled
connector is disabled. Setting either `RAILIFY_HISTORY_PATH` or
`RAILIFY_FORECAST_EVALUATION_PATH` to `none` (or an empty value) disables that
optional derived layer while leaving the static graph, radar, and routing APIs
available (unconfigured derived endpoints return `503`, while `/readyz` exposes
`analytics_enabled` / `forecasts_enabled` so the explorer skips disabled panels).
Railify is decision support; it is not a dispatch or safety-control system.

## Modules

- `data_contracts.py` & `radar_contracts.py`: versioned domain, schedule, telemetry, and elevation contracts.
- `osm_import.py`: checksum-pinned physical-topology import and `chain_walk` extraction.
- `persistence.py` and `migrations/`: immutable canonical database versions (`0001`–`0005`, including `sweeper_leases`).
- `graph_snapshots.py` and `build_pipeline.py`: deterministic runtime artifacts.
- `graph_intelligence.py`: bounded search, routing, and explainable centrality.
- `runtime.py`: fast lazy `national_sqlite` and `postgres` loaders with bounded LRU caches.
- `radar_engine.py`, `delay_priors.py`, `trackside.py`, `ripple.py`, `sightings.py`: causal `position_at()`, hierarchical priors, bidirectional Trackside Radar, corridor ripple risk, and crowd anchoring.
- `tiles.py` & `terrain.py`: PMTiles v3 / MVT v2 vector tiles (`z4–z10`) and bounded offline Terrarium RGB PNG DEM tiles + USBRL bridge/tunnel elevation profiles.
- `sweeper.py` & `connectors.py`: lease-guarded background sweeper and disabled-by-default controlled-provider boundary.
- `operational_analytics.py`, `forecasting.py`, and `scenarios.py`: explicitly scoped derived evidence and estimates.
- `main.py`: configuration validation, HTTP/tile rate limiting, Prometheus histograms, security headers, and static UI.

## Scaling decisions

Pure-Python stdlib adjacency, bisect search, 0.25/0.5-degree spatial grids, and
compact `__slots__` schedule records serve national-scale radar queries within
strict RAM and latency budgets (`< 4 s` boot, `< 300 MB` RSS). National geometry
is served over `india-rail.pmtiles` (`maxzoom: 10`, cleanly overzoomed at `z11–z18`)
and viewport-bounded GeoJSON; USBRL terrain is served from `usbrl-terrain.sqlite`
with an elevated custom WebGL viaduct layer preventing gorge-draping on the
Chenab Rail Bridge and Anji Khad Bridge.

See [ADR 0001](adr/0001-modular-monolith.md), the
[database runbook](DATABASE.md), and the [data dictionary](DATA_DICTIONARY.md).
