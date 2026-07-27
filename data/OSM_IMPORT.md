# OSM network import

Railify can convert a pinned OpenStreetMap extract plus a reviewed station
master into its canonical graph bundle. This is a physical-topology starting
point, not operational authority.

## Sources and licence

- Use a dated Geofabrik India or zonal `.osm.pbf` extract, never an unpinned
  `latest` URL. Geofabrik publishes India and zonal extracts derived from
  OpenStreetMap: <https://download.geofabrik.de/asia/india.html>.
- OpenStreetMap data is ODbL-1.0 and requires attribution and share-alike
  handling for distributed derived databases:
  <https://www.openstreetmap.org/copyright>.
- Supply a separately reviewed station-master CSV. The Ministry of Railways
  catalog at <https://www.data.gov.in/catalog/railway-station> is a possible
  source lead, not automatic approval; verify currency, fields, access terms,
  and identity coverage before use.

Never commit controlled source files. Put local reviewed inputs under
`data/local/`.

## Build a station review queue

When no reviewed station master exists yet, extract a deterministic review
inventory from the same pinned OSM file:

```powershell
uv run --group data python scripts/extract_osm_station_candidates.py `
  --osm data/local/india-260724.osm.pbf `
  --osm-sha256 "<64-character SHA256>" `
  --output-csv data/local/india-station-candidates.csv `
  --report data/local/india-station-candidate-quality.json
```

For a one-off large extract on a machine with sufficient RAM, add
`--location-storage flex_mem`; the default disk-backed cache is safer for
repeatable low-memory builds.

The CSV includes coded and uncoded station/halt nodes plus station-area ways.
Every row is `needs_review`; the quality report is `not_approved` and lists
missing codes, duplicate codes, counts, and a candidate checksum. This output
is not the station-master schema and deliberately omits state and railway zone.
A human must reconcile identity, state, zone, currency, and licence against an
approved independent source before creating `stations.csv`.

## Independent open-code review source

Wikidata's Indian Railways station-code property is CC0 data and can provide a
second, independently maintained candidate inventory. It is not an authority
and must not be converted directly into `stations.csv`:

```powershell
uv run python scripts/fetch_wikidata_station_candidates.py `
  --output-csv data/local/wikidata-station-candidates.csv `
  --report data/local/wikidata-station-candidate-quality.json
```

Every output row is `needs_review`; the report records missing coordinates,
duplicate codes, source query, retrieval time, and checksum. Compare it with
the OSM queue to prioritize identity review, not to manufacture zone/state
attributes or operational approval.

## Reconcile independent review queues

After extracting the OSM queue and exporting Wikidata candidates, identify
codes that are unique in both sources. This is a deterministic review-priority
list, not a merge or approval:

```powershell
uv run python scripts/reconcile_station_candidates.py `
  --osm-candidates data/local/india-station-candidates.csv `
  --wikidata-candidates data/local/wikidata-station-candidates.csv `
  --output-csv data/local/shared-station-code-review.csv `
  --report data/local/shared-station-code-quality.json
```

The report stays `not_approved`. Duplicate codes in either source are excluded
from the shared list; even a shared unique code still needs human identity,
state, zone, source-license, and currency review before it can enter a station
master.

## Station-master schema

```csv
code,name,state_code,state_name,zone_code,zone_name
NDLS,New Delhi,DL,Delhi,NR,Northern Railway
```

Codes must be unique. OSM station nodes are matched by `ref`, `railway:ref`, or
`uic_ref`; tagged station-area ways are matched by centroid. Multiple OSM
features with the same code are accepted only when they fall within the
configured snap tolerance; spatially separated duplicates fail as ambiguous.
The station master remains the identity source.

## Reproducible transform

Install the data-build group and calculate both source hashes:

```powershell
uv sync --group data --frozen
Get-FileHash data/local/india-260724.osm.pbf -Algorithm SHA256
Get-FileHash data/local/stations.csv -Algorithm SHA256
```

Run the transform with those exact hashes:

```powershell
uv run --group data python scripts/import_osm_network.py `
  --osm data/local/india-260724.osm.pbf `
  --osm-sha256 "<64-character SHA256>" `
  --station-master data/local/stations.csv `
  --station-master-sha256 "<64-character SHA256>" `
  --output data/local/india-network.v1.json `
  --dataset-id india-osm-station-graph `
  --dataset-name "India OSM railway graph with reviewed station identities" `
  --dataset-version 1.0.0 `
  --osm-source-url "https://download.geofabrik.de/asia/india-260724.osm.pbf" `
  --station-source-name "Reviewed station master" `
  --station-source-url "https://approved.example/stations" `
  --station-source-license "reviewed licence identifier" `
  --retrieved-at "2026-07-25T00:00:00Z"
```

Default station coverage gate is 100%, snap distance is 500 metres, and source
checksums must match. Snap distance is bounded above at five kilometres to
prevent unsafe long-distance identity joins. Import uses a disk-backed
node-location cache, keeps only supported railway ways, snaps reviewed station
identities to track topology, and compresses intermediate track nodes into
deterministic adjacent-station sections. Missing/ambiguous stations,
disconnected results, geometry failures, and checksum drift fail closed.

Unknown or mixed gauge is preserved as `unknown`; it is never guessed as broad
gauge. Pilot manifests may retain review warnings. Operational release
preparation requires zero validation issues and a separate approval reference.

After review, run `scripts/prepare_graph_release.py` as documented in
[graph build declarations](MANIFESTS.md).
