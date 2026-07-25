# Demo data

`demo/north-central-demo.v1.json` contains two ODbL OpenStreetMap Indian
Railways station nodes retrieved through Overpass API on 2026-07-24. Its one
connecting section is a Railify-derived straight-line test link, not track
geometry or route distance. It must not be used for railway operations,
traveller advice, or national coverage claims.

Its committed build declaration pins a canonical input checksum and writes an
ignored, reproducible graph artifact.

Validate it from repository root:

```powershell
uv run python scripts/validate_demo_data.py
uv run python scripts/build_graph_snapshot.py
```

The graph build writes `data/builds/north-central-demo.graph.v1.json` and
prints its input and artifact checksums. See [build declarations](MANIFESTS.md)
for the containment and coverage rules.

`demo/north-central-forecast-features.v2.json` and its reproducible evaluation
artifact are synthetic hourly Phase 7 fixtures. They contain no railway
operational history. Rebuild the evaluation with:

```powershell
uv run --group forecast python scripts/build_forecast_evaluation.py --force
```

The next data milestone replaces this bounded source-derived fixture with a
reproducibly downloaded, licence-reviewed OSM/Geofabrik extract. Only then may
Railify present national geographic network coverage.

Reviewed canonical inputs can be prepared with
`scripts/prepare_graph_release.py`; see [graph build declarations](MANIFESTS.md).
Raw OSM PBF plus reviewed station identities can first be converted using the
[OSM import runbook](OSM_IMPORT.md). Neither command approves a source.
