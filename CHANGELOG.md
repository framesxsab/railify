# Changelog

## [1.0.0-rc.2] — 2026-12-18 (Track A) / Track B pending final review

- Track B (Production Container/Proxy Deployment, Live Junction-Board Adapter
  Wiring & Operational Readiness):
  - Split `compose.yaml` into hardened `sqlite-lite` (single-node lean VPS,
    `national_sqlite`, read-only DB/PMTiles/terrain mounts, `512m` memory cap)
    and `postgres` (multi-worker `postgis/postgis:17-3.5` + Alembic migration +
    `SweeperLeaseManager`) profiles behind `deploy/Caddyfile`, plus
    `compose.prod.yaml` enforcing HSTS/CSP, trusted-proxy `X-Forwarded-For`,
    un-gzipped byte-range `206` PMTiles/terrain responses, and internal-only
    `/api/metrics` access (also enforced in FastAPI).
  - Added idempotent `scripts/load_national_to_postgres.py` (bulk-loading
    national datasets, stations, sections, metrics, reports, templates, stops,
    route legs, run instances, and run events into PostGIS) and PostGIS EWKB
    hex `LineString` parsing in `app/runtime.py`.
  - Upgraded `HttpJunctionBoardProvider` (`httpx`, strict
    `railify_standard_v1` Pydantic adapter, auth-header injection with secret
    redaction, `RetryPolicy` backoff, `CircuitBreaker` isolation) and
    `BackgroundSweeperService` (12-hub rotation, rolling 48-hour in-memory
    `run_events` eviction cap).
  - Exposed non-sensitive sweeper telemetry (`sweeper_state`,
    `last_sweep_age_sec`, `live_anchored_count`) on `/readyz` and
    `/api/radar/pulse` with a subtle live-feed status indicator in the National
    Pulse HUD.
  - Upgraded `scripts/verify_deployment.py` with `verify_operational_smoke()`
    probing `/healthz`, `/readyz` (`data_provenance`), `/api/radar/active`,
    `/api/trains/nearby`, PMTiles `Range` `206`, `/api/terrain/config`,
    security headers, and optional external `/api/metrics` block verification.
  - Added `tests/test_track_b_ops.py` covering mock-HTTP ingestion/redaction/
    circuit-breaker failover, multi-worker lease contention + hub rotation,
    48-hour `run_events` eviction, proxy security headers + PMTiles `206`, and
    idempotent national-to-PostGIS loading + EWKB parsing.

## [1.0.0-rc.1] — Unreleased

