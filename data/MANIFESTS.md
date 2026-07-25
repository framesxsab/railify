# Graph build declarations

Every graph build starts from a committed JSON declaration under `data/manifests/`.
The declaration pins the canonical checksum of its versioned input and gives a
destination under ignored `data/builds/`. The build rejects checksum drift and
paths that escape the checkout.

The existing `north-central-demo.graph.v1.json` declaration is intentionally a
bounded ODbL demo corridor. It does **not** demonstrate national coverage or
authoritative station identities. A future OSM/Geofabrik input must record its
licence review, source/version, reproducible transform, and honest coverage
before it is declared here.

Declarations use `use_scope` (`demo`, `pilot`, or `operational`). Operational
scope requires an external `approval_reference`; production startup also
rejects every configured dataset marked `synthetic: true`. These fields record
governance decisions but do not create data rights or replace source review.

Prepare a reviewed canonical bundle and its graph release:

```powershell
uv run python scripts/prepare_graph_release.py `
  --id india-approved-graph-v1 `
  --input data/local/india-network.v1.json `
  --output data/builds/india-network.graph.v1.json `
  --manifest data/local/india-network.graph.v1.manifest.json `
  --coverage-label "approved operational coverage" `
  --coverage-note "Coverage approved under the referenced review." `
  --use-scope operational `
  --approval-reference "IR-DATA-APPROVAL-REFERENCE"
```

The command refuses invalid or disconnected topology, geometry endpoint drift,
synthetic operational data, path escapes, missing approval references, and
accidental overwrite. It emits station/edge counts plus canonical input and
graph checksums. `data/local/` and `data/builds/` are ignored; Compose mounts
`RAILIFY_DATA_DIR` read-only at `/app/data/local`.
