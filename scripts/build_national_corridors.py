"""Build national India railway network via streaming 2-pass OSM PBF extraction."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import osmium
from pydantic import AnyHttpUrl
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.data_contracts import (
    DataClassification,
    Dataset,
    DatasetVersion,
    Direction,
    Gauge,
    Geometry,
    ImportBundle,
    Provenance,
    Section,
    State,
    Station,
    Zone,
)
from app.geometry import douglas_peucker
from app.graph_intelligence import GraphIntelligence
from app.graph_snapshots import build_graph_snapshot
from app.osm_import import (
    RAILWAY_VALUES,
    STATION_VALUES,
    RailwayCollector,
    StationPoint,
    TrackEdge,
    TurnPolicy,
    collapse_parallel_corridors,
    compress_station_graph_chain_walk,
    haversine_km,
    parse_gauge,
    path_gauge,
)
from app.persistence import (
    Base,
    NationalBuildReportRow,
    NationalStationMetricRow,
    create_database_engine,
    dataset_version_id,
    persist_bundle,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PBF_PATH = PROJECT_ROOT / "data" / "local" / "india-260701.osm.pbf"
DEFAULT_SHARED_CSV = PROJECT_ROOT / "data" / "local" / "india-260701-wikidata-shared-review.csv"
DEFAULT_WIKIDATA_CSV = (
    PROJECT_ROOT / "data" / "local" / "wikidata-indian-railways-station-candidates.csv"
)
DEFAULT_OSM_CSV = PROJECT_ROOT / "data" / "local" / "india-260701-station-candidates.csv"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "local" / "railify-national.db"
DEFAULT_REPORT_PATH = PROJECT_ROOT / "data" / "local" / "national-build-report.json"

CODE_RE = re.compile(r"^[A-Z0-9]{2,8}$")


@dataclass(frozen=True)
class ReconciledStation:
    code: str
    name: str
    osm_type: str
    osm_id: int
    wikidata_id: str
    longitude: float
    latitude: float


@dataclass(frozen=True)
class NationalTopologyReport:
    dataset_id: str
    dataset_version: str
    reconciled_station_count: int
    snapped_stations: int
    unsnapped_stations: int
    orphan_stations: int
    total_stations: int
    total_sections: int
    railway_way_count: int
    referenced_node_count: int
    largest_component_stations: int
    largest_broad_gauge_stations: int
    largest_broad_gauge_coverage_pct: float
    heritage_island_components: int
    component_count: int
    topology_gate_passed: bool
    gate_failures: list[str]
    pass1_seconds: float
    pass2_seconds: float
    compress_seconds: float
    total_seconds: float


@dataclass
class TwoPassWayCollector(osmium.SimpleHandler):
    """Pass 1: stream PBF with locations=False; keep only railway ways and station refs."""

    target_station_osm_ids: dict[tuple[str, int], str]
    ways: list[tuple[int, Gauge, list[int]]] = field(default_factory=list)
    needed_node_ids: set[int] = field(default_factory=set)
    way_station_nodes: dict[int, list[int]] = field(default_factory=dict)
    railway_way_count: int = 0

    def node(self, node: osmium.osm.Node) -> None:
        if ("node", node.id) in self.target_station_osm_ids:
            self.needed_node_ids.add(node.id)
        elif node.tags.get("railway") in STATION_VALUES:
            self.needed_node_ids.add(node.id)

    def way(self, way: osmium.osm.Way) -> None:
        railway = way.tags.get("railway")
        if ("way", way.id) in self.target_station_osm_ids:
            node_refs = [n.ref for n in way.nodes]
            if node_refs:
                self.way_station_nodes[way.id] = node_refs
                self.needed_node_ids.update(node_refs)
        if railway not in RAILWAY_VALUES:
            return
        node_refs = [n.ref for n in way.nodes]
        if len(node_refs) < 2:
            return
        self.railway_way_count += 1
        gauge = parse_gauge(way.tags.get("gauge"), railway)
        self.ways.append((way.id, gauge, node_refs))
        self.needed_node_ids.update(node_refs)


@dataclass
class TwoPassNodeResolver(osmium.SimpleHandler):
    """Pass 2: resolve coordinates exclusively for referenced railway node IDs."""

    needed_node_ids: set[int]
    coordinates: dict[int, tuple[float, float]] = field(default_factory=dict)

    def node(self, node: osmium.osm.Node) -> None:
        if node.id in self.needed_node_ids and node.location.valid():
            self.coordinates[node.id] = (node.location.lon, node.location.lat)


def load_reconciled_stations(
    shared_csv: Path,
    wikidata_csv: Path,
    osm_csv: Path | None = None,
) -> dict[str, ReconciledStation]:
    """Load unique OSM+Wikidata stations, supplemented by Wikidata P5696 & tight OSM clusters."""

    wd_entries: dict[str, tuple[float, float, str, str]] = {}
    with wikidata_csv.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            code = (row.get("station_code") or "").strip().upper()
            if not CODE_RE.match(code) or code in wd_entries:
                continue
            try:
                lon = float(row["longitude"])
                lat = float(row["latitude"])
            except (KeyError, ValueError):
                continue
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                continue
            wd_entries[code] = (
                lon,
                lat,
                (row.get("name") or "").strip(),
                (row.get("wikidata_id") or "").strip(),
            )

    osm_coords: dict[tuple[str, int], tuple[float, float]] = {}
    osm_station_clusters: dict[str, list[tuple[str, int, float, float, str]]] = defaultdict(list)
    if osm_csv is not None and osm_csv.is_file():
        with osm_csv.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                try:
                    osm_type = row["osm_type"].strip()
                    osm_id = int(row["osm_id"])
                    lon = float(row["longitude"])
                    lat = float(row["latitude"])
                except (KeyError, ValueError):
                    continue
                osm_coords[(osm_type, osm_id)] = (lon, lat)
                code = (row.get("code") or "").strip().upper()
                if (
                    2 <= len(code) <= 5
                    and code.isalpha()
                    and (row.get("railway") or "").strip() == "station"
                ):
                    osm_station_clusters[code].append(
                        (osm_type, osm_id, lon, lat, (row.get("name") or "").strip())
                    )

    stations: dict[str, ReconciledStation] = {}
    with shared_csv.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            code = (row.get("station_code") or "").strip().upper()
            if not CODE_RE.match(code) or code in stations:
                continue
            osm_type = (row.get("osm_type") or "node").strip()
            osm_id = int(row["osm_id"])
            wd_entry = wd_entries.get(code)
            osm_entry = osm_coords.get((osm_type, osm_id))
            if osm_entry is not None:
                lon, lat = osm_entry
            elif wd_entry is not None:
                lon, lat = wd_entry[0], wd_entry[1]
            else:
                continue
            name = (
                (row.get("osm_name") or "").strip()
                or (row.get("wikidata_name") or "").strip()
                or (wd_entry[2] if wd_entry else "")
                or code
            )
            stations[code] = ReconciledStation(
                code=code,
                name=name,
                osm_type=osm_type,
                osm_id=osm_id,
                wikidata_id=(row.get("wikidata_id") or "").strip(),
                longitude=round(lon, 7),
                latitude=round(lat, 7),
            )

    # Tier 2: Supplement Wikidata P5696 IR stations omitted from strict 1:1 OSM review
    # (e.g., major terminals NDLS, MAS, MMCT, TATA, RNC that carry duplicate OSM ref tags).
    for code, (lon, lat, name, wd_id) in sorted(wd_entries.items()):
        if code in stations:
            continue
        stations[code] = ReconciledStation(
            code=code,
            name=name or code,
            osm_type="wikidata",
            osm_id=0,
            wikidata_id=wd_id,
            longitude=round(lon, 7),
            latitude=round(lat, 7),
        )

    # Tier 3: Tight-clustered (<= 3 km) OSM railway=station nodes missing from Wikidata
    for code, pts in sorted(osm_station_clusters.items()):
        if code in stations or not pts:
            continue
        osm_type, osm_id, lon0, lat0, nm0 = pts[0]
        if all(haversine_km(lat0, lon0, pt[3], pt[2]) <= 3.0 for pt in pts[1:]):
            stations[code] = ReconciledStation(
                code=code,
                name=nm0 or code,
                osm_type=osm_type,
                osm_id=osm_id,
                wikidata_id="",
                longitude=round(lon0, 7),
                latitude=round(lat0, 7),
            )
    return stations


EXCLUDED_RAILWAY_SERVICES = frozenset(
    {"siding", "yard", "spur", "safety_siding", "safety_sding", "sand_drag", "traverser", "zar"}
)
EXCLUDED_RAILWAY_USAGES = frozenset({"industrial", "military", "test", "siding"})


def extract_national_railway_two_pass(
    pbf_path: Path,
    reconciled: dict[str, ReconciledStation],
) -> tuple[RailwayCollector, dict[str, tuple[float, float]], float, float]:
    """Run strict streaming 2-pass PBF extraction via C++ osmium filters."""

    target_way_ids: set[int] = {
        st.osm_id for st in reconciled.values() if st.osm_type == "way"
    }
    target_node_ids: set[int] = {
        st.osm_id for st in reconciled.values() if st.osm_type == "node"
    }

    t1 = time.perf_counter()
    ways: list[tuple[Gauge, list[int]]] = []
    needed_node_ids: set[int] = set(target_node_ids)
    way_station_nodes: dict[int, list[int]] = {}
    railway_way_count = 0

    pass1_proc = (
        osmium.FileProcessor(str(pbf_path))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
        .with_filter(osmium.filter.KeyFilter("railway"))
    )
    for obj in pass1_proc:
        railway = obj.tags.get("railway")
        if obj.id in target_way_ids:
            refs = [n.ref for n in obj.nodes]
            if refs:
                way_station_nodes[obj.id] = refs
                needed_node_ids.update(refs)
        if railway not in RAILWAY_VALUES:
            continue
        service = (obj.tags.get("service") or "").strip().lower()
        usage = (obj.tags.get("usage") or "").strip().lower()
        if service in EXCLUDED_RAILWAY_SERVICES or usage in EXCLUDED_RAILWAY_USAGES:
            continue
        refs = [n.ref for n in obj.nodes]
        if len(refs) < 2:
            continue
        railway_way_count += 1
        gauge = parse_gauge(obj.tags.get("gauge"), railway)
        ways.append((gauge, refs))
        needed_node_ids.update(refs)
    pass1_sec = time.perf_counter() - t1

    t2 = time.perf_counter()
    coordinates: dict[int, tuple[float, float]] = {}
    pass2_proc = (
        osmium.FileProcessor(str(pbf_path))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.NODE))
        .with_filter(osmium.filter.IdFilter(needed_node_ids))
    )
    for obj in pass2_proc:
        if obj.location.valid():
            coordinates[obj.id] = (obj.location.lon, obj.location.lat)
    pass2_sec = time.perf_counter() - t2

    collector = RailwayCollector(known_codes=set(reconciled))
    collector.railway_way_count = railway_way_count

    for gauge, node_refs in ways:
        valid_nodes = [nid for nid in node_refs if nid in coordinates]
        if len(valid_nodes) < 2:
            continue
        for nid in valid_nodes:
            collector.coordinates[nid] = coordinates[nid]
            collector.adjacency.setdefault(nid, {})
        for left_id, right_id in zip(valid_nodes, valid_nodes[1:], strict=False):
            if left_id == right_id:
                continue
            lon_a, lat_a = coordinates[left_id]
            lon_b, lat_b = coordinates[right_id]
            edge = TrackEdge(haversine_km(lat_a, lon_a, lat_b, lon_b), gauge)
            collector._add_edge(left_id, right_id, edge)
            collector._add_edge(right_id, left_id, edge)

    station_coords: dict[str, tuple[float, float]] = {}
    for code, st in reconciled.items():
        if st.osm_type == "node" and st.osm_id in coordinates:
            lon, lat = coordinates[st.osm_id]
            station_coords[code] = (lon, lat)
            collector.station_points.setdefault(code, []).append(
                StationPoint(st.osm_id, lon, lat)
            )
        elif st.osm_type == "way" and st.osm_id in way_station_nodes:
            pts = [
                coordinates[nid]
                for nid in way_station_nodes[st.osm_id]
                if nid in coordinates
            ]
            if pts:
                lon = sum(p[0] for p in pts) / len(pts)
                lat = sum(p[1] for p in pts) / len(pts)
                station_coords[code] = (lon, lat)
                collector.station_points.setdefault(code, []).append(
                    StationPoint(-st.osm_id, lon, lat)
                )
        if code not in station_coords:
            station_coords[code] = (st.longitude, st.latitude)

    return collector, station_coords, pass1_sec, pass2_sec


def snap_national_stations(
    collector: RailwayCollector,
    station_coords: dict[str, tuple[float, float]],
    max_snap_km: float = 2.0,
) -> tuple[dict[str, int], dict[str, tuple[float, float]], list[str], dict[int, str]]:
    """Snap reconciled stations uniquely onto nearest mainline track nodes + parallel platforms."""

    cell_deg = 0.02
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for node_id, (lon, lat) in collector.coordinates.items():
        grid[(math.floor(lat / cell_deg), math.floor(lon / cell_deg))].append(node_id)

    roots: dict[str, int] = {}
    snapped_coords: dict[str, tuple[float, float]] = {}
    unsnapped: list[str] = []
    used_nodes: set[int] = set()

    for code in sorted(station_coords):
        lon, lat = station_coords[code]
        cy, cx = math.floor(lat / cell_deg), math.floor(lon / cell_deg)
        candidates: list[tuple[float, int]] = []
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                for node_id in grid.get((cy + dy, cx + dx), ()):
                    if node_id in used_nodes:
                        continue
                    nlon, nlat = collector.coordinates[node_id]
                    dist = haversine_km(lat, lon, nlat, nlon)
                    if dist <= max_snap_km:
                        candidates.append((dist, node_id))
        if not candidates:
            unsnapped.append(code)
            continue
        candidates.sort()
        best_node = candidates[0][1]
        used_nodes.add(best_node)
        roots[code] = best_node
        snapped_coords[code] = collector.coordinates[best_node]

    # Collect parallel track nodes within 45 m of each snapped station so double/quadruple-track
    # corridors register stops on every parallel Up/Down way during chain_walk.
    best_extra: dict[int, tuple[float, str]] = {}
    for code, _best_node in roots.items():
        slon, slat = snapped_coords[code]
        cy, cx = math.floor(slat / cell_deg), math.floor(slon / cell_deg)
        for dy in range(-1, 2):
            for dx in range(-1, 2):
                for node_id in grid.get((cy + dy, cx + dx), ()):
                    if node_id in used_nodes:
                        continue
                    nlon, nlat = collector.coordinates[node_id]
                    dist = haversine_km(slat, slon, nlat, nlon)
                    if dist <= 0.045:
                        prev = best_extra.get(node_id)
                        if prev is None or dist < prev[0]:
                            best_extra[node_id] = (dist, code)

    extra_station_nodes: dict[int, str] = {
        nid: code for nid, (_d, code) in best_extra.items()
    }
    return roots, snapped_coords, unsnapped, extra_station_nodes


def _connected_components(
    nodes: set[str],
    edges: list[tuple[str, str]],
) -> list[set[str]]:
    adj: dict[str, list[str]] = defaultdict(list)
    for u, v in edges:
        adj[u].append(v)
        adj[v].append(u)
    visited: set[str] = set()
    components: list[set[str]] = []
    for start in sorted(nodes):
        if start in visited:
            continue
        comp: set[str] = set()
        queue = deque([start])
        visited.add(start)
        while queue:
            curr = queue.popleft()
            comp.add(curr)
            for nxt in adj.get(curr, ()):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        components.append(comp)
    components.sort(key=len, reverse=True)
    return components


def evaluate_topology_gates(
    *,
    dataset_id: str,
    dataset_version: str,
    reconciled_count: int,
    stations: list[Station],
    sections: list[Section],
    unsnapped_count: int,
    railway_way_count: int,
    referenced_node_count: int,
    pass1_sec: float,
    pass2_sec: float,
    compress_sec: float,
    total_sec: float,
    min_snapped_stations: int = 7000,
    min_broad_gauge_coverage_pct: float = 80.0,
) -> tuple[NationalTopologyReport, dict[str, tuple[int, int, bool]]]:
    """Evaluate component connectivity, broad-gauge backbone, heritage islands & orphans."""

    codes = {st.code for st in stations}
    all_edges = [(sec.from_code, sec.to_code) for sec in sections]
    bg_edges = [
        (sec.from_code, sec.to_code)
        for sec in sections
        if sec.gauge in {Gauge.BROAD, Gauge.UNKNOWN}
    ]

    all_comps = _connected_components(codes, all_edges)
    bg_comps = _connected_components(codes, bg_edges)

    largest_comp = len(all_comps[0]) if all_comps else 0
    largest_bg_set = bg_comps[0] if bg_comps else set()
    largest_bg = len(largest_bg_set)
    bg_cov_pct = round(100.0 * largest_bg / max(len(stations), 1), 2)

    deg: Counter[str] = Counter()
    for u, v in all_edges:
        deg[u] += 1
        deg[v] += 1
    orphan_stations = sum(1 for code in codes if deg[code] == 0)
    heritage_islands = sum(1 for comp in all_comps[1:] if len(comp) >= 2)

    gate_failures: list[str] = []
    if len(stations) < min_snapped_stations:
        gate_failures.append(
            f"snapped_stations={len(stations)} < minimum {min_snapped_stations}"
        )
    if bg_cov_pct < min_broad_gauge_coverage_pct:
        gate_failures.append(
            f"largest_broad_gauge_coverage_pct={bg_cov_pct} < {min_broad_gauge_coverage_pct}%"
        )
    if not sections:
        gate_failures.append("no sections generated")

    comp_lookup: dict[str, tuple[int, int, bool]] = {}
    for cid, comp in enumerate(all_comps):
        csize = len(comp)
        for code in comp:
            comp_lookup[code] = (cid, csize, code in largest_bg_set)

    report = NationalTopologyReport(
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        reconciled_station_count=reconciled_count,
        snapped_stations=len(stations),
        unsnapped_stations=unsnapped_count,
        orphan_stations=orphan_stations,
        total_stations=len(stations),
        total_sections=len(sections),
        railway_way_count=railway_way_count,
        referenced_node_count=referenced_node_count,
        largest_component_stations=largest_comp,
        largest_broad_gauge_stations=largest_bg,
        largest_broad_gauge_coverage_pct=bg_cov_pct,
        heritage_island_components=heritage_islands,
        component_count=len(all_comps),
        topology_gate_passed=len(gate_failures) == 0,
        gate_failures=gate_failures,
        pass1_seconds=round(pass1_sec, 2),
        pass2_seconds=round(pass2_sec, 2),
        compress_seconds=round(compress_sec, 2),
        total_seconds=round(total_sec, 2),
    )
    return report, comp_lookup


def persist_national_network_sqlite(
    db_path: Path,
    bundle: ImportBundle,
    report: NationalTopologyReport,
    comp_lookup: dict[str, tuple[int, int, bool]],
    *,
    betweenness_pivots: int = 128,
) -> None:
    """Persist national bundle, sampled graph metrics, and topology report to SQLite."""

    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    engine = create_database_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)

    outcome = persist_bundle(engine, bundle)
    if outcome.status == "quarantined":
        raise RuntimeError(f"National bundle failed validation: {outcome.report.issues}")

    snapshot = build_graph_snapshot(bundle)
    gi = GraphIntelligence(snapshot)
    gi.warm_metrics()

    ver_id = dataset_version_id(bundle.dataset.dataset.id, bundle.dataset.version)
    with Session(engine) as session, session.begin():
        session.execute(
            delete(NationalStationMetricRow).where(
                NationalStationMetricRow.dataset_version_id == ver_id
            )
        )
        session.execute(
            delete(NationalBuildReportRow).where(
                NationalBuildReportRow.dataset_version_id == ver_id
            )
        )
        metric_rows: list[NationalStationMetricRow] = []
        for st in bundle.stations:
            prof = gi.station_profile(st.code)
            assert prof is not None
            m = prof["metrics"]
            cid, csize, is_bg = comp_lookup.get(st.code, (-1, 1, False))
            metric_rows.append(
                NationalStationMetricRow(
                    dataset_version_id=ver_id,
                    station_code=st.code,
                    in_degree=int(m["in_degree"]),
                    out_degree=int(m["out_degree"]),
                    degree_centrality=float(m["degree_centrality"]),
                    betweenness_centrality=(
                        float(m["betweenness_centrality"])
                        if m["betweenness_centrality"] is not None
                        else None
                    ),
                    corridor_importance=(
                        float(m["corridor_importance"])
                        if m["corridor_importance"] is not None
                        else None
                    ),
                    component_id=cid,
                    component_size=csize,
                    is_broad_gauge_backbone=is_bg,
                )
            )
        session.add_all(metric_rows)
        session.add(
            NationalBuildReportRow(
                dataset_version_id=ver_id,
                total_stations=report.total_stations,
                snapped_stations=report.snapped_stations,
                orphan_stations=report.orphan_stations,
                total_sections=report.total_sections,
                largest_component_stations=report.largest_component_stations,
                largest_broad_gauge_stations=report.largest_broad_gauge_stations,
                largest_broad_gauge_coverage_pct=report.largest_broad_gauge_coverage_pct,
                heritage_island_components=report.heritage_island_components,
                topology_gate_passed=report.topology_gate_passed,
                report_json=json.dumps(report.__dict__, indent=2, sort_keys=True),
                created_at=datetime.now(UTC).isoformat(),
            )
        )
    engine.dispose()


def build_national_corridors(
    *,
    pbf_path: Path = DEFAULT_PBF_PATH,
    shared_csv: Path = DEFAULT_SHARED_CSV,
    wikidata_csv: Path = DEFAULT_WIKIDATA_CSV,
    osm_csv: Path | None = DEFAULT_OSM_CSV,
    db_path: Path = DEFAULT_DB_PATH,
    report_path: Path = DEFAULT_REPORT_PATH,
    max_snap_km: float = 2.0,
    max_section_km: float = 80.0,
    min_snapped_stations: int = 7000,
    min_broad_gauge_coverage_pct: float = 80.0,
) -> NationalTopologyReport:
    t0 = time.perf_counter()
    reconciled = load_reconciled_stations(shared_csv, wikidata_csv, osm_csv)
    print(f"[build_national_corridors] Reconciled stations: {len(reconciled)}", flush=True)
    collector, station_coords, pass1_sec, pass2_sec = extract_national_railway_two_pass(
        pbf_path, reconciled
    )
    print(
        f"[build_national_corridors] 2-pass PBF done: ways={collector.railway_way_count}, "
        f"nodes={len(collector.coordinates)}, pass1={pass1_sec:.1f}s, pass2={pass2_sec:.1f}s",
        flush=True,
    )
    roots, snapped_coords, unsnapped, extra_station_nodes = snap_national_stations(
        collector, station_coords, max_snap_km=max_snap_km
    )
    print(
        f"[build_national_corridors] Snapped {len(roots)} stations ({len(unsnapped)} unsnapped, "
        f"{len(extra_station_nodes)} parallel platform nodes)",
        flush=True,
    )

    t_comp = time.perf_counter()
    compressed = compress_station_graph_chain_walk(
        collector,
        roots,
        turn_policy=TurnPolicy(max_deflection_deg=45.0),
        max_section_km=max_section_km,
        max_states_per_root=15_000,
        extra_station_nodes=extra_station_nodes,
    )
    compress_sec = time.perf_counter() - t_comp
    print(
        f"[build_national_corridors] Compressed {len(compressed)} sections in {compress_sec:.1f}s",
        flush=True,
    )

    st_prov = Provenance(
        source_name="OpenStreetMap + Wikidata shared station reconciliation",
        source_url=AnyHttpUrl("https://download.geofabrik.de/asia/india.html"),
        license="ODbL-1.0 + CC0-1.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="shared OSM+Wikidata station code snapped to national OSM track graph",
    )
    sec_prov = Provenance(
        source_name="OpenStreetMap India railway topology (2-pass extraction)",
        source_url=AnyHttpUrl("https://download.geofabrik.de/asia/india.html"),
        license="ODbL-1.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="chain-walk compressed physical track geometry with 45 deg TurnPolicy",
    )

    stations: list[Station] = []
    for code in sorted(roots):
        rec = reconciled[code]
        lon, lat = snapped_coords[code]
        stations.append(
            Station(
                id=f"station:{code}",
                code=code,
                name=rec.name,
                state=State(code="IN", name="India"),
                zone=Zone(code="IR", name="Indian Railways"),
                latitude=round(lat, 7),
                longitude=round(lon, 7),
                provenance=st_prov,
            )
        )

    sections: list[Section] = []
    for (from_code, to_code), (dist_km, path) in sorted(compressed.items()):
        raw_coords = [collector.coordinates[nid] for nid in path]
        raw_coords[0] = snapped_coords[from_code]
        raw_coords[-1] = snapped_coords[to_code]
        simplified = douglas_peucker(raw_coords, 0.0001)
        if len(simplified) < 2:
            simplified = [raw_coords[0], raw_coords[-1]]
        straight_km = haversine_km(
            raw_coords[0][1], raw_coords[0][0], raw_coords[-1][1], raw_coords[-1][0]
        )
        dist = max(dist_km, straight_km, 0.01)
        sections.append(
            Section(
                id=f"section:{from_code}-{to_code}",
                from_code=from_code,
                to_code=to_code,
                gauge=path_gauge(collector, path),
                direction=Direction.BIDIRECTIONAL,
                distance_km=round(dist, 4),
                geometry=Geometry(
                    coordinates=[(round(pt[0], 6), round(pt[1], 6)) for pt in simplified]
                ),
                provenance=sec_prov,
            )
        )
    sections, _ = collapse_parallel_corridors(sections)

    dataset_id = "railify-india-national-v1"
    dataset_version = "1.0.0"
    bundle = ImportBundle(
        dataset=DatasetVersion(
            dataset=Dataset(id=dataset_id, name="Railify India National Railway Network"),
            version=dataset_version,
            classification=DataClassification.OPEN,
            synthetic=False,
            provenance=sec_prov,
        ),
        stations=stations,
        sections=sections,
    )

    total_sec = time.perf_counter() - t0
    report, comp_lookup = evaluate_topology_gates(
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        reconciled_count=len(reconciled),
        stations=stations,
        sections=sections,
        unsnapped_count=len(unsnapped),
        railway_way_count=collector.railway_way_count,
        referenced_node_count=len(collector.coordinates),
        pass1_sec=pass1_sec,
        pass2_sec=pass2_sec,
        compress_sec=compress_sec,
        total_sec=total_sec,
        min_snapped_stations=min_snapped_stations,
        min_broad_gauge_coverage_pct=min_broad_gauge_coverage_pct,
    )

    persist_national_network_sqlite(db_path, bundle, report, comp_lookup)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report.__dict__, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if not report.topology_gate_passed:
        raise RuntimeError("Topology gates failed: " + "; ".join(report.gate_failures))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pbf", type=Path, default=DEFAULT_PBF_PATH)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT_PATH)
    args = parser.parse_args()

    report = build_national_corridors(
        pbf_path=args.pbf,
        db_path=args.db,
        report_path=args.report,
    )
    print(json.dumps(report.__dict__, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
