# Performance evidence

Railify records local latency evidence against the exact bounded fixture it
ships. This is not a national-network or production-capacity benchmark.

Run the reproducible API measurement after the graph and dependencies are
installed:

```powershell
uv run python scripts/benchmark_route_api.py --runs 100
```

The command warms the bounded `NDLS` to `CSB` route once, then measures 100
in-process FastAPI route requests using `TestClient`. It prints fixture ID,
run count, p50/p95 milliseconds, Python version, and operating-system details.
The run count remains below the public rate-limit ceiling. Record the emitted
JSON in the implementation status only for the hardware on which it was run.

The Phase 3 target is p95 below two seconds on the declared fixture/hardware.
It does not establish a latency claim for a national graph, live data, or a
deployed service.

The 2026-09-15 static-only run on Windows 11 / Python 3.14.3 measured 100
requests at p50 1.192 ms and p95 1.874 ms. Disabling derived inputs did not
change the bounded route path; this is still fixture-only evidence.

## Frontend bundle

The production build lazy-loads MapLibre. The initial JavaScript bundle fell
from 1,269 KB to 209 KB (about 83%); the 1,056 KB map chunk loads only when the
map is rendered. These are local build artifact sizes, not network transfer or
deployed page-load measurements.

## Phase 1 national-scale benchmark

Measured via `uv run python scripts/benchmark_national_scale.py` on Windows 11 / Python 3.14.3
using valid station-code rows from `data/local/india-260701-station-candidates.csv`
(9,488 stations) paired with synthetic 2-nearest-neighbour links (11,113 sections):

| Benchmark | Metric | Result |
|---|---|---|
| Dataset size | Stations / Sections | 9488 / 11113 |
| `validate_bundle` (old `list.count`) | Wall time | 2287.90 ms |
| `validate_bundle` (new `Counter`) | Wall time | 10.61 ms |
| `build_graph_snapshot` | Wall time | 523.53 ms |
| `GraphIntelligence.__init__` | Wall time | 292.16 ms |
| `search_stations` (200 queries) | p50 / p95 | 3.419 ms / 5.427 ms |
| `nearby_stations` (200 queries) | p50 / p95 | 0.035 ms / 0.226 ms |
| `GET /api/network/viewport` z5 (100x) | p50 / p95 | 38.91 ms / 85.85 ms |
| `GET /api/network/viewport` z10 (100x) | p50 / p95 | 5.23 ms / 6.08 ms |
| Sampled betweenness (256 pivots) | Background warm-up | 5891.3 ms |
| `GET /api/stations/{code}` during warm-up | Latency / status | 45.52 ms (`computing`) |

## Phase 2 radar endpoint benchmark

Measured via `uv run python scripts/benchmark_radar_api.py` on Windows 11 / Python 3.14.3
against the dual-corridor vertical-slice bundle (`dual-corridor.v1.json` +
`dual-corridor-schedules.v1.json`, 5 concurrent active trains across `NDLS–CNB–PRYJ`
and `SVDK–SINA`):

| Endpoint | Runs | Active trains | Payload | p50 | p95 |
|---|---|---|---|---|---|
| `GET /api/radar/active` | 100 | 5 | 11.04 KB | 1.942 ms | 2.476 ms |

## Phase 3 radar & bidirectional trackside benchmark

Measured via `uv run python scripts/benchmark_radar_api.py` on Windows 11 / Python 3.14.3
against the dual-corridor vertical-slice bundle (`dual-corridor.v1.json` +
`dual-corridor-schedules.v1.json`, 6 concurrent active trains with hierarchical historical
priors and ripple-delay analysis across `NDLS–CNB–PRYJ` and `SVDK–SINA`):

| Endpoint | Runs | Scope / Result | Payload | p50 | p95 |
|---|---|---|---|---|---|
| `GET /api/radar/active` | 100 | 6 active trains | 12.97 KB | 2.102 ms | 2.925 ms |
| `GET /api/trains/nearby` | 100 | `CNB–FTP` pin (`just_passed=1`, `approaching=3`) | 1.83 KB | 2.467 ms | 3.228 ms |

## Phase 4 national India-scale benchmark (8,391 stations / 12,400 trains)

