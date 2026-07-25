"""Deterministic OSM railway topology import with approved station identities."""

from __future__ import annotations

import csv
import hashlib
import heapq
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import osmium
from pydantic import AnyHttpUrl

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
from app.graph_snapshots import GraphBuildError, build_graph_snapshot

EARTH_RADIUS_KM = 6371.0088
RAILWAY_VALUES = {"rail", "narrow_gauge"}
STATION_VALUES = {"station", "halt", "stop"}


@dataclass(frozen=True)
class MasterStation:
    code: str
    name: str
    state_code: str
    state_name: str
    zone_code: str
    zone_name: str


@dataclass(frozen=True)
class TrackEdge:
    distance_km: float
    gauge: Gauge


@dataclass(frozen=True)
class StationPoint:
    node_id: int
    longitude: float
    latitude: float


@dataclass
class RailwayCollector(osmium.SimpleHandler):
    known_codes: set[str]
    adjacency: dict[int, dict[int, TrackEdge]] = field(default_factory=dict)
    coordinates: dict[int, tuple[float, float]] = field(default_factory=dict)
    station_points: dict[str, list[StationPoint]] = field(default_factory=dict)
    railway_way_count: int = 0

    def node(self, node: osmium.osm.Node) -> None:
        if node.tags.get("railway") not in STATION_VALUES or not node.location.valid():
            return
        for raw_code in (
            node.tags.get("ref"),
            node.tags.get("railway:ref"),
            node.tags.get("uic_ref"),
        ):
            if not raw_code:
                continue
            for code in raw_code.upper().split(";"):
                normalized = code.strip()
                if normalized in self.known_codes:
                    self.station_points.setdefault(normalized, []).append(
                        StationPoint(node.id, node.location.lon, node.location.lat)
                    )

    def way(self, way: osmium.osm.Way) -> None:
        railway = way.tags.get("railway")
        if railway not in RAILWAY_VALUES:
            return
        nodes = [
            (node.ref, node.location.lon, node.location.lat)
            for node in way.nodes
            if node.location.valid()
        ]
        if len(nodes) < 2:
            return
        self.railway_way_count += 1
        gauge = parse_gauge(way.tags.get("gauge"), railway)
        for node_id, longitude, latitude in nodes:
            self.coordinates[node_id] = (longitude, latitude)
            self.adjacency.setdefault(node_id, {})
        for left, right in zip(nodes, nodes[1:], strict=False):
            left_id, left_lon, left_lat = left
            right_id, right_lon, right_lat = right
            if left_id == right_id:
                continue
            edge = TrackEdge(
                haversine_km(left_lat, left_lon, right_lat, right_lon),
                gauge,
            )
            self._add_edge(left_id, right_id, edge)
            self._add_edge(right_id, left_id, edge)

    def _add_edge(self, source: int, target: int, edge: TrackEdge) -> None:
        existing = self.adjacency[source].get(target)
        if existing is None or edge.distance_km < existing.distance_km:
            self.adjacency[source][target] = edge


@dataclass(frozen=True)
class OsmImportResult:
    bundle: ImportBundle
    station_master_count: int
    matched_station_count: int
    missing_station_codes: list[str]
    railway_node_count: int
    railway_way_count: int


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file_checksum(path: Path, expected: str, label: str) -> None:
    actual = sha256_file(path)
    if actual != expected:
        raise GraphBuildError(f"{label} checksum mismatch: expected {expected}, got {actual}")


def load_station_master(path: Path) -> dict[str, MasterStation]:
    required = {
        "code",
        "name",
        "state_code",
        "state_name",
        "zone_code",
        "zone_name",
    }
    stations: dict[str, MasterStation] = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        missing_columns = required - set(reader.fieldnames or ())
        if missing_columns:
            raise GraphBuildError(
                "station master missing columns: " + ", ".join(sorted(missing_columns))
            )
        for row_number, row in enumerate(reader, start=2):
            code = row["code"].strip().upper()
            if not code:
                raise GraphBuildError(f"station master row {row_number} has no code")
            if code in stations:
                raise GraphBuildError(f"station master has duplicate code {code}")
            stations[code] = MasterStation(
                code=code,
                name=row["name"].strip(),
                state_code=row["state_code"].strip().upper(),
                state_name=row["state_name"].strip(),
                zone_code=row["zone_code"].strip().upper(),
                zone_name=row["zone_name"].strip(),
            )
    if len(stations) < 2:
        raise GraphBuildError("station master must contain at least two stations")
    return stations


def parse_gauge(raw: str | None, railway: str | None = None) -> Gauge:
    values = {
        value.strip()
        for value in (raw or "").replace(",", ";").split(";")
        if value.strip()
    }
    if values == {"1676"}:
        return Gauge.BROAD
    if values == {"1000"}:
        return Gauge.METER
    if values and values <= {"610", "762"}:
        return Gauge.NARROW
    if railway == "narrow_gauge":
        return Gauge.NARROW
    return Gauge.UNKNOWN


