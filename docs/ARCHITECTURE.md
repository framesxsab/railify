# Architecture

Railify is a modular monolith: one FastAPI application serves a React explorer
and reads an immutable graph snapshot. Data preparation is offline and fails
closed before a snapshot can reach runtime.

```text
reviewed open input
  -> schema and provenance validation
  -> PostgreSQL/PostGIS canonical versions
  -> checksum-pinned graph snapshot
  -> FastAPI routing and analytics
  -> same-origin React/MapLibre explorer
```

## Runtime boundary

The request path does not query the canonical database. Startup verifies the
declared input checksum and materialized graph checksum, then graph queries use
the immutable in-process snapshot. This keeps database outages out of routing
requests and makes rollback a graph/image version change. PostgreSQL/PostGIS is
the durable import, review, and spatial-audit store, not a hidden live-data
dependency.

The default history and forecast evaluation are synthetic, and the controlled
connector is disabled. Setting either `RAILIFY_HISTORY_PATH` or
`RAILIFY_FORECAST_EVALUATION_PATH` to `none` (or an empty value) disables that
optional derived layer while leaving the static graph and routing API available. In that
mode, related endpoints return an explicit `503`. Controlled provider payloads
remain outside the public API and repository. Railify is decision support; it
is not a dispatch or safety-control system.

## Modules

- `data_contracts.py`: versioned domain contracts and validation.
- `osm_import.py`: checksum-pinned physical-topology import.
- `persistence.py` and `migrations/`: immutable canonical database versions.
- `graph_snapshots.py` and `build_pipeline.py`: deterministic runtime artifacts.
- `graph_intelligence.py`: bounded search, routing, and explainable centrality.
- `operational_analytics.py`, `forecasting.py`, and `scenarios.py`: explicitly
  scoped derived evidence and estimates.
- `connectors.py`: disabled-by-default controlled-provider boundary.
- `main.py`: configuration validation, HTTP contracts, security, and static UI.

## Scaling decisions

NetworkX remains appropriate until a recorded approved-dataset benchmark misses
the published latency target. A graph database, queue, cache, or split service
requires measured evidence first. National browser rendering remains bounded;
the UI never loads every edge into one view. Weighted betweenness is computed
on the first station-metrics request instead of during graph startup, so static
routing and readiness do not pay the all-node metrics cost.

See [ADR 0001](adr/0001-modular-monolith.md), the
[database runbook](DATABASE.md), and the [data dictionary](DATA_DICTIONARY.md).
