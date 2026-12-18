"""Extract real curved OSM track geometries for Phase 2 dual-corridor vertical slice."""

from __future__ import annotations

import json
import math
from pathlib import Path

import osmium
from pydantic import AnyHttpUrl

from app.data_contracts import (
    DataClassification,
    Dataset,
    DatasetVersion,
    Direction,
    ImportBundle,
    Provenance,
    Section,
    State,
    Station,
    Zone,
)
from app.geometry import douglas_peucker
from app.graph_snapshots import build_graph_snapshot, checksum
from app.osm_import import (
    RAILWAY_VALUES,
    MasterStation,
    RailwayCollector,
    TrackEdge,
    TurnPolicy,
    collapse_parallel_corridors,
    compress_station_graph_chain_walk,
    haversine_km,
    parse_gauge,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PBF_PATH = PROJECT_ROOT / "data" / "local" / "india-260701.osm.pbf"
OUT_BUNDLE = PROJECT_ROOT / "data" / "phase2" / "dual-corridor.v1.json"
OUT_MANIFEST = PROJECT_ROOT / "data" / "manifests" / "dual-corridor.graph.v1.json"
OUT_SNAPSHOT = PROJECT_ROOT / "data" / "builds" / "dual-corridor.graph.v1.json"

CORRIDOR_BBOXES = (
    (77.15, 25.35, 81.95, 28.75),  # NDLS - CNB - PRYJ trunk
    (74.75, 32.90, 75.30, 34.10),  # SVDK - SINA USBRL / Chenab Bridge
)

CORRIDOR_STATIONS: dict[str, tuple[MasterStation, tuple[float, float]]] = {
    # Trunk: NDLS - CSB - GZB - ALJN - TDL - ETW - CNB - FTP - PRYJ
    "NDLS": (
        MasterStation("NDLS", "New Delhi", "DL", "Delhi", "NR", "Northern"),
        (77.2217499, 28.6419258),
    ),
    "CSB": (
        MasterStation("CSB", "Shivaji Bridge", "DL", "Delhi", "NR", "Northern"),
        (77.2266682, 28.6334521),
    ),
    "GZB": (
        MasterStation("GZB", "Ghaziabad Junction", "UP", "Uttar Pradesh", "NR", "Northern"),
        (77.4282442, 28.6528563),
    ),
    "ALJN": (
        MasterStation("ALJN", "Aligarh Junction", "UP", "Uttar Pradesh", "NCR", "North Central"),
        (78.0747358, 27.8888068),
    ),
    "TDL": (
        MasterStation("TDL", "Tundla Junction", "UP", "Uttar Pradesh", "NCR", "North Central"),
        (78.2330444, 27.2080865),
    ),
    "ETW": (
        MasterStation("ETW", "Etawah Junction", "UP", "Uttar Pradesh", "NCR", "North Central"),
        (79.0209359, 26.7869304),
    ),
    "CNB": (
        MasterStation("CNB", "Kanpur Central", "UP", "Uttar Pradesh", "NCR", "North Central"),
        (80.3512433, 26.4538613),
    ),
    "FTP": (
        MasterStation("FTP", "Fatehpur", "UP", "Uttar Pradesh", "NCR", "North Central"),
        (80.8016651, 25.9167524),
    ),
    "PRYJ": (
        MasterStation("PRYJ", "Prayagraj Junction", "UP", "Uttar Pradesh", "NCR", "North Central"),
        (81.8259580, 25.4454322),
    ),
    # Scenic 3D-ready USBRL: SVDK - REAI - BAKK - SMBR - BAHL - QG - ANT - ATPA - SINA
    "SVDK": (
        MasterStation(
            "SVDK", "Shri Mata Vaishno Devi Katra", "JK", "Jammu & Kashmir", "NR", "Northern"
        ),
        (74.9349950, 32.9830373),
    ),
    "REAI": (
        MasterStation("REAI", "Reasi", "JK", "Jammu & Kashmir", "NR", "Northern"),
        (74.8759511, 33.0912668),
    ),
    "BAKK": (
        MasterStation("BAKK", "Bakkal (Chenab Bridge)", "JK", "Jammu & Kashmir", "NR", "Northern"),
        (74.8952929, 33.1411383),
    ),
    "SMBR": (
        MasterStation("SMBR", "Sumber", "JK", "Jammu & Kashmir", "NR", "Northern"),
        (75.1169406, 33.2983934),
    ),
    "BAHL": (
        MasterStation("BAHL", "Banihal", "JK", "Jammu & Kashmir", "NR", "Northern"),
        (75.1891375, 33.4507590),
    ),
    "QG": (
        MasterStation("QG", "Qazigund", "JK", "Jammu & Kashmir", "NR", "Northern"),
        (75.1580264, 33.5886714),
    ),
    "ANT": (
        MasterStation("ANT", "Anantnag", "JK", "Jammu & Kashmir", "NR", "Northern"),
        (75.1074346, 33.7385845),
    ),
    "ATPA": (
        MasterStation("ATPA", "Awantipura", "JK", "Jammu & Kashmir", "NR", "Northern"),
        (74.9918921, 33.8879974),
    ),
    "SINA": (
        MasterStation("SINA", "Srinagar", "JK", "Jammu & Kashmir", "NR", "Northern"),
        (74.8472507, 34.0238093),
    ),
}


def in_corridor_bbox(lon: float, lat: float) -> bool:
    return any(
        min_lon <= lon <= max_lon and min_lat <= lat <= max_lat
        for min_lon, min_lat, max_lon, max_lat in CORRIDOR_BBOXES
    )


class CorridorOsmCollector(osmium.SimpleHandler):
    def __init__(self, target_codes: set[str]) -> None:
        super().__init__()
        self.inner = RailwayCollector(known_codes=target_codes)

    def way(self, way: osmium.osm.Way) -> None:
        railway = way.tags.get("railway")
        if railway not in RAILWAY_VALUES:
            return
        nodes = [
            (n.ref, n.location.lon, n.location.lat)
            for n in way.nodes
            if n.location.valid()
        ]
        if len(nodes) < 2:
            return
        if not any(in_corridor_bbox(lon, lat) for _, lon, lat in nodes):
            return
        self.inner.railway_way_count += 1
        gauge = parse_gauge(way.tags.get("gauge"), railway)
        for node_id, lon, lat in nodes:
            self.inner.coordinates[node_id] = (lon, lat)
            self.inner.adjacency.setdefault(node_id, {})
        for left, right in zip(nodes, nodes[1:], strict=False):
            if left[0] == right[0]:
                continue
            edge = TrackEdge(
                haversine_km(left[2], left[1], right[2], right[1]),
                gauge,
            )
            self.inner._add_edge(left[0], right[0], edge)
            self.inner._add_edge(right[0], left[0], edge)


def snap_by_nearest_track_node(
    collector: RailwayCollector,
    targets: dict[str, tuple[MasterStation, tuple[float, float]]],
    max_snap_km: float = 2.0,
) -> tuple[dict[str, int], dict[str, tuple[float, float]]]:
    cell_deg = 0.02
    grid: dict[tuple[int, int], list[int]] = {}
    for node_id, (lon, lat) in collector.coordinates.items():
        grid.setdefault((math.floor(lat / cell_deg), math.floor(lon / cell_deg)), []).append(
            node_id
        )

    roots: dict[str, int] = {}
    coords: dict[str, tuple[float, float]] = {}
    used_nodes: set[int] = set()
    for code, (_, (lon, lat)) in sorted(targets.items()):
        cy, cx = math.floor(lat / cell_deg), math.floor(lon / cell_deg)
        best: tuple[float, int] | None = None
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                for node_id in grid.get((cy + dy, cx + dx), ()):
                    if node_id in used_nodes:
                        continue
                    nlon, nlat = collector.coordinates[node_id]
                    dist = haversine_km(lat, lon, nlat, nlon)
                    if best is None or dist < best[0]:
                        best = (dist, node_id)
        if best is None or best[0] > max_snap_km:
            raise RuntimeError(f"Could not snap {code} within {max_snap_km} km (best={best})")
        roots[code] = best[1]
        coords[code] = collector.coordinates[best[1]]
        used_nodes.add(best[1])
        print(f"Snapped {code} -> OSM node {best[1]} ({best[0]:.3f} km)")
    return roots, coords


def main() -> None:
    if not PBF_PATH.is_file():
        raise FileNotFoundError(f"Missing PBF extract: {PBF_PATH}")

    print(f"Pass 1: collecting railway ways from {PBF_PATH}...", flush=True)
    raw_ways: list[tuple[list[int], object]] = []
    needed_nodes: set[int] = set()
    for way in (
        osmium.FileProcessor(str(PBF_PATH))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
        .with_filter(osmium.filter.KeyFilter("railway"))
    ):
        railway = way.tags.get("railway")
        if railway not in RAILWAY_VALUES or len(way.nodes) < 2:
            continue
        refs = [n.ref for n in way.nodes]
        gauge = parse_gauge(way.tags.get("gauge"), railway)
        raw_ways.append((refs, gauge))
        needed_nodes.update(refs)

    print(
        f"Pass 2: fetching coordinates for {len(needed_nodes)} railway nodes...",
        flush=True,
    )
    node_coords: dict[int, tuple[float, float]] = {}
    for node in (
        osmium.FileProcessor(str(PBF_PATH))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.NODE))
        .with_filter(osmium.filter.IdFilter(needed_nodes))
    ):
        if node.location.valid() and in_corridor_bbox(node.location.lon, node.location.lat):
            node_coords[node.id] = (node.location.lon, node.location.lat)

    collector = RailwayCollector(known_codes=set(CORRIDOR_STATIONS))
    for refs, gauge in raw_ways:
        if not any(ref in node_coords for ref in refs):
            continue
        pts = [(ref, *node_coords[ref]) for ref in refs if ref in node_coords]
        if len(pts) < 2:
            continue
        collector.railway_way_count += 1
        for node_id, lon, lat in pts:
            collector.coordinates[node_id] = (lon, lat)
            collector.adjacency.setdefault(node_id, {})
        for left, right in zip(pts, pts[1:], strict=False):
            if left[0] == right[0]:
                continue
            edge = TrackEdge(
                haversine_km(left[2], left[1], right[2], right[1]),
                gauge,  # type: ignore[arg-type]
            )
            collector._add_edge(left[0], right[0], edge)
            collector._add_edge(right[0], left[0], edge)
    print(
        f"Collected {collector.railway_way_count} railway ways, "
        f"{len(collector.coordinates)} track nodes"
    )

    roots, snapped_coords = snap_by_nearest_track_node(collector, CORRIDOR_STATIONS)
    compressed = compress_station_graph_chain_walk(
        collector,
        roots,
        turn_policy=TurnPolicy(
            max_deflection_deg=45.0,
            reversal_stations=frozenset({"CNB", "PRYJ"}),
        ),
        max_section_km=200.0,
    )
    print(f"Chain-walk extracted {len(compressed)} curved corridor sections:")
    for (u, v), (dist, path) in sorted(compressed.items()):
        print(f"  {u} <-> {v}: {dist:.2f} km ({len(path)} raw vertices)")

    retrieved_at = "2026-07-01T00:00:00Z"
    station_prov = Provenance(
        source_name="OpenStreetMap + Wikidata P5696 corridor review",
        source_url=AnyHttpUrl("https://download.geofabrik.de/asia/india.html"),
        license="ODbL-1.0",
        retrieved_at=retrieved_at,
        confidence="Phase 2 dual-corridor station identities snapped to OSM track nodes",
    )
    section_prov = Provenance(
        source_name="OpenStreetMap India PBF (chain_walk + TurnPolicy)",
        source_url=AnyHttpUrl("https://download.geofabrik.de/asia/india.html"),
        license="ODbL-1.0",
        retrieved_at=retrieved_at,
        confidence="Curved OSM physical railway geometry extracted via edge-based chain walk",
    )

    stations: list[Station] = []
    for code in sorted(CORRIDOR_STATIONS):
        master, _ = CORRIDOR_STATIONS[code]
        lon, lat = snapped_coords[code]
        stations.append(
            Station(
                id=f"station:{code}",
                code=code,
                name=master.name,
                state=State(code=master.state_code, name=master.state_name),
                zone=Zone(code=master.zone_code, name=master.zone_name),
                latitude=round(lat, 7),
                longitude=round(lon, 7),
                provenance=station_prov,
            )
        )

    sections: list[Section] = []
    for (from_code, to_code), (dist_km, path) in sorted(compressed.items()):
        raw_coords = [collector.coordinates[nid] for nid in path]
        simplified = douglas_peucker(raw_coords, 0.00025)
        if (from_code, to_code) == ("CSB", "NDLS"):
            from_code, to_code = "NDLS", "CSB"
            simplified = list(reversed(simplified))
        fc_lon, fc_lat = snapped_coords[from_code]
        tc_lon, tc_lat = snapped_coords[to_code]
        simplified[0] = (round(fc_lon, 7), round(fc_lat, 7))
        simplified[-1] = (round(tc_lon, 7), round(tc_lat, 7))
        sections.append(
            Section(
                id=f"section:{from_code}-{to_code}",
                from_code=from_code,
                to_code=to_code,
                gauge=parse_gauge("1676", "rail"),
                direction=Direction.BIDIRECTIONAL,
                distance_km=round(dist_km, 3),
                geometry={"type": "LineString", "coordinates": simplified},
                provenance=section_prov,
            )
        )
    sections, _ = collapse_parallel_corridors(sections)

    bundle = ImportBundle(
        dataset=DatasetVersion(
            dataset=Dataset(
                id="railify-dual-corridor-v1",
                name="Railify Phase 2 Dual-Corridor Network (NDLS-CNB-PRYJ + SVDK-SINA)",
            ),
            version="1.0.0",
            classification=DataClassification.OPEN,
            synthetic=False,
            provenance=section_prov,
        ),
        stations=stations,
        sections=sections,
    )
    snapshot = build_graph_snapshot(bundle)
    print(
        f"Snapshot stats: stations={snapshot.manifest.statistics.station_count}, "
        f"edges={snapshot.manifest.statistics.directed_edge_count}, "
        f"components={snapshot.manifest.statistics.component_sizes}"
    )

    OUT_BUNDLE.parent.mkdir(parents=True, exist_ok=True)
    OUT_BUNDLE.write_text(
        json.dumps(bundle.model_dump(mode="json"), indent=2) + "\n",
        encoding="utf-8",
    )
    input_checksum = checksum(bundle.model_dump(mode="json"))
    manifest_payload = {
        "id": "dual-corridor-graph-v1",
        "input_path": "data/phase2/dual-corridor.v1.json",
        "expected_input_checksum": input_checksum,
        "output_path": "data/builds/dual-corridor.graph.v1.json",
        "coverage_label": "Phase 2 dual corridor (NDLS-CNB-PRYJ & SVDK-SINA)",
        "coverage_note": (
            "ODbL OpenStreetMap railway geometry covering the Delhi-Kanpur-Prayagraj trunk "
            "and Katra-Srinagar (USBRL / Chenab Bridge) corridor."
        ),
        "use_scope": "pilot",
        "approval_reference": None,
    }
    OUT_MANIFEST.write_text(json.dumps(manifest_payload, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_BUNDLE} and {OUT_MANIFEST} (input_checksum={input_checksum})")


if __name__ == "__main__":
    main()
