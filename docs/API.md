# API contract

FastAPI publishes the authoritative interactive OpenAPI document at `/docs`
and machine-readable schema at `/openapi.json`. All endpoints describe only the
configured, checksum-verified datasets and runtime stores.

## Operations

- `GET /healthz`: lightweight process liveness (`backend` mode).
- `GET /readyz`: runtime readiness (`503` while warming, `200` with
  `backend_mode`, `station_count`, `section_count`, `active_trains`,
  `data_provenance`, and optional `analytics_enabled` / `forecasts_enabled`).
- `GET /api/health`: legacy-compatible process liveness.
- `GET /api/ready`: declared graph and dataset readiness.
- `GET /api/metrics`: low-cardinality Prometheus text (HTTP, radar frame, MVT
  tile, and terrain latency histograms); restrict at the edge.
- `GET /api/connectors/status`: secret-free controlled-connector state.

## Static network and graph

- `GET /api/network/viewport`: zoom-tiered, Douglas-Peucker simplified stations
  and sections inside `bbox` (`max 60° × 60°`).
- `GET /api/network/current`: canonical stations, sections, validation, and
  source evidence for the active snapshot (`dual_corridor` / bounded graphs).
- `GET /api/graph`: graph checksum, build statistics, coverage, and provenance.
- `GET /api/stations` & `GET /api/stations/facets`: bounded search with `q`,
  `state`, `zone`, `limit`, and `offset`.
- `GET /api/stations/nearby`: bounded geographic lookup.
- `GET /api/stations/{code}`: station profile and explainable graph metrics.
- `GET /api/routes`: declared-distance shortest route and bounded alternatives.

## Live radar, trackside & 3D elevation

- `GET /api/radar/active` (alias `GET /api/trains/active`): causal as-of active
  train descriptors with `bbox`, `zoom` decluttering, `t`, and `data_provenance`
  (`all` | `real_timetable`).
- `GET /api/radar/pulse`: National Pulse summary (`active_trains`,
  `on_time_pct`, `mean_delay_min`, `data_provenance`, and `top_bottlenecks`).
- `GET /api/trains/{number}/runs` &
  `GET /api/trains/{number}/runs/{start_date}/position`: multi-day run instances
  and exact `TrainPosition` with upcoming dwell-compressed stop ETAs.
- `GET /api/trains/{number}/runs/{start_date}/elevation`: per-vertex deck/ground
  elevation profile, gradient %, and engineering spans (Chenab Rail Bridge,
  Anji Khad Bridge, Pir Panjal Tunnel) for `corridor_3d_ready` runs.
- `GET /api/sections/live-state` & `GET /api/sections/{section_id}/ripple`:
  per-section congestion and downstream headway ripple risk.
- `GET /api/trains/nearby`: bidirectional Trackside Radar (`just_passed` and
  `approaching`) within `radius_km` of `(lat, lon)`.
- `POST /api/sightings`: geo-fenced (`<= 1500 m`), spatio-temporally plausible,
  rate-limited, 2-device corroborated crowd sighting submission.

## Vector tiles & terrain DEM

- `GET /api/tiles/india-rail.pmtiles`: byte-range (`206 Partial Content`)
  PMTiles v3 archive (`z4–z10`).
- `GET /api/tiles/{z}/{x}/{y}.mvt`: single decoded MVT v2 vector tile (`204`
  when empty).
- `GET /api/terrain/config` & `GET /api/terrain/{z}/{x}/{y}.png`: Terrarium RGB
  PNG DEM tile configuration and `ETag`-cached USBRL terrain tiles (`304` on
  `If-None-Match`).

## Derived decision support

- `GET /api/analytics/summary` and
  `GET /api/analytics/stations/{code}`: versioned historical analytics (`503`
  when `RAILIFY_HISTORY_PATH` is disabled).
- `GET /api/forecasts/evaluation`: offline median/rolling/gradient-boosting
  metrics by zone/horizon, regression error bins, and inactive registry
  evidence; not a live prediction endpoint (`503` when
  `RAILIFY_FORECAST_EVALUATION_PATH` is disabled).
- `POST /api/scenarios/evaluate`: immutable, bounded planning estimate with
  optional `live_overlay=true` (`503` when historical input is disabled).

Pydantic response models in `app/main.py` are the source of truth. Invalid
queries use structured FastAPI errors. Rate limits, pagination, host validation,
and configured path/checksum validation apply before results are trusted.
