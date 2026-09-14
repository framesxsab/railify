"""Bounded, explainable graph queries over a verified static snapshot.

This module intentionally keeps all algorithms in-process while Railify only
ships a tiny declared demo graph.  It is not evidence of national routing
coverage or operational train routing.
"""

from __future__ import annotations

import heapq
import math
from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel

from app.graph_snapshots import GraphEdge, GraphNode, GraphSnapshot, load_graph_snapshot

EARTH_RADIUS_KM = 6371.0088


class RouteNotFoundError(ValueError):
    """Raised when no directed path connects the requested stations."""


class RouteStep(BaseModel):
    from_code: str
    to_code: str
    section_id: str
    distance_km: float
    provenance: dict[str, str]


class RouteResult(BaseModel):
    stations: list[str]
    steps: list[RouteStep]
    distance_km: float
    explanation: str


class GraphIntelligence:
    """Read-only station, route, and metric queries for one graph snapshot."""

    def __init__(
        self,
        snapshot: GraphSnapshot,
        coverage_label: str = "bounded demo corridor",
        coverage_note: str = "Static demo graph only; not a national network or train timetable.",
    ) -> None:
        snapshot.verify_checksum()
        self.snapshot = snapshot
        self.coverage_label = coverage_label
        self.coverage_note = coverage_note
        self.nodes = {node.code: node for node in snapshot.nodes}
        self.adjacency: dict[str, list[GraphEdge]] = defaultdict(list)
        for edge in snapshot.edges:
            self.adjacency[edge.from_code].append(edge)
        for edges in self.adjacency.values():
            edges.sort(key=lambda edge: (edge.distance_km, edge.to_code, edge.id))
        self._betweenness: dict[str, float] | None = None

    @classmethod
    def from_path(
        cls, path: Path, coverage_label: str, coverage_note: str
    ) -> GraphIntelligence:
        return cls(load_graph_snapshot(path), coverage_label, coverage_note)

    def search_stations(self, query: str, limit: int, offset: int = 0) -> list[GraphNode]:
        needle = query.strip().casefold()
        if not needle:
            return []
        matches = [
            station
            for station in self.nodes.values()
            if needle in station.code.casefold() or needle in station.name.casefold()
        ]
        start = max(offset, 0)
        ordered = sorted(matches, key=lambda station: (station.name.casefold(), station.code))
        return ordered[start : start + limit]

    def nearby_stations(
        self, latitude: float, longitude: float, radius_km: float, limit: int, offset: int = 0
    ) -> list[tuple[GraphNode, float]]:
        results = [
            (station, _haversine_km(latitude, longitude, station.latitude, station.longitude))
            for station in self.nodes.values()
        ]
        start = max(offset, 0)
        return sorted(
            (item for item in results if item[1] <= radius_km),
            key=lambda item: (item[1], item[0].code),
        )[start : start + limit]

    def station_profile(self, code: str) -> dict[str, object] | None:
        station = self.nodes.get(code.upper())
        if station is None:
            return None
        outgoing = self.adjacency[station.code]
        incoming = [edge for edge in self.snapshot.edges if edge.to_code == station.code]
        metrics = self.metrics_for(station.code)
        return {
            "station": station.model_dump(mode="json"),
            "connections": {
                "outgoing": sorted({edge.to_code for edge in outgoing}),
                "incoming": sorted({edge.from_code for edge in incoming}),
            },
            "metrics": metrics,
        }

    def metadata(self) -> dict[str, object]:
        manifest = self.snapshot.manifest
        return {
            "dataset_id": manifest.dataset_id,
            "dataset_version": manifest.dataset_version,
            "graph_checksum": manifest.graph_checksum,
            "statistics": manifest.statistics.model_dump(mode="json"),
            "provenance": manifest.provenance.model_dump(mode="json"),
            "coverage": {
                "label": self.coverage_label,
                "limitation": self.coverage_note,
            },
        }

    def routes(self, from_code: str, to_code: str, alternatives: int) -> list[RouteResult]:
        origin, destination = from_code.upper(), to_code.upper()
        if origin not in self.nodes or destination not in self.nodes:
            raise RouteNotFoundError("origin or destination station is not in this graph snapshot")
        if origin == destination:
            return [
                RouteResult(
                    stations=[origin],
                    steps=[],
                    distance_km=0,
                    explanation="Origin equals destination.",
                )
            ]

        first = self._shortest_path(origin, destination, blocked_edges=set())
        if first is None:
            raise RouteNotFoundError("no directed route exists between the requested stations")

        # Yen's algorithm keeps a candidate set across iterations, so a later
        # branch cannot be hidden by the first alternative that diverges from
        # the same edge.  This is bounded by the public alternatives limit.
        paths = [first]
        accepted_signatures = {self._path_signature(first)}
        candidates: list[tuple[float, tuple[str, ...], list[GraphEdge]]] = []
        candidate_signatures: set[tuple[str, ...]] = set()
        for path_index in range(1, alternatives):
            previous_path = paths[path_index - 1]
            for spur_index in range(len(previous_path)):
                root_path = previous_path[:spur_index]
                root_signature = self._path_signature(root_path)
                spur_node = origin if not root_path else root_path[-1].to_code
                blocked_edges = {
                    path[spur_index].id
                    for path in paths
                    if len(path) > spur_index
                    and self._path_signature(path)[:spur_index] == root_signature
                }
                root_nodes = [origin, *(edge.to_code for edge in root_path)]
                spur_path = self._shortest_path(
                    spur_node,
                    destination,
                    blocked_edges=blocked_edges,
                    blocked_nodes=set(root_nodes[:-1]),
                )
                if spur_path is None:
                    continue

                candidate = [*root_path, *spur_path]
                signature = self._path_signature(candidate)
                if signature in accepted_signatures or signature in candidate_signatures:
                    continue
                heapq.heappush(candidates, (self._path_distance(candidate), signature, candidate))
                candidate_signatures.add(signature)

            next_path: list[GraphEdge] | None = None
            while candidates:
                _, signature, candidate = heapq.heappop(candidates)
                candidate_signatures.discard(signature)
                if signature not in accepted_signatures:
                    next_path = candidate
                    break
            if next_path is None:
                break
            paths.append(next_path)
            accepted_signatures.add(self._path_signature(next_path))
        return [self._route_result(origin, path) for path in paths]

    def _shortest_path(
        self,
        origin: str,
        destination: str,
        *,
        blocked_edges: set[str],
        blocked_nodes: set[str] | None = None,
    ) -> list[GraphEdge] | None:
        excluded_nodes = blocked_nodes or set()
        if origin in excluded_nodes or destination in excluded_nodes:
            return None
        queue: list[tuple[float, tuple[str, ...], str, list[GraphEdge]]] = [(0, (), origin, [])]
        best: dict[str, tuple[float, tuple[str, ...]]] = {origin: (0, ())}
        while queue:
            distance, signature, station, path = heapq.heappop(queue)
            if best.get(station) != (distance, signature):
                continue
            if station == destination:
                return path
            for edge in self.adjacency[station]:
                if edge.id in blocked_edges or edge.to_code in excluded_nodes:
                    continue
                next_distance = distance + edge.distance_km
                next_signature = signature + (edge.id,)
                current = best.get(edge.to_code)
                if current is None or (next_distance, next_signature) < current:
                    best[edge.to_code] = (next_distance, next_signature)
                    heapq.heappush(
                        queue, (next_distance, next_signature, edge.to_code, path + [edge])
                    )
        return None

    @staticmethod
    def _path_signature(path: list[GraphEdge]) -> tuple[str, ...]:
        return tuple(edge.id for edge in path)

    @staticmethod
    def _path_distance(path: list[GraphEdge]) -> float:
        return sum(edge.distance_km for edge in path)

    def _route_result(self, origin: str, path: list[GraphEdge]) -> RouteResult:
        stations = [origin, *(edge.to_code for edge in path)]
        return RouteResult(
            stations=stations,
            steps=[
                RouteStep(
                    from_code=edge.from_code,
                    to_code=edge.to_code,
                    section_id=edge.source_section_id,
                    distance_km=edge.distance_km,
                    provenance=edge.provenance.model_dump(mode="json"),
                )
                for edge in path
            ],
            distance_km=self._path_distance(path),
            explanation=(
                "Minimum total declared section distance; ties use stable edge identifiers."
            ),
        )

    def metrics_for(self, code: str) -> dict[str, object]:
        outgoing = len(self.adjacency[code])
        incoming = sum(edge.to_code == code for edge in self.snapshot.edges)
        total_degree = incoming + outgoing
        node_count = len(self.nodes)
        # Normalised undirected degree is transparent and avoids overstating a small fixture.
        degree_centrality = total_degree / (2 * (node_count - 1)) if node_count > 1 else 0.0
        if self._betweenness is None:
            self._betweenness = self._weighted_betweenness()
        betweenness_centrality = self._betweenness[code]
        corridor_importance = (degree_centrality + betweenness_centrality) / 2
        return {
            "in_degree": incoming,
            "out_degree": outgoing,
            "degree_centrality": round(degree_centrality, 6),
            "betweenness_centrality": round(betweenness_centrality, 6),
            "corridor_importance": round(corridor_importance, 6),
            "formula": (
                "corridor importance equals the mean of normalised directed degree and "
                "weighted directed betweenness centrality."
            ),
            "limitation": (
                "Metrics describe this static declared graph, not passenger volume, capacity, "
                "service frequency, or operational importance."
            ),
        }

    def _weighted_betweenness(self) -> dict[str, float]:
        """Return normalized directed betweenness using declared edge distances."""

        centrality = {code: 0.0 for code in self.nodes}
        for source in sorted(self.nodes):
            predecessors: dict[str, list[str]] = {code: [] for code in self.nodes}
            path_counts = {code: 0.0 for code in self.nodes}
            path_counts[source] = 1.0
            distances = {code: math.inf for code in self.nodes}
            distances[source] = 0.0
            stack: list[str] = []
            queue: list[tuple[float, str]] = [(0.0, source)]

            while queue:
                distance, station = heapq.heappop(queue)
                if distance != distances[station]:
                    continue
                stack.append(station)
                for edge in self.adjacency[station]:
                    neighbor = edge.to_code
                    candidate_distance = distance + edge.distance_km
                    if candidate_distance < distances[neighbor]:
                        distances[neighbor] = candidate_distance
                        heapq.heappush(queue, (candidate_distance, neighbor))
                        path_counts[neighbor] = path_counts[station]
                        predecessors[neighbor] = [station]
                    elif candidate_distance == distances[neighbor]:
                        path_counts[neighbor] += path_counts[station]
                        predecessors[neighbor].append(station)

            dependency = {code: 0.0 for code in self.nodes}
            while stack:
                station = stack.pop()
                for predecessor in predecessors[station]:
                    dependency[predecessor] += (
                        path_counts[predecessor] / path_counts[station]
                    ) * (1 + dependency[station])
                if station != source:
                    centrality[station] += dependency[station]

        node_count = len(self.nodes)
        if node_count <= 2:
            return centrality
        scale = 1 / ((node_count - 1) * (node_count - 2))
        return {code: value * scale for code, value in centrality.items()}


def _haversine_km(
    latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float
) -> float:
    latitude_delta = math.radians(latitude_b - latitude_a)
    longitude_delta = math.radians(longitude_b - longitude_a)
    a = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(math.radians(latitude_a))
        * math.cos(math.radians(latitude_b))
        * math.sin(longitude_delta / 2) ** 2
    )
    return EARTH_RADIUS_KM * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
