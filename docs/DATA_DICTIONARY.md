# Phase 1–2 data dictionary

| Entity | Required identity | Purpose |
|---|---|---|
| Dataset | stable lowercase ID | Logical source collection. |
| DatasetVersion | dataset plus semantic version | Immutable import contract. |
| Provenance | source, URL, licence, retrieval time, confidence | Required on data and records. |
| State / Zone | stable code and name | Station geography/railway administration. |
| Station | `station:{CODE}` | Point location and rail identity. |
| Section | `section:{FROM}-{TO}` | Directed/bidirectional physical connection. |
| Geometry | longitude/latitude line string | Section shape. |
| ValidationIssue | severity, code, record | Quarantine explanation. |
| SourceStationRecord | source record ID, raw code/name, provenance | Immutable source-specific station identity. |
| StationMatch | canonical station code, confidence, rationale | Deterministic reconciliation outcome. |
| GraphBuildDeclaration | input path/checksum, output path, coverage note | Reproducible bounded graph-build instruction. |
| GraphSnapshot | nodes, directed edges, manifest, checksum | Materialised routing graph artifact. |

The Phase 1 importer rejects duplicate station codes, duplicate section IDs,
and section endpoints without a known station. Valid imports use a canonical
content hash, so re-importing identical data is idempotent.

Phase 2 graph snapshots preserve station/section provenance, expand
bidirectional sections into two directed weighted edges, and reject
disconnected inputs or geometry endpoints that are not near their named
stations. The current snapshot declaration is a bounded demo, not a national
network representation.
