# Implementation status

## Current phase

Phase 9 local hardening is implemented; public-release acceptance remains open.
acceptance remains open; history is synthetic and the controlled-data connector
is disabled by default, so this is not a claim of live operational coverage.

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
- A real-browser snapshot on the final source-build layout showed the rendered explorer, interactive map controls, bounded-coverage notice, station profile, and station provenance. The browser runner was unable to complete a later post-search snapshot because the environment exhausted external tool usage, not because of an application error.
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
- Phase 7 provides a versioned synthetic train/holdout evaluation, historical
  median and rolling-mean MAE, zone breakdown, and an explicit release gate.
  The tied fixture candidate is correctly marked `not_released`; no prediction
  endpoint presents a forecast as operational truth.
- Phase 8 provides bounded immutable scenario estimates for new train load,
  maintenance capacity reductions, and hypothetical links. It returns baseline,
  estimate, deltas, and an input checksum without mutating graph/history data.
- Phase 9 adds operations/release, backup/restore, rollback, and SBOM-generation
  documentation tied to the locked manifests and bounded default deployment.
- Phase 9 local verification passed: `pip-audit` reported no known
  vulnerabilities after upgrading locked pytest to 9.1.1; pytest (47 passed),
  Ruff, mypy, frontend lint/build, and Compose configuration also passed.
- Frontend `npm audit` reported no vulnerabilities after upgrading the ESLint
  chain; the upgraded rules exposed and fixed a render-time MapLibre callback-ref
  mutation. A clean-clone run now supports the documented pre-build `503` state.
- A local axe-core 4.12.1 audit of the built explorer completed with zero
  accessibility violations using a Chrome 150-matched driver.

## Open verification and release gates

- No reproducible axe-core accessibility audit has passed. The earlier local driver version was incompatible with installed Chrome, and the current environment could not continue external browser-tool calls after its usage limit was reached. This is not an accessibility pass or a reported accessibility defect.
- The full rendered browser route/search regression needs to be rerun in an environment with browser tooling available, then added to the release evidence or CI.
- `pip-audit` still needs a permitted live vulnerability-service run.
- An independent clean-clone run remains required, even though startup now has unit coverage for an absent materialised graph artifact and the documented source-build path is explicit.
- No public Alpha deployment exists. A deployed Alpha, production host configuration, deployment/edge-header verification, rollback procedure, and independent acceptance run remain required before declaring the `0.1 Alpha` release gate complete.
- Before public release, maintainers must enable GitHub private vulnerability reporting or publish a monitored security contact.

## Fixture boundary

`data/demo/north-central-demo.v1.json` contains two ODbL OSM station nodes and one clearly marked derived test link. Phase 4 is proven only for this bounded corridor. Before Railify claims national geographic network coverage, it must ingest a reproducible, licence-reviewed OSM/Geofabrik extract and reconcile it against a verified station master.

## Next phase

Close the external Alpha gates: axe-core, clean-clone, public deployment/edge
headers and rollback proof, plus maintainer security-contact configuration.
