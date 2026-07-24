# Implementation status

## Current phase

Phase 2 — complete: declared static graph pipeline with bounded-coverage inputs.

## Completed

- Specification reviewed and phase plan created.
- Graphify map created and refreshed after Phase 2 architecture changes.
- Repository, API/UI baseline, Docker/Compose, CI, and contributor artifacts added.
- Dependency lock created; Ruff, mypy, and pytest pass locally.
- Compose configuration validates successfully.
- Docker image `railify:phase0` builds successfully; container smoke returned
  `200` for `/` and the expected payload for `/api/health`.
- Local `pip check` reports no broken requirements.
- Versioned Dataset/DatasetVersion, State, Zone, Station, Section, Geometry,
  Provenance, and ValidationIssue contracts added.
- ODbL OSM demo corridor imports deterministically, validates source
  attribution, quarantines invalid endpoint data, and exposes `/api/network/demo`.
- Phase 1 container image builds and the demo endpoint smoke passes.
- Raw source station records reconcile to canonical stations without overwriting
  source identifiers. Exact code/name-state matches are accepted; ambiguous and
  unknown records remain in a deterministic review queue.
- Declared graph builds pin canonical input checksums, keep paths inside the
  checkout, and materialise deterministic directed weighted snapshots with
  source provenance, build statistics, and artifact checksums.
- Graph validation rejects invalid source records, geometry endpoints far from
  their stations, and disconnected topology. The declared build command and
  15-test regression suite pass locally.

## Exit gate remaining

- Run the external `pip-audit` vulnerability audit after explicit approval for
  Railify dependency metadata to be sent to the selected vulnerability service.
- Confirm clean-clone local run instructions on a second machine or checkout
  before the first public release.

## Fixture boundary

`data/demo/north-central-demo.v1.json` contains two ODbL OSM station nodes and
one clearly marked derived test link. The declared Phase 2 pipeline is proven
only for this bounded corridor. Before Railify claims national geographic
network coverage, it must ingest a reproducible, licence-reviewed
OSM/Geofabrik extract and reconcile it against a verified station master.

## Next phase

Phase 3: public graph-intelligence API: station search/profile, bounded route
queries, alternatives, graph metadata, and explainable metrics.
