# Railify implementation plan

## Product contract

Railify is an open-source Indian Railways graph-intelligence platform. It must
ship useful static routing and station intelligence before controlled live data,
forecasting, or planning claims. It is decision support, never dispatch control.

## Build rules

- Code: Apache-2.0. Open data and controlled data stay physically separated.
- Every dataset, record, metric, and API response carries source, licence,
  retrieval time, version, and confidence/provenance.
- Start one deployable modular service. Do not start with microservices, Neo4j,
  Redis, OpenSearch, a lakehouse, or a GNN.
- Core stack: Python + FastAPI, PostgreSQL + PostGIS, SQLAlchemy/Alembic,
  NetworkX, React + TypeScript + MapLibre. Containerise with Docker Compose.
- Add a dependency only after native platform or current stack cannot meet a
  measured requirement.
- UI: every visible element must support an action, communicate data scope or
  provenance, present a result/state, or improve accessibility; avoid
  decorative-only interface elements.
- Run Graphify before a new phase and after architecture changes:
  `graphify update . --force`. Keep `graphify-out/` local-only.
- Phase closes only with tests, lint/type checks, docs/status update, migration
  proof where relevant, and a fresh Graphify update.

## Architecture evolution

```text
Open source files -> validated versioned datasets -> Postgres/PostGIS
  -> FastAPI graph/routing/analytics API -> React map and explorer
  -> approved live connector + event history -> forecasts -> simulations
```

`NetworkX` serves initial graph queries from materialised database snapshots.
Introduce a graph database only if profiling shows that required traversals or
graph algorithms cannot meet published latency targets. Introduce a worker and
queue only when ingestion/training exceeds request-time work.

## Phases

### Phase 0 — Repository, governance, and reproducible local baseline

**Build**

- Initialise Git, Apache-2.0 licence, README, Code of Conduct, Contributor
  Guide, security policy, issue/PR templates, changelog, ADR folder, and
  `IMPLEMENTATION_STATUS.md`.
- Create backend/frontend/container skeleton, `.env.example`, CI, pre-commit
  checks, Docker Compose, health/readiness endpoints, and sample-data policy.
- Document data classification: `open`, `public-query`, `controlled`,
  `derived`; prohibit committing restricted payloads and secrets.

**Exit gate**

- Fresh clone reaches local UI/API with one command; CI runs format, lint,
  type checks, tests, dependency audit, and image build.

### Phase 1 — Canonical data contracts and small open demo network

**Build**

- Versioned schemas: Station, Section, Geometry, Zone, State, Dataset,
  DatasetVersion, Provenance, and ValidationIssue.
- Seed a clearly bounded open-data demo corridor from OSM/Geofabrik-derived
  inputs; include a hand-reviewed fixture set for deterministic tests.
- Build import validation: stable identifiers, coordinates, duplicate handling,
  gauge/direction rules, geometry checks, source attribution, and quarantine.

**Exit gate**

- Import is idempotent; every displayed station/section links to source and
  licence; data quality report and reproducibility command are published.

### Phase 2 — National static graph pipeline

**Build**

- Expand import pipeline toward nationwide station and section coverage.
- Reconcile aliases and source-specific station codes without overwriting raw
  source records. Preserve canonical-match confidence and review queue.
- Materialise directed, weighted routing graph snapshots with build manifest,
  statistics, and artifact checksum.

**Exit gate**

- Repeatable graph build from declared inputs; validation suite catches broken
  topology, disconnected components, bad geometries, and provenance loss.
- Publish coverage limits honestly; do not claim complete national fidelity
  without a verified authoritative station master.

### Phase 3 — Public API and graph intelligence core

**Build**

- Station search/profile, nearby stations, graph metadata, weighted shortest
  path, and k-alternative paths APIs.
- Metrics: degree, betweenness, corridor importance, and explainable station
  importance. Cache only after profiling proves need.
- OpenAPI docs, pagination, query limits, rate limits, structured errors, and
  audit-safe request telemetry.

**Exit gate**

- Route correctness fixtures pass; p95 route query under 2 seconds on declared
  demo/national dataset hardware; every metric has formula and limitations.

