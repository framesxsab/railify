# Phase 1 data dictionary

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

The Phase 1 importer rejects duplicate station codes, duplicate section IDs,
and section endpoints without a known station. Valid imports use a canonical
content hash, so re-importing identical data is idempotent.
