# Phase 1-4 data dictionary

| Entity | Required identity | Purpose |
|---|---|---|
| Dataset | stable lowercase ID | Logical source collection. |
| DatasetVersion | dataset plus semantic version | Immutable import contract. |
| Provenance | source, HTTP(S) URL, licence, retrieval time, confidence | Required on data and records. |
| State / Zone | stable code and name | Station geography/railway administration. |
| Station | `station:{CODE}` | Point location and rail identity. |
| Section | `section:{FROM}-{TO}` | Directed/bidirectional physical connection. |
| Geometry | longitude/latitude `LineString` | Section shape. |
| ValidationIssue | severity, code, record | Quarantine explanation. |
| SourceStationRecord | source record ID, raw code/name, provenance | Immutable source-specific station identity. |
| StationMatch | canonical station code, confidence, rationale | Deterministic reconciliation outcome. |
| GraphBuildDeclaration | input path/checksum, output path, coverage note | Reproducible bounded graph-build instruction. |
| GraphSnapshot | nodes, directed edges, manifest, checksum | Materialised routing graph artifact. |
| Station profile | station, adjacent nodes, transparent graph metrics | Read-only view over a verified snapshot. |
| Route result | ordered stations, sections, declared distance, provenance | Bounded shortest-path response, not a timetable route. |
| Explorer filter | state/zone/search predicate | Browser-only view filter; it never expands API or graph coverage. |
| Evidence rail | graph snapshot stats, checksum, source, licence | Visible user-facing provenance and scope reminder. |

The importer rejects duplicate station codes, duplicate section IDs, unknown section endpoints, invalid geometry types, and invalid source URLs. Valid imports use a canonical content hash, so re-importing identical data is idempotent.

Graph snapshots preserve station/section provenance, expand bidirectional sections into two directed weighted edges, and reject disconnected inputs or geometry endpoints that are not near their named stations. The current declaration is a bounded demo, not a national network representation.

Routing minimises declared section distance and uses stable edge identifiers to break ties. Alternative routes use a bounded deterministic loopless k-shortest-path calculation. Station importance exposes normalised directed degree and weighted directed betweenness; corridor importance is their mean. These metrics do not represent traffic, capacity, frequency, or operational criticality.

Station search and nearby lookup use bounded offset pagination. Responses state the requested `offset` and `limit`, and provide `next_offset` only when another page exists in the declared snapshot.

The explorer uses only station coordinates and section links from the declared snapshot. Its interactive map is a bounded visualisation, not a base map or national graph. State and zone controls filter currently loaded nodes; they do not claim complete state or zone coverage.