### Phase 4 — Public map and explorer MVP (Alpha)

**Build**

- MapLibre national map, state/zone filters, station search, station profile,
  route compare, route explanation, source attribution, and accessibility
  baseline (keyboard, contrast, loading/error states).
- Graph explorer for bounded subgraphs only; never render national graph as a
  single browser graph.

**Exit gate**

- Deployed Alpha demonstrates static graph, routes, and station importance with
  sample and national-coverage labels; Playwright smoke and accessibility checks
  pass.

### Phase 5 — Operational analytics from reproducible history (Beta core)

**Build**

- GTFS-like schedule contracts (Trip, StopTime, ServiceDay, RouteVariant).
- Historical event and capacity snapshot contracts; section utilisation,
  delay ribbons, density score, bottleneck rankings, and methodology pages.
- Ingest only data that is licensed/approved or supplied as redistributable
  samples. Use synthetic fixtures for unavailable operational sources.

**Exit gate**

- Dashboard results are reproducible from versioned historical inputs;
  density/utilisation score explains component weights and uncertainty.

### Phase 6 — Controlled live-data connector boundary

**Build**

- Pluggable connector interface, credential isolation, backoff, observability,
  retention rules, replay-safe event ingestion, staleness detection, and
  connector status surface.
- Implement only an approved provider integration. Default deployment uses no
  controlled connector and remains fully functional with static/history data.

**Exit gate**

- No controlled response is committed, redistributed, or exposed without
  permission; outage/failure degrades to explicit stale/unavailable state.

### Phase 7 — Forecasting baseline and evaluation

**Build**

- Feature snapshots per station/section/hour; train historical median, rolling
  mean, and gradient-boosting baselines before any graph neural model.
- Time-based splits, zone/corridor breakdowns, model cards, prediction
  provenance, calibration/error dashboard, and rollbackable model registry.

**Exit gate**

- Candidate beats historical median on held-out MAE or is not released; metrics
  published by zone and horizon; no forecast presented as operational truth.

### Phase 8 — Scenario planning sandbox (v1)

**Build**

- New-train, new-link, and maintenance-block scenarios against immutable graph
  and capacity snapshots.
- Compare baseline vs scenario route/accessibility, utilisation, and bottleneck
  deltas. Label results as estimates, inputs, and assumptions.

**Exit gate**

- Scenario never mutates source data; deterministic fixture scenarios pass;
  guardrails reject unsafe/unsupported input ranges.

### Phase 9 — Open-source and production release hardening

**Build**

- Release docs, architecture/data dictionary/API docs, runbooks, backups,
  restore drill, observability dashboards, SLOs, dependency updates, SBOM,
  security scan, accessibility audit, performance/load test, and release notes.
- Deploy production Compose/Kubernetes manifests only if deployment scale needs
  Kubernetes; Compose remains supported for contributors and small hosts.

**Exit gate**

- Clean-clone setup verified; public demo deployment healthy; rollback tested;
  licence/attribution review complete; maintainer can reproduce data, API, UI,
  and release from documented commands.

## Milestones

| Release | Includes | Excludes |
|---|---|---|
| `0.1 Alpha` | Phases 0-4 | live data, ML, simulation |
| `0.2 Beta` | Phases 5-6 | forecast/simulation claims |
| `1.0` | Phases 7-9 | dispatch control, restricted-data redistribution |

## Non-negotiable acceptance checks

- API contract, unit, integration, migration, and end-to-end smoke tests.
- Synthetic/sample test data only in repository unless upstream licence permits
  redistribution.
- Security: secrets scan, dependency scan, least-privilege deployment config,
  rate limits, input validation, and vulnerability disclosure path.
- Data: schema/version/provenance validation and source/licence notice in UI.
- Performance: recorded dataset size, hardware, and p50/p95 benchmarks.
- Documentation: setup, architecture, ADRs, data dictionary, API, operations,
  limitations, and release notes remain current.

## First implementation slice

Start Phase 0, then build one narrow Phase 1 corridor end-to-end. Do not begin
nationwide scraping, real-time ingestion, Neo4j, or ML until that slice has a
reproducible data build, working route API, and map proof.
