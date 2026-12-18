# Implementation status

## Current phase

Release Candidate `v1.0.0-rc.1` verified locally via `scripts/release_preflight.py`
across both the dual-corridor 3D Chenab Bridge vertical slice (`dual_corridor`)
and the lazy national SQLite runtime (`national_sqlite`). Railify remains a
configurable decision-support pilot: real national schedule runs require an
approved timetable/operational feed and station master before public deployment.

## Completed

- Specification reviewed and phase plan created.
- Graphify map refreshed after the Phase 4 runtime, API, container, and frontend changes.
- Repository, API/UI baseline, Docker/Compose, CI, contributor, and governance artifacts added.
- Versioned Dataset/DatasetVersion, State, Zone, Station, Section, Geometry, Provenance, and ValidationIssue contracts added.
- ODbL OSM demo corridor imports deterministically, validates source attribution, quarantines invalid endpoint data, and exposes `/api/network/demo`.
- Raw source station records reconcile to canonical stations without overwriting source identifiers. Exact code/name-state matches are accepted; ambiguous and unknown records remain in a deterministic review queue.
- Declared graph builds pin canonical input checksums, keep paths inside the checkout, and materialise deterministic directed weighted snapshots with source provenance, build statistics, and artifact checksums.
- Runtime graph loading verifies the declared input checksum and either uses the materialised snapshot or deterministically rebuilds it in memory, so a clean source checkout has no hidden ignored-artifact prerequisite.
- Graph validation rejects invalid source records, non-LineString geometries, geometry endpoints far from their stations, and disconnected topology. Provenance URLs are constrained to HTTP(S).
- Phase 3 provides bounded station search/profile/nearby lookup, explicit offset pagination, graph metadata, readiness, deterministic declared-distance routing, deterministic loopless alternatives, weighted centrality, rate limits, structured response models, and query-value-free telemetry.
- Public responses apply a host allowlist and baseline CSP, frame, MIME, referrer, and permissions protections. CORS remains disabled because the explorer and API share one origin.
- Phase 4 provides a React/TypeScript MapLibre explorer with a geographic view of only the declared corridor, state/zone/search filters, station profiles, route comparison, visible record-level source evidence, keyboard focus, reduced-motion handling, and visible loading/error states.
- The map uses only Railify station/link coordinates and loads no third-party basemap, so it cannot imply national coverage.
- Local verification passed: frontend lint/build, Python Ruff/mypy, deterministic graph build, Compose configuration, and pytest (34 passed).
- A locked multi-stage Docker image builds successfully, runs as non-root, reports healthy, serves `/`, `/api/health`, and `/api/ready`, and packages the frontend from `frontend/dist` rather than source-tree generated assets.
- The local route benchmark on Windows 11 / Python 3.14.3 measured 100 bounded requests at p50 1.409 ms and p95 2.629 ms. This is fixture-only evidence, not a national or production latency claim.
- Current Playwright CLI smoke passed the rendered explorer, interactive map,
  route evidence (NDLS to CSB, 1.1 km), station provenance, analytics, and
  scenario estimate (75% to 80%) with its safety limitation.
- Phase 5 provides versioned GTFS-like `RouteVariant`, `Trip`, `ServiceDay`, and
  `StopTime` contracts alongside versioned historical event and capacity snapshots.
  The reproducible synthetic fixture drives section utilisation, station density,
  bottleneck ranking, delay summaries, and a visible explorer analytics card.
- Phase 5 analytics expose a dataset version, deterministic history checksum,
  formulas, and explicit low-confidence fixture limitations through
  `/api/analytics/summary` and `/api/analytics/stations/{code}`.
- Phase 5 local verification passed: Python Ruff/mypy, pytest (37 passed), and
  frontend lint/build.
- A fresh rendered-browser smoke verified the explorer, route result, station
  selection, and visible Phase 5 analytics fixture card on the local source build.
