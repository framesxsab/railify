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
