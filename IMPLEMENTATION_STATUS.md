# Implementation status

## Current phase

Phase 1 — complete: versioned contracts and deterministic open demo corridor.

## Completed

- Specification reviewed and phase plan created.
- Graphify map created; refresh after meaningful architecture changes.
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

## Exit gate remaining

- Run the external `pip-audit` vulnerability audit after explicit approval for
  Railify dependency metadata to be sent to the selected vulnerability service.
- Confirm clean-clone local run instructions on a second machine or checkout
  before the first public release.

## Fixture boundary

`data/demo/north-central-demo.v1.json` contains two ODbL OSM station nodes and
one clearly marked derived test link. Phase 2 must ingest a reproducible,
licence-reviewed OSM/Geofabrik extract before Railify claims national geographic
network coverage.

## Next phase

Phase 2: national static graph pipeline, source reconciliation, and a
reproducible OSM/Geofabrik-derived graph build.