- Phase 6 provides a disabled-by-default controlled connector boundary with a
  secret-free status endpoint, bounded exponential retry policy, replay-safe
  event deduplication, and bounded retention pruning. No provider integration or
  controlled response is implemented, stored in source, or exposed publicly.
- Phase 6 local verification passed: Python Ruff/mypy, pytest (42 passed),
  frontend lint/build, and Compose configuration.
- Phase 7 now provides time-ordered hourly station/section feature snapshots,
  historical median, rolling mean, and deterministic gradient boosting,
  zone/horizon MAE, regression error bins, a model card, and immutable
  approval-gated registry promotion/rollback transitions.
- Gradient boosting beats the historical-median fixture MAE (0.280468 versus
  0.500000), but the candidate remains `not_released`, the registry has no
  active model, and no prediction endpoint presents a forecast as operational
  truth because the evidence is synthetic.
- A current real-browser snapshot renders boosting/median/rolling MAE, both
  forecast horizons, regression error-bin count, inactive registry state, and
  the synthetic no-release limitation with zero console errors or warnings.
- A fresh browser smoke against the built container verified explorer loading,
  declared NDLS-to-CSB route evidence (1.1 km), selected-station provenance,
  and the immutable additional-train estimate (75% to 80%).
- Phase 8 provides bounded immutable scenario estimates for new train load,
  maintenance capacity reductions, and hypothetical links. It returns baseline,
  estimate, deltas, and an input checksum without mutating graph/history data.
- Phase 9 adds operations/release, backup/restore, rollback, and SBOM-generation
  documentation tied to the locked manifests and bounded default deployment.
- Phase 9 local verification passed: `pip-audit` reported no known
  vulnerabilities after upgrading locked pytest to 9.1.1; pytest (83 passed),
  Ruff, mypy, frontend lint/build, and Compose configuration also passed.
- CI now runs a full-reachable-history Gitleaks scan before the build and test
  job. A finding fails the release pipeline; it is preventative repository
  evidence, not proof that deployed secret management is approved.
- Frontend `npm audit` reported no vulnerabilities after upgrading the ESLint
  chain; the upgraded rules exposed and fixed a render-time MapLibre callback-ref
  mutation. A clean-clone run now supports the documented pre-build `503` state.
- A local axe-core 4.12.1 audit of the built explorer completed with zero
  accessibility violations using a Chrome 150-matched driver.
- Runtime graph, history, and forecast inputs are configurable through
  project-root-confined environment paths. Startup fails closed when configured
  history/forecast station or section identities do not match the graph.
- The explorer reads dynamic coverage metadata and provides a real API-backed
  scenario form. Browser verification passed for route comparison and an
  additional-train estimate (fixture utilisation 75% to 80%).
- MapLibre is lazy-loaded, reducing the initial production JavaScript bundle
  from 1,269 KB to 209 KB (about 83%); the map code remains a deferred chunk.
- Production mode now fails closed on local/wildcard hosts, demo-scoped graph
  manifests, missing approval references, or synthetic graph/history/forecast
  inputs. Production responses add HSTS; Compose is read-only, capability-free,
  and `no-new-privileges`.
- Approved canonical bundles now have a one-command release path that validates
  topology/provenance, refuses synthetic operational inputs and overwrites, and
  emits checksum-pinned graph/manifest proof. Ignored runtime data mounts
  read-only through Compose.
- A data-build-only pyosmium importer now checksum-verifies OSM and reviewed
  station-master inputs, reconciles station codes, uses disk-backed node
  locations, compresses track topology into adjacent-station sections, and
  fails on insufficient coverage, ambiguity, disconnection, or geometry drift.
  Missing/mixed gauge remains `unknown` and blocks operational release.
- The importer now recognizes tagged station-area ways, rejects spatially
  separated duplicate station refs, and bounds identity snapping at five
  kilometres. A separate checksum-pinned candidate export produces an
  explicitly unapproved CSV review queue plus missing/duplicate quality report
  without pretending to be a station master.
