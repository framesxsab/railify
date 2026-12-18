"""Deterministic, provenance-preserving materialised routing graph snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from app.data_contracts import Direction, ImportBundle, Provenance, Station, validate_bundle

GEOMETRY_ENDPOINT_TOLERANCE_DEGREES = 0.02


class GraphBuildError(ValueError):
    """Raised when an input bundle cannot safely become a routing graph."""


class GraphNode(BaseModel):
    code: str
    name: str
    latitude: float
    longitude: float
    state_code: str
    zone_code: str
    provenance: Provenance


class GraphEdge(BaseModel):
    id: str
    source_section_id: str
    from_code: str
    to_code: str
    distance_km: float = Field(gt=0)
    gauge: str
    provenance: Provenance


@dataclass(slots=True, frozen=True)
class SlotsGraphEdge:
    """Compact __slots__ edge representation for low-RSS national runtime graphs."""

    id: str
    source_section_id: str
    from_code: str
    to_code: str
    distance_km: float
    gauge: str
    provenance: Provenance


EdgeRecord = GraphEdge | SlotsGraphEdge


class GraphStatistics(BaseModel):
    station_count: int = Field(ge=0)
    directed_edge_count: int = Field(ge=0)
    weak_component_count: int = Field(ge=0)
    component_sizes: list[int]
    largest_component_size: int = 0
    isolated_station_count: int = 0
    component_policy: str = "multi_component_allowed"


class GraphBuildManifest(BaseModel):
    format_version: str = "1.0"
    dataset_id: str
    dataset_version: str
    input_checksum: str
    graph_checksum: str
    statistics: GraphStatistics
    provenance: Provenance


class GraphSnapshot(BaseModel):
    manifest: GraphBuildManifest
    nodes: list[GraphNode]
    edges: list[GraphEdge]

    def verify_checksum(self) -> None:
        actual = graph_checksum(self.nodes, self.edges)
        if actual != self.manifest.graph_checksum:
            raise GraphBuildError("graph snapshot checksum does not match its graph artifact")


def canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def checksum(payload: object) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def graph_checksum(nodes: list[GraphNode], edges: list[GraphEdge]) -> str:
    return checksum(
        {
            "nodes": [node.model_dump(mode="json") for node in nodes],
            "edges": [edge.model_dump(mode="json") for edge in edges],
        }
    )


def _station_matches_point(station: Station, point: tuple[float, float]) -> bool:
    longitude, latitude = point
    return (
        abs(station.longitude - longitude) <= GEOMETRY_ENDPOINT_TOLERANCE_DEGREES
        and abs(station.latitude - latitude) <= GEOMETRY_ENDPOINT_TOLERANCE_DEGREES
    )


def _validate_geometry_endpoints(bundle: ImportBundle) -> None:
    stations_by_code = {station.code: station for station in bundle.stations}
    for section in bundle.sections:
        start, end = section.geometry.coordinates[0], section.geometry.coordinates[-1]
        if not _station_matches_point(stations_by_code[section.from_code], start):
            raise GraphBuildError(
                f"section {section.id} geometry does not begin near its source station"
            )
        if not _station_matches_point(stations_by_code[section.to_code], end):
            raise GraphBuildError(
                f"section {section.id} geometry does not end near its destination station"
            )


def _weak_component_sizes(nodes: list[GraphNode], edges: list[GraphEdge]) -> list[int]:
    neighbors = {node.code: set[str]() for node in nodes}
    for edge in edges:
        neighbors[edge.from_code].add(edge.to_code)
        neighbors[edge.to_code].add(edge.from_code)

    unseen = set(neighbors)
    sizes: list[int] = []
    while unseen:
        start = min(unseen)
        frontier = [start]
        seen = {start}
        unseen.remove(start)
        while frontier:
            current = frontier.pop()
            for neighbor in sorted(neighbors[current] - seen):
                seen.add(neighbor)
                unseen.discard(neighbor)
                frontier.append(neighbor)
        sizes.append(len(seen))
    return sorted(sizes, reverse=True)


def _materialize_edges(bundle: ImportBundle) -> list[GraphEdge]:
    edges: list[GraphEdge] = []
    for section in bundle.sections:
        edges.append(
            GraphEdge(
                id=f"{section.id}:forward",
                source_section_id=section.id,
                from_code=section.from_code,
                to_code=section.to_code,
                distance_km=section.distance_km,
                gauge=section.gauge.value,
                provenance=section.provenance,
            )
        )
        if section.direction is Direction.BIDIRECTIONAL:
            edges.append(
                GraphEdge(
                    id=f"{section.id}:reverse",
                    source_section_id=section.id,
                    from_code=section.to_code,
                    to_code=section.from_code,
                    distance_km=section.distance_km,
                    gauge=section.gauge.value,
                    provenance=section.provenance,
                )
            )
    return sorted(edges, key=lambda edge: edge.id)


def build_graph_snapshot(bundle: ImportBundle) -> GraphSnapshot:
    """Build a deterministic directed graph snapshot from a validated bundle."""

    report = validate_bundle(bundle)
    if not report.is_valid:
        issue_codes = ", ".join(issue.code for issue in report.issues)
        raise GraphBuildError(f"source bundle failed validation: {issue_codes}")
    _validate_geometry_endpoints(bundle)

    nodes = sorted(
        [
            GraphNode(
                code=station.code,
                name=station.name,
                latitude=station.latitude,
                longitude=station.longitude,
                state_code=station.state.code,
                zone_code=station.zone.code,
                provenance=station.provenance,
            )
            for station in bundle.stations
        ],
        key=lambda node: node.code,
    )
    edges = _materialize_edges(bundle)
    if not edges:
        raise GraphBuildError("source bundle contains no directed edges")
    component_sizes = _weak_component_sizes(nodes, edges)
    connected_codes = {edge.from_code for edge in edges} | {edge.to_code for edge in edges}
    isolated_station_count = sum(1 for node in nodes if node.code not in connected_codes)

    statistics = GraphStatistics(
        station_count=len(nodes),
        directed_edge_count=len(edges),
        weak_component_count=len(component_sizes),
        component_sizes=component_sizes,
        largest_component_size=component_sizes[0] if component_sizes else 0,
        isolated_station_count=isolated_station_count,
        component_policy="multi_component_allowed",
    )
    manifest = GraphBuildManifest(
        dataset_id=bundle.dataset.dataset.id,
        dataset_version=bundle.dataset.version,
        input_checksum=checksum(bundle.model_dump(mode="json")),
        graph_checksum=graph_checksum(nodes, edges),
        statistics=statistics,
        provenance=bundle.dataset.provenance,
    )
    return GraphSnapshot(manifest=manifest, nodes=nodes, edges=edges)


def write_graph_snapshot(bundle: ImportBundle, destination: Path) -> GraphSnapshot:
    snapshot = build_graph_snapshot(bundle)
    snapshot.verify_checksum()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        canonical_json(snapshot.model_dump(mode="json")) + "\n",
        encoding="utf-8",
    )
    return snapshot


def load_graph_snapshot(path: Path) -> GraphSnapshot:
    snapshot = GraphSnapshot.model_validate_json(path.read_text(encoding="utf-8"))
    snapshot.verify_checksum()
    return snapshot