def haversine_km(
    latitude_a: float,
    longitude_a: float,
    latitude_b: float,
    longitude_b: float,
) -> float:
    lat_a, lat_b = math.radians(latitude_a), math.radians(latitude_b)
    delta_lat = lat_b - lat_a
    delta_lon = math.radians(longitude_b - longitude_a)
    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
    )
    return EARTH_RADIUS_KM * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def snap_stations(
    collector: RailwayCollector,
    station_master: dict[str, MasterStation],
    max_snap_distance_km: float,
) -> tuple[dict[str, int], dict[str, StationPoint], list[str]]:
    if not collector.coordinates:
        raise GraphBuildError("OSM input contains no supported railway ways")
    cell_size = max_snap_distance_km / 111.0
    grid: dict[tuple[int, int], list[int]] = {}
    for node_id, (longitude, latitude) in collector.coordinates.items():
        key = (math.floor(latitude / cell_size), math.floor(longitude / cell_size))
        grid.setdefault(key, []).append(node_id)

    roots: dict[str, int] = {}
    selected_points: dict[str, StationPoint] = {}
    missing: list[str] = []
    used_roots: dict[int, str] = {}
    for code in sorted(station_master):
        best: tuple[float, int, StationPoint] | None = None
        for point in collector.station_points.get(code, []):
            if point.node_id in collector.coordinates:
                candidate = (0.0, point.node_id, point)
                if best is None or candidate[:2] < best[:2]:
                    best = candidate
                continue
            cell = (
                math.floor(point.latitude / cell_size),
                math.floor(point.longitude / cell_size),
            )
            for latitude_offset in range(-2, 3):
                for longitude_offset in range(-2, 3):
                    for node_id in grid.get(
                        (cell[0] + latitude_offset, cell[1] + longitude_offset), []
                    ):
                        longitude, latitude = collector.coordinates[node_id]
                        distance = haversine_km(
                            point.latitude, point.longitude, latitude, longitude
                        )
                        candidate = (distance, node_id, point)
                        if best is None or candidate[:2] < best[:2]:
                            best = candidate
        if best is None or best[0] > max_snap_distance_km:
            missing.append(code)
            continue
        if previous := used_roots.get(best[1]):
            raise GraphBuildError(
                f"stations {previous} and {code} snap to the same railway node"
            )
        roots[code] = best[1]
        selected_points[code] = best[2]
        used_roots[best[1]] = code
    return roots, selected_points, missing


def compress_station_graph(
    collector: RailwayCollector,
    roots: dict[str, int],
) -> dict[tuple[str, str], tuple[float, list[int]]]:
    owner: dict[int, str] = {}
    distances: dict[int, float] = {}
    parent: dict[int, int | None] = {}
    queue: list[tuple[float, str, int]] = []
    for code, root in sorted(roots.items()):
        owner[root] = code
        distances[root] = 0.0
        parent[root] = None
        heapq.heappush(queue, (0.0, code, root))

    meetings: dict[tuple[str, str], tuple[float, int, int]] = {}
    while queue:
        distance, code, node = heapq.heappop(queue)
        if owner.get(node) != code or distance > distances[node]:
            continue
        for neighbor, edge in sorted(collector.adjacency[node].items()):
            candidate_distance = distance + edge.distance_km
            if neighbor not in owner:
                owner[neighbor] = code
                distances[neighbor] = candidate_distance
                parent[neighbor] = node
                heapq.heappush(queue, (candidate_distance, code, neighbor))
                continue
            other = owner[neighbor]
            if other == code:
                if candidate_distance < distances[neighbor]:
                    distances[neighbor] = candidate_distance
                    parent[neighbor] = node
                    heapq.heappush(queue, (candidate_distance, code, neighbor))
                continue
            key = (code, other) if code < other else (other, code)
            total = distance + edge.distance_km + distances[neighbor]
            current = meetings.get(key)
            if current is None or total < current[0]:
                meetings[key] = (total, node, neighbor)

    sections: dict[tuple[str, str], tuple[float, list[int]]] = {}
    for key, (distance, left, right) in sorted(meetings.items()):
        if owner[left] != key[0]:
            left, right = right, left
        left_path = list(reversed(path_to_root(left, parent)))
        right_path = path_to_root(right, parent)
        sections[key] = (distance, [*left_path, *right_path])
    return sections


def path_to_root(node: int, parent: dict[int, int | None]) -> list[int]:
    path = [node]
    while (previous := parent[path[-1]]) is not None:
        path.append(previous)
    return path