- Phase 5 3D DEM terrain, USBRL Chenab Bridge Ride, smooth camera-follow &
  production hardening:
  - Fixed Phase 4 loose ends: declared `maxzoom: 10` on `"india-rail-mvt"`
    MapLibre vector source for clean `z11–z18` overzoom with zero 404s, exposed
    `data_provenance` (`all` | `real_timetable`) on `/api/radar/active` &
    `/api/radar/pulse`, and wired a provenance badge + `All Schedules` /
    `Real Schedules Only` toggle in the National Pulse HUD.
  - Added offline-safe Terrarium RGB PNG DEM tileset (`app/terrain.py` +
    `scripts/build_phase5_terrain.py`, `data/phase5/usbrl-terrain.sqlite`, 230
    tiles across `z8–z12`) served at `GET /api/terrain/{z}/{x}/{y}.png` with
    `ETag`/`Cache-Control` plus `GET /api/terrain/config`, optional
    `RAILIFY_TERRAIN_TILE_URL` env override, and CSP allowlist.
  - Enriched `corridor_3d_ready` USBRL trains (`26401`, `14612`) with per-vertex
    `z_m`, `ground_elevation_m`, `clearance_m`, `gradient_pct`, and span
    metadata (Chenab Rail Bridge 359 m clearance, Anji Khad Bridge 331 m, Pir
    Panjal Tunnel T-80) via `GET /api/trains/{number}/runs/{start_date}/elevation`,
    paired with custom WebGL 3D bridge viaduct & train-beacon layer
    (`usbrl-bridge-viaduct-3d`) preventing terrain gorge-draping.
  - Implemented universal single-`rAF` `jumpTo()` Follow Train camera tracking
    (+300 m look-ahead tangent bearing + circular exponential smoothing,
    auto-upgrading to 3D Ride Mode at `pitch: 62` on `corridor_3d_ready`),
    one-click "Launch Chenab Bridge 3D Ride" button, instant pause on user
    input (`pointerdown`/`dragstart`/`wheel`/`touchstart`) with "Re-lock Follow"
    chip, and Live Elevation & Grade SVG telemetry strip.
  - Implemented lazy `__slots__` national runtime (`RAILIFY_RUNTIME_BACKEND=national_sqlite`
    | `postgres` | `dual_corridor`) in `app/runtime.py` with `sys.intern`, post-boot
    `gc.collect()`, bounded LRU frame/leg caches, and lightweight `SlotsLegSpan`
    queries (`get_train_leg_spans`) for Trackside Radar, booting 9,880 stations /
    13,577 sections / 5,306 real trains (`100%` `real_timetable`, `0` synthetic)
    in `2.206 s` and `291.5 MB` RSS (`6.71 ms` p95 radar, `6.23 ms` p95 Kanpur
    trackside).
  - Upgraded `scripts/build_national_schedules.py` to import 100% open Indian
    Railways timetables (`5,306` trains, `384,334` stops, `379,028` legs, `96.89%`
    corridor-snapped via A* + `32,355` passing hints, monotonic multi-day clock
    rollover up to `111.3 h`, 10-livery deterministic classifier), rebuilt
    `data/local/india-rail.pmtiles` (`4.70 MB`), offset the 3D Chenab bridge
    label above the viaduct layer, stabilized mobile layout (`CLS 0.0978`,
    `Accessibility 100`), and passed `scripts/release_preflight.py` (`117` pytest,
    `2` Playwright E2E, `10/10` desktop/mobile screenshot geometry checks).
  - Added `/healthz`, `/readyz`, Alembic `0005_phase5_terrain_and_ops.py`
    (`sweeper_leases` lock table + `RAILIFY_SWEEPER_ENABLED=false` default),
    PostgreSQL pool configuration (`pool_pre_ping`, `pool_size`,
    `max_overflow`), Prometheus histograms (`railify_http_request_duration_seconds`,
    `railify_radar_frame_build_seconds`, `railify_tile_request_duration_seconds`,
    `railify_terrain_request_duration_seconds`), separate tile rate-limit bucket,
    and `scripts/release_preflight.py` (passing all checks + Playwright Chromium
    `radar.spec.ts` & `national.spec.ts`).
- Phase 4 national India build & vector tiles: built `data/local/railify-national.db`
  (8,391 stations / 33,358 sections / 12,400 trains / 4,180 active at reference
  timestamp) via Alembic `0004_phase4_national_scale.py`, `data/local/india-rail.pmtiles`
  (12.3 MB PMTiles v3 MVT archive `z4–z10`), `/api/tiles/*` byte-range & MVT
  endpoints, `/api/radar/pulse` National Pulse aggregator, and `z4–z18` zoom-tiered
  radar decluttering.
- Phase 3 intelligence, trackside radar, crowd anchoring & headless E2E:
  pluggable `JunctionBoardProvider` (`ReplayJunctionBoardProvider` + env-gated
  `HttpJunctionBoardProvider` with timeout, schema validation, exponential
  backoff, and per-source `CircuitBreaker`), multi-day instance matching
  (`[-4h, +24h]`) + idempotent `JunctionSweeper` (`station_board_sweeps` /
  `run_events` deduplication via Alembic migration `0003_phase3_sweeps_and_sightings`),
  3-tier hierarchical `DelayPriorEngine` with `p50`/`p90` fog-spread uncertainty,
  bidirectional `TracksideRadarEngine` (`GET /api/trains/nearby` with `1 - f`
  reverse-orientation inversion & PostGIS `ST_LineLocatePoint` helper),
  anti-spoofed `CrowdSightingService` (`POST /api/sightings` with 1.5 km
  geo-fence, `±45 min / ±60 km` spatio-temporal gate, rate limit, and
  2-device corroboration), `GET /api/sections/{section_id}/ripple` +
  `POST /api/scenarios/evaluate?live_overlay=true`, Trackside Radar + Pin-Drop +
  Ripple Risk UI, and headless Playwright Chromium E2E verification.