- A public Wikidata P5696 export produced 9,590 CC0 Indian Railways
  station-code candidates (seven duplicate codes and seven missing
  coordinates); every row is explicitly `needs_review` and remains outside
  runtime inputs and the station-master contract.
- A dated Geofabrik India extract (`india-260701.osm.pbf`) was downloaded
  locally, publisher-MD5 and SHA-256 verified, and scanned into 14,667 OSM
  station candidates (11,515 coded, 3,152 uncoded, 485 duplicate codes).
  Reconciliation against Wikidata found 8,433 shared unique codes. These are
  review-priority inventories only: no row is approved or loaded into runtime.
- A stdlib live-release verifier now requires HTTPS/HSTS in production and
  proves health, readiness, homepage, graph metadata, deployed mode,
  non-synthetic state, dataset identity, graph checksum, and security headers.
  Local proof passed all four endpoints against the built source service.
- Process-local rate-limit state is LRU-bounded to prevent rotating-client
  memory growth. `/api/metrics` provides low-cardinality Prometheus uptime,
  response-status, duration, and rate-limit evidence; pilot SLO/alert targets
  are documented without claiming deployed attainment.
- The declared PostgreSQL/PostGIS foundation now has a SQLAlchemy 2 canonical
  schema, Alembic migration, immutable transactional bundle import, quarantine
  evidence, SRID 4326 station/section geometry with GIST indexes, and
  checksum-pinned graph materialization back out of the database.
- CI now starts PostgreSQL 17/PostGIS 3.5 to execute migration, transactional
  import, and checksum-pinned graph materialization. A local live drill also
  completed migration, idempotent import, dump/restore, and identical graph
  rebuild from a fresh restore database.
- Static-only runtime is now supported: empty history/forecast paths disable
  optional derived layers while preserving the graph explorer and routing API;
  analytics, forecast, and scenario endpoints fail explicitly with `503`.
- A real Chrome acceptance run in static-only mode verified explorer loading,
  station profile selection, declared NDLS-to-CSB route evidence with source
  provenance, disabled scenario controls, and no browser console warnings or
  errors.
- The static-only route benchmark measured 100 requests at p50 1.192 ms and
  p95 1.874 ms on Windows 11 / Python 3.14.3. This remains fixture-only local
  evidence and is not a national or production latency claim.
- Graph startup now defers weighted betweenness until station metrics are
  requested; route and readiness paths avoid that national-scale computation.

- Phase 1 radar baseline: eliminated O(V^2) bundle validation with `Counter`,
  added FastAPI lifespan caching and non-blocking 256-pivot sampled betweenness
  warm-up (`metrics_status`), indexed station search/facets/nearby queries,
  enabled trusted-proxy `X-Forwarded-For` resolution and `geolocation=(self)`,
  allowed multi-component national snapshots, added OSM chain-walk/turn-penalty/
  corridor-collapse hooks, and upgraded the explorer to viewport-scoped
  `/api/network/viewport` rendering with OpenFreeMap dark basemap fallback and
  no hardcoded demo defaults.

- Phase 2 dual-corridor vertical slice: extracted real curved OSM track
  geometries for `NDLS–CNB–PRYJ` and `SVDK–SINA` (Chenab Bridge) using
  `chain_walk` + `TurnPolicy`, added Alembic migration `0002_train_schedules`,
  implemented causal as-of `position_at()` with monotonic offsets, dwell
  compression, S-curve kinematics, and `uncertainty_km`, wired
  `/api/radar/active`, `/api/trains/*/runs*`, and `/api/sections/live-state`,
  and shipped the 60fps MapLibre radar UI with uncertainty halos, heatmap
  toggle, `-12h` to `+4h` Time-Scrub bar, and Train Inspector.