Measured via `uv run python scripts/benchmark_phase4_national.py` on Windows 11 / Python 3.14.3
against `data/local/railify-national.db` (8,391 OSM+Wikidata snapped stations, 33,358 chain-walk
compressed sections, 94.58% largest broad-gauge backbone coverage; 12,400 templates / runs
with `data_provenance="mixed"` — 3 real dual-corridor trains + 12,397 `synthetic_scale_fixture`
trains; **4,180 concurrently active trains** at `2026-07-02T14:30:00+05:30`) and
`data/local/india-rail.pmtiles` (12.337 MB, 2,660 zoom-layered MVT v2 tiles across `z4–z10`).

| Endpoint / Stage | Runs | Scope / Result | Payload | p50 | p95 |
|---|---|---|---|---|---|
| National SQLite load | 1 | 33,358 sections + 12,400 runs + 101,799 legs | — | 11.32 s | — |
| Cold national `RadarFrame` | 1 | 4,180 active trains + ripple + spatial grid | — | 524.51 ms | — |
| `GET /api/radar/active?bbox=68,6,97,36&zoom=5` | 100 | 250 / 4,180 active (flagship + delayed declutter) | 92.10 KB | 9.096 ms | 10.982 ms |
| `GET /api/radar/active?bbox=77,25,82,29&zoom=10` | 100 | 412 / 412 active in corridor bbox | 151.44 KB | 2.891 ms | 3.653 ms |
| `GET /api/radar/pulse` | 100 | 4,180 active trains, 5 top bottlenecks | 1.29 KB | 18.643 ms | 20.960 ms |
| `GET /api/trains/nearby` | 100 | Kanpur (`CNB`) pin (`just_passed=2`, `approaching=4`) | 2.55 KB | 17.709 ms | 24.738 ms |
| `GET /api/tiles/india-rail.pmtiles` (`Range`) | 100 | `206 Partial Content` (`bytes=0-4095`, 12.337 MB archive) | 4.00 KB | 1.441 ms | 2.374 ms |
| `GET /api/tiles/5/{x}/{y}.mvt` | 100 | National trunk vector tile (`200 OK`) | 664.62 KB | 3.477 ms | 3.946 ms |
| `GET /api/tiles/10/{x}/{y}.mvt` | 100 | Full-geometry Delhi corridor MVT (`200 OK`) | 240.58 KB | 2.326 ms | 2.844 ms |

## Phase 5 lazy national runtime, USBRL 3D terrain & release preflight

Measured via `uv run python scripts/release_preflight.py` on Windows 11 / Python 3.14.3 with
`RAILIFY_RUNTIME_BACKEND=national_sqlite` against `data/local/railify-national.db` (**9,880**
snapped OSM+Wikidata stations, **13,577** chain-walk compressed sections, **93.55%** largest
broad-gauge backbone coverage; **5,306** templates / **384,334** stops / **379,028** route legs /
**6,218** run instances with `100%` `data_provenance="real_timetable"` and `0` synthetic trains,
`96.89%` corridor-snapped via A* + `32,355` passing hints), `data/local/india-rail.pmtiles`
(`4,702,149` bytes), and `data/phase5/usbrl-terrain.sqlite` (`230` Terrarium RGB PNG tiles across
`z8–z12`, `9,949,184` bytes):

| Gate / Metric | Scope / Target | Measured Result |
|---|---|---|
| National SQLite lazy boot (`boot_seconds`) | Target `< 4.0 s` | `2.206 s` (`384,334` `__slots__` stops + `sys.intern` + lazy `SlotsLegSpan`) |
| Process RSS after radar + Trackside warm probes | Target `< 300.0 MB` | `291.5 MB` |
| `GET /api/radar/active?bbox=68,6,97,36&zoom=5` (`p95`) | 25x in-process `TestClient` | `6.71 ms` |
| `GET /api/trains/nearby?lat=26.4539&lon=80.3512&radius_km=5` (`p95`) | 25x Kanpur pin `TestClient` | `6.23 ms` |
| Backend quality gates | `ruff` + `mypy app` (27 files) + `alembic check` + `pytest` | All pass (`117 passed`) |
| Frontend lint & production build | ESLint (`0` errors/warnings) + Vite/TSC | `4.22 s` lint, `6.97 s` build |
| Headless Chromium E2E (`npm run test:e2e`) | `radar.spec.ts` (Chenab 3D ride + `z14` overzoom) & `national.spec.ts` | `2 passed` (`51.31 s`, zero console/page/404 errors) |
| Mobile Lighthouse (4G/CPU throttled, `national_sqlite`) | `Accessibility = 100`, `CLS < 0.10` | `Accessibility 100`, `CLS 0.0978`, `Performance 63` (`FCP 2.24 s`, `LCP 3.03 s`) |