- Phase 2 dual-corridor live radar vertical slice: real curved OSM geometry
  (`NDLS–CNB–PRYJ` trunk + `SVDK–SINA` USBRL/Chenab Bridge) via `chain_walk`
  and `TurnPolicy`, Alembic migration `0002_train_schedules`, causal as-of
  `position_at()` with monotonic Day-0 minute offsets, dwell compression,
  S-curve kinematics, deterministic `uncertainty_km`, `section_live_state`
  congestion aggregation, `/api/radar/active`, `/api/trains/{number}/runs`,
  `/api/trains/{number}/runs/{start_date}/position`, `/api/sections/live-state`,
  and 60fps MapLibre radar UI with uncertainty halos, heatmap toggle, `-12h` to
  `+4h` time-scrub bar, and Train Inspector.
- Phase 1 radar baseline: O(V+E) `Counter` bundle validation, FastAPI lifespan
  snapshot/section-index caching, non-blocking 256-pivot sampled betweenness
  with `metrics_status`, bisect station search + state/zone facets, 0.25-degree
  spatial grid for nearby/viewport queries, trusted-proxy X-Forwarded-For rate
  limiting, `geolocation=(self)` Permissions-Policy, multi-component snapshot
  support, OSM chain-walk/turn-penalty/corridor-collapse hooks, Douglas-Peucker
  viewport endpoint (`/api/network/viewport`), and MapLibre national dark
  basemap explorer without hardcoded demo defaults.

- Phase 0 repository foundation.
- Phase 1 versioned data contracts and deterministic ODbL demo corridor.
- Phase 2 source-station reconciliation, declared checksum-pinned graph builds,
  deterministic snapshot validation, and bounded-coverage documentation.
- Phase 3 bounded public graph API: station discovery/profiles, nearby lookup,
  checksum metadata, deterministic routes, explainable metrics, and safe
  request limits/telemetry.
- Phase 4 Alpha explorer: MapLibre bounded-corridor view, station discovery,
  profiles, route comparison, source evidence, accessibility baseline, and
  frontend build/CI wiring.
- Completion hardening: deterministic loopless alternatives and metrics,
  validated runtime snapshots, pagination, provenance-rich explorer output,
  locked/non-root container builds, readiness/security controls, and measured
  route-latency tooling.
- Phases 5-9: versioned synthetic history analytics, controlled-connector
  boundary, conservative forecast evaluation, immutable scenario estimates,
  configurable approved-data paths, planner UI, release runbooks, accessibility
  proof, clean dependency audits, and fail-closed cross-dataset validation.
- Production safety: structured synthetic-data metadata, approval-scoped graph
  manifests, fail-closed production startup, HSTS, and hardened Compose runtime.
- Approved-data onboarding: canonical bundle validation, checksum-pinned graph
  release preparation, overwrite protection, and read-only ignored data mounts.
- National graph pipeline foundation: locked pyosmium data-build tooling,
  checksum-pinned OSM/station-master import, station coverage and snap gates,
  deterministic track compression, and explicit unknown-gauge handling.
- Release verification: machine-readable live endpoint, deployment-mode,
  dataset/checksum, HTTPS/HSTS, and security-header proof.
- Operations resilience: bounded LRU client-rate state, low-cardinality
  Prometheus metrics, and explicit pilot SLO/alert targets.
- Canonical persistence: Alembic-managed PostgreSQL/PostGIS schema,
  transactional immutable imports, quarantine evidence, and checksum-pinned
  graph materialization from the database.
- Forecast evaluation: time-ordered hourly features, deterministic
  gradient-boosting baseline, zone/horizon and regression error evidence,
  model card, and approval-gated immutable registry promotion/rollback.
- National import review: checksum-pinned station candidate/quality export,
  station-area way support, ambiguity failure, and bounded snap distance.
- Release security: full-reachable-history Gitleaks CI scan blocks builds on
  committed secret findings.
- Canonical persistence: fixed PostgreSQL station/section flush ordering, added
  CI-backed PostGIS migration/import/materialization, and proved local
  dump/restore graph checksum recovery.
- Open-data review: stdlib Wikidata P5696 candidate export captures CC0 station
  codes, coordinates, duplicate/missing-field evidence, and checksum without
  treating them as an approved station master.