- Phase 3 junction sweeps, hierarchical priors, ripple-delay, trackside radar &
  crowd anchoring: evolved persistence via Alembic `0003_phase3_sweeps_and_sightings`,
  added `ReplayJunctionBoardProvider` + env-gated `HttpJunctionBoardProvider`
  with per-source `CircuitBreaker` and multi-day idempotent `JunctionSweeper`,
  wired 3-tier `DelayPriorEngine` (`p50`/`p90` fog-spread uncertainty), added
  `GET /api/trains/nearby` (with explicit `1 - f` polyline reversal + PostGIS
  `ST_LineLocatePoint` helper), `POST /api/sightings` (geo-fence,
  spatio-temporal plausibility, rate limiter, 2-device corroboration),
  `GET /api/sections/{section_id}/ripple`, `live_overlay=true` scenario mode,
  Trackside Radar + Pin-Drop + Ripple Risk UI, and headless Playwright Chromium
  E2E verification (`frontend/e2e/radar.spec.ts`, 1 passed with 0 console/page
  errors; backend pytest 106 passed; `/api/trains/nearby` p50 2.467 ms / p95
  3.228 ms).

- Phase 4 national India geometry, PMTiles v3 & National Pulse: migrated schema
  via `0004_phase4_national_scale.py`, built `data/local/railify-national.db`
  (8,391 OSM+Wikidata stations, 33,358 sections, 12,400 trains / 101,799 route
  legs with `data_provenance="mixed"`), generated Windows-native PMTiles v3
  archive `data/local/india-rail.pmtiles` (`12.3 MB`, `z4–z10`), served byte-range
  PMTiles & `.mvt` tiles (`app/tiles.py`), added `GET /api/radar/pulse`, and
  implemented zoom-tiered radar decluttering.

- Phase 5 3D DEM terrain, USBRL Chenab Bridge Ride, camera-follow & production
  hardening:
  - Fixed vector source `maxzoom: 10` overzoom in `frontend/src/rail-map.tsx`
    and added `data_provenance` filtering (`all` | `real_timetable`) across
    `/api/radar/active`, `/api/radar/pulse`, and the National Pulse HUD.
  - Added bounded offline Terrarium RGB PNG DEM tiles (`app/terrain.py`,
    `scripts/build_phase5_terrain.py`, `data/phase5/usbrl-terrain.sqlite` with
    230 `z8–z12` tiles) served at `/api/terrain/{z}/{x}/{y}.png` + `/api/terrain/config`
    with `ETag`/`Cache-Control`, env override (`RAILIFY_TERRAIN_TILE_URL`), and
    CSP allowlist.
  - Added `GET /api/trains/{number}/runs/{start_date}/elevation` with Chenab
    Rail Bridge (`359 m` clearance), Anji Khad Bridge (`331 m`), and Pir Panjal
    Tunnel spans, plus elevated WebGL custom viaduct layer
    (`usbrl-bridge-viaduct-3d`) to prevent terrain gorge-draping.
  - Implemented smooth single-`rAF` `jumpTo()` Follow Train camera (+300 m
    look-ahead, shortest-arc circular smoothing, auto-3D Cinema Ride `pitch: 62`
    on `corridor_3d_ready`, instant user-input release + Re-lock chip, and
    synchronized SVG elevation & grade HUD).
  - Shipped fast lazy `__slots__` runtime (`app/runtime.py` supporting
    `RAILIFY_RUNTIME_BACKEND=national_sqlite|postgres|dual_corridor`) with
    `sys.intern`, post-boot `gc.collect()`, bounded LRU frame/leg caches, and
    lightweight `SlotsLegSpan` queries (`get_train_leg_spans`), `/healthz` &
    `/readyz`, Alembic `0005_phase5_terrain_and_ops.py` (`sweeper_leases` lock
    table + `RAILIFY_SWEEPER_ENABLED=false`), Prometheus latency histograms, and
    `scripts/release_preflight.py`.
  - Upgraded `scripts/build_national_schedules.py` to build a 100%
    `real_timetable` national SQLite dataset (`9,880` snapped stations,
    `13,577` sections, `93.55%` largest broad-gauge coverage; `5,306` real
    trains, `384,334` stops, `379,028` legs with `96.89%` A* corridor snapping,
    `0` synthetic trains; `data/local/india-rail.pmtiles` `4,702,149` bytes),
    offset the 3D Chenab bridge label above the viaduct layer, and stabilized
    mobile layout shift (`CLS 0.0978`, `Accessibility 100`).
  - Release preflight (`scripts/release_preflight.py`) passed all gates: `ruff`,
    `mypy app` (27 files), `alembic check`, `pytest` (`117 passed`), ESLint (`0`
    errors/warnings), Vite production build, national SQLite (`2.206 s` boot,
    `291.5 MB` RSS, `6.71 ms` p95 radar, `6.23 ms` p95 Kanpur trackside,
    `data_provenance="real_timetable"`), Playwright Chromium E2E (`2 passed`:
    `radar.spec.ts` + `national.spec.ts`, zero console/page/404 errors), and
    `capture:screenshots` (`10/10` desktop/mobile layout checks with zero
    overlaps or horizontal overflow).