def path_gauge(collector: RailwayCollector, path: list[int]) -> Gauge:
    gauges = {
        collector.adjacency[left][right].gauge
        for left, right in zip(path, path[1:], strict=False)
    }
    return next(iter(gauges)) if len(gauges) == 1 else Gauge.UNKNOWN


def import_osm_network(
    osm_path: Path,
    station_master_path: Path,
    *,
    expected_osm_checksum: str,
    expected_station_master_checksum: str,
    dataset_id: str,
    dataset_name: str,
    dataset_version: str,
    osm_source_url: str,
    station_source_name: str,
    station_source_url: str,
    station_source_license: str,
    retrieved_at: str,
    minimum_station_coverage: float = 1.0,
    max_snap_distance_km: float = 0.5,
    location_storage: str = "flex_mem",
) -> OsmImportResult:
    if not 0 < minimum_station_coverage <= 1:
        raise GraphBuildError("minimum station coverage must be above 0 and at most 1")
    if max_snap_distance_km <= 0:
        raise GraphBuildError("maximum snap distance must be positive")
    verify_file_checksum(osm_path, expected_osm_checksum, "OSM input")
    verify_file_checksum(
        station_master_path, expected_station_master_checksum, "station master"
    )
    station_master = load_station_master(station_master_path)
    collector = RailwayCollector(set(station_master))
    collector.apply_file(str(osm_path), locations=True, idx=location_storage)
    roots, station_points, missing = snap_stations(
        collector, station_master, max_snap_distance_km
    )
    coverage = len(roots) / len(station_master)
    if coverage < minimum_station_coverage:
        missing_preview = ", ".join(missing[:20])
        raise GraphBuildError(
            f"station coverage {coverage:.3%} is below "
            f"{minimum_station_coverage:.3%}; missing: {missing_preview}"
        )

    station_provenance = Provenance(
        source_name=station_source_name,
        source_url=AnyHttpUrl(station_source_url),
        license=station_source_license,
        retrieved_at=retrieved_at,
        confidence="identity from reviewed station master; coordinate matched to OSM",
    )
    section_provenance = Provenance(
        source_name="OpenStreetMap railway topology",
        source_url=AnyHttpUrl(osm_source_url),
        license="ODbL-1.0",
        retrieved_at=retrieved_at,
        confidence=(
            "derived physical topology; direction and operational suitability "
            "require authoritative review"
        ),
    )
    stations = [
        Station(
            id=f"station:{code}",
            code=code,
            name=station_master[code].name,
            state=State(
                code=station_master[code].state_code,
                name=station_master[code].state_name,
            ),
            zone=Zone(
                code=station_master[code].zone_code,
                name=station_master[code].zone_name,
            ),
            latitude=station_points[code].latitude,
            longitude=station_points[code].longitude,
            provenance=station_provenance,
        )
        for code in sorted(roots)
    ]
    compressed = compress_station_graph(collector, roots)
    sections = []
    for (from_code, to_code), (distance, path) in sorted(compressed.items()):
        coordinates = [collector.coordinates[node] for node in path]
        coordinates[0] = (
            station_points[from_code].longitude,
            station_points[from_code].latitude,
        )
        coordinates[-1] = (
            station_points[to_code].longitude,
            station_points[to_code].latitude,
        )
        sections.append(
            Section(
                id=f"section:{from_code}-{to_code}",
                from_code=from_code,
                to_code=to_code,
                gauge=path_gauge(collector, path),
                direction=Direction.BIDIRECTIONAL,
                distance_km=round(distance, 6),
                geometry=Geometry(coordinates=coordinates),
                provenance=section_provenance,
            )
        )

    bundle = ImportBundle(
        dataset=DatasetVersion(
            dataset=Dataset(id=dataset_id, name=dataset_name),
            version=dataset_version,
            classification=DataClassification.OPEN,
            synthetic=False,
            provenance=Provenance(
                source_name=f"OpenStreetMap + {station_source_name}",
                source_url=AnyHttpUrl(osm_source_url),
                license=f"ODbL-1.0 + {station_source_license}",
                retrieved_at=retrieved_at,
                confidence=(
                    f"{len(roots)}/{len(station_master)} station identities matched; "
                    "physical topology requires authoritative operational review"
                ),
            ),
        ),
        stations=stations,
        sections=sections,
    )
    build_graph_snapshot(bundle)
    return OsmImportResult(
        bundle=bundle,
        station_master_count=len(station_master),
        matched_station_count=len(roots),
        missing_station_codes=missing,
        railway_node_count=len(collector.coordinates),
        railway_way_count=collector.railway_way_count,
    )


def write_import_result(result: OsmImportResult, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(
            result.bundle.model_dump(mode="json"),
            indent=2,
            ensure_ascii=True,
        )
        + "\n",
        encoding="utf-8",
    )
