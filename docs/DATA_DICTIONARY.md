# Phase 1-8 data dictionary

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
| Database import run | canonical content hash, dataset ID, status, issues | Immutable accepted/quarantined import evidence. |
| Persisted station / section | dataset version plus canonical ID, SRID 4326 geometry | PostGIS spatial review source for materialized graph snapshots. |
| SourceStationRecord | source record ID, raw code/name, provenance | Immutable source-specific station identity. |
| StationMatch | canonical station code, confidence, rationale | Deterministic reconciliation outcome. |
| OSM station review candidate | OSM feature ID/type, raw code source, name, point, review status | Non-authoritative queue for independent station-master review. |
| GraphBuildDeclaration | input path/checksum, output path, coverage note | Reproducible bounded graph-build instruction. |
| GraphSnapshot | nodes, directed edges, manifest, checksum | Materialised routing graph artifact. |
| Station profile | station, adjacent nodes, transparent graph metrics | Read-only view over a verified snapshot. |
| Route result | ordered stations, sections, declared distance, provenance | Bounded shortest-path response, not a timetable route. |
| Explorer filter | state/zone/search predicate | Browser-only view filter; it never expands API or graph coverage. |
| Evidence rail | graph snapshot stats, checksum, source, licence | Visible user-facing provenance and scope reminder. |
| RouteVariant / Trip / ServiceDay / StopTime | stable route/trip identifiers plus service date and stop sequence | GTFS-like schedule contracts for reproducible history. |
| HistoricalEvent | service date, trip, station, delay minutes | Versioned, source-scoped delay observation. |
| CapacitySnapshot | service date, section, observed/capacity units | Versioned capacity observation used for utilisation. |
| Operational analytics | history checksum, formulae, uncertainty | Fixture-only density, utilisation, and bottleneck read model. |
| ControlledEvent | provider event ID, timestamp, private payload | Internal-only connector payload; never a public API response. |
| Connector status | state, provider label, retention, retry policy | Secret-free health surface for a controlled provider boundary. |
| Forecast feature snapshot | UTC hour, station, section, zone, horizon, schedule/delay/utilisation features | Time-ordered offline feature evidence. |
| Forecast evaluation | holdout predictions, MAE by zone/horizon, error bins, registry | Median/rolling/boosting release gate; no operational prediction surface. |
| Scenario estimate | bounded actions, input checksum, baseline/estimate deltas | Immutable fixture-only planning estimate, not dispatch advice. |

The importer rejects duplicate station codes, duplicate section IDs, unknown section endpoints, invalid geometry types, and invalid source URLs. Valid imports use a canonical content hash, so re-importing identical data is idempotent.

Graph snapshots preserve station/section provenance, expand bidirectional sections into two directed weighted edges, and reject disconnected inputs or geometry endpoints that are not near their named stations. The current declaration is a bounded demo, not a national network representation.

Routing minimises declared section distance and uses stable edge identifiers to break ties. Alternative routes use a bounded deterministic loopless k-shortest-path calculation. Station importance exposes normalised directed degree and weighted directed betweenness; corridor importance is their mean. These metrics do not represent traffic, capacity, frequency, or operational criticality.

Station search and nearby lookup use bounded offset pagination. Responses state the requested `offset` and `limit`, and provide `next_offset` only when another page exists in the declared snapshot.

The explorer uses only station coordinates and section links from the declared snapshot. Its interactive map is a bounded visualisation, not a base map or national graph. State and zone controls filter currently loaded nodes; they do not claim complete state or zone coverage.

Phase 5 history is currently a synthetic fixture. Section utilisation is total
observed units divided by total declared capacity units. Station density is the
mean of normalised scheduled-stop count, mean delay, and adjacent utilisation.
Those values are illustrative fixture analytics, not operational truth.

Phase 6 defaults to no controlled connector. The future worker boundary only
accepts replay-safe event IDs, prunes private payloads on its retention window,
and publishes status without payloads or credentials. An actual provider needs
separate approval before implementation or configuration.