- Track B production container/proxy deployment, live junction-board adapter
  wiring & operational readiness:
  - Added `sqlite-lite` and `postgres` profiles in `compose.yaml`,
    `compose.prod.yaml`, and `deploy/Caddyfile` (`read_only: true`, non-root,
    `cap_drop: [ALL]`, `no-new-privileges:true`, HSTS/CSP, un-gzipped `206`
    PMTiles/terrain, internal-only `/api/metrics`, trusted-proxy
    `X-Forwarded-For`). All five `docker compose ... config --quiet` checks
    passed.
  - Added idempotent `scripts/load_national_to_postgres.py` and PostGIS EWKB
    hex `LineString` decoding in `app/runtime.py`.
  - Upgraded `HttpJunctionBoardProvider` (`railify_standard_v1` strict adapter,
    secret redaction, `httpx`, `RetryPolicy`, `CircuitBreaker`) and
    `BackgroundSweeperService` (12-hub rotation, rolling 48h `run_events`
    eviction), wired into FastAPI `lifespan` with `/readyz` and
    `/api/radar/pulse` telemetry + National Pulse HUD status badge.
  - Expanded `scripts/verify_deployment.py` (`verify_operational_smoke`) and
    added `tests/test_track_b_ops.py` (`5 passed`).
  - Updated `docs/OPERATIONS.md`, `docs/ARCHITECTURE.md`, `README.md`, and
    `CHANGELOG.md`.

## Open verification and release gates

- No public Alpha deployment exists; no approved backend host is configured.
- Production host configuration, deployed edge-header verification, rollback
  evidence, target-host restore evidence, and an independent acceptance run
  remain required.
- Indian Railways use requires a licence-reviewed authoritative station/network
  input plus an approved operational-data provider; neither is shipped or faked.
- Phase 2 nationwide static-graph coverage and Phase 4 public Alpha deployment
  remain incomplete; later-phase code does not waive those earlier exit gates.
- A pinned national extract and national-scale candidate evidence now exist
  locally, but no authoritative station master has been approved, so the
  importer still cannot produce an operational national graph.
- Repository is private, so GitHub private vulnerability reporting is unavailable.
  The monitored contact in `SECURITY.md` is the current reporting path.

## Fixture boundary

`data/demo/north-central-demo.v1.json` contains two ODbL OSM station nodes and one clearly marked derived test link. Phase 4 is proven only for this bounded corridor. Before Railify claims national geographic network coverage, it must ingest a reproducible, licence-reviewed OSM/Geofabrik extract and reconcile it against a verified station master.

## Next phase

Use the static-only Alpha path for the next local/browser acceptance pass, then
run the pinned importer against an approved national station master and dated
India extract. Review its coverage/quality report before enabling derived
layers, and only then deploy to an approved backend host with live
health/header/rollback and acceptance proof.
