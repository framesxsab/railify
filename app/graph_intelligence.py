"""Bounded, explainable graph queries over a verified static snapshot.

This module keeps graph algorithms in pure-Python stdlib structures with
precomputed search, spatial, and reverse-adjacency indexes.
"""

from __future__ import annotations

import hashlib
import heapq
import math
import re
import threading
import time
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.graph_snapshots import (
    EdgeRecord,
    GraphNode,
    GraphSnapshot,
    load_graph_snapshot,
)

EARTH_RADIUS_KM = 6371.0088
GRID_CELL_DEG = 0.25
BETWEENNESS_EXACT_LIMIT = 2_000
BETWEENNESS_SAMPLE_PIVOTS = 256
TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")

MetricsStatus = Literal["pending", "computing", "ready"]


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
        *,
        verify_checksum: bool = True,
    ) -> None:
        if verify_checksum:
            snapshot.verify_checksum()
        self.snapshot = snapshot
        self.coverage_label = coverage_label
        self.coverage_note = coverage_note
        self.nodes = {node.code: node for node in snapshot.nodes}
        self.adjacency: dict[str, list[EdgeRecord]] = defaultdict(list)
        self.incoming: dict[str, list[EdgeRecord]] = defaultdict(list)
        for edge in snapshot.edges:
            self.adjacency[edge.from_code].append(edge)
            self.incoming[edge.to_code].append(edge)
        for edges in self.adjacency.values():
            edges.sort(key=lambda edge: (edge.distance_km, edge.to_code, edge.id))
        for edges in self.incoming.values():
            edges.sort(key=lambda edge: (edge.distance_km, edge.from_code, edge.id))

        self._sorted_nodes: list[GraphNode] = sorted(
            self.nodes.values(),
            key=lambda station: (station.name.casefold(), station.code),
        )
        self._sorted_codes: list[tuple[str, str]] = sorted(
            (code.casefold(), code) for code in self.nodes
        )
        token_entries: list[tuple[str, str]] = []
        for node in self._sorted_nodes:
            for token in TOKEN_SPLIT_RE.split(node.name.casefold()):
                if token:
                    token_entries.append((token, node.code))
        self._sorted_tokens: list[tuple[str, str]] = sorted(set(token_entries))

        self._spatial_grid: dict[tuple[int, int], list[GraphNode]] = defaultdict(list)
        for node in self._sorted_nodes:
            cell = (
                math.floor(node.latitude / GRID_CELL_DEG),
                math.floor(node.longitude / GRID_CELL_DEG),
            )
            self._spatial_grid[cell].append(node)

        if self._sorted_nodes:
            self._bounds: tuple[float, float, float, float] = (
                min(node.longitude for node in self._sorted_nodes),
                min(node.latitude for node in self._sorted_nodes),
                max(node.longitude for node in self._sorted_nodes),
                max(node.latitude for node in self._sorted_nodes),
            )
        else:
            self._bounds = (0.0, 0.0, 0.0, 0.0)

        self._component_of: dict[str, int] = self._compute_weak_components()

        self._metrics_lock = threading.Lock()
        self._metrics_status: MetricsStatus = "pending"
        self._metrics_approximate = len(self.nodes) > BETWEENNESS_EXACT_LIMIT
        self._betweenness: dict[str, float] | None = None

    @classmethod
    def from_path(
        cls, path: Path, coverage_label: str, coverage_note: str
    ) -> GraphIntelligence:
        return cls(load_graph_snapshot(path), coverage_label, coverage_note)

    @property
    def metrics_status(self) -> MetricsStatus:
        with self._metrics_lock:
            return "ready" if self._betweenness is not None else self._metrics_status

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return self._bounds

    def component_of(self, code: str) -> int | None:
        return self._component_of.get(code.upper())

    def _compute_weak_components(self) -> dict[str, int]:
        neighbors: dict[str, set[str]] = {code: set() for code in self.nodes}
        for edge in self.snapshot.edges:
            neighbors[edge.from_code].add(edge.to_code)
            neighbors[edge.to_code].add(edge.from_code)
        component_of: dict[str, int] = {}
        component_id = 0
        for start in sorted(neighbors):
            if start in component_of:
                continue
            frontier = [start]
            component_of[start] = component_id
            while frontier:
                current = frontier.pop()
                for neighbor in neighbors[current]:
                    if neighbor not in component_of:
                        component_of[neighbor] = component_id
                        frontier.append(neighbor)
            component_id += 1
        return component_of

    def set_precomputed_betweenness(
        self,
        values: dict[str, float],
        *,
        approximate: bool = True,
    ) -> None:
        with self._metrics_lock:
            self._betweenness = dict(values)
            self._metrics_approximate = approximate
            self._metrics_status = "ready"

    def load_precomputed_metrics(self, path: Path) -> bool:
        """Load cached betweenness metrics if the graph checksum matches."""

        if not path.is_file():
            return False
        import json

        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("graph_checksum") != self.snapshot.manifest.graph_checksum:
            return False
        values = payload.get("betweenness")
        if not isinstance(values, dict) or set(values) != set(self.nodes):
            return False
        parsed = {str(code): float(score) for code, score in values.items()}
        with self._metrics_lock:
            self._betweenness = parsed
            self._metrics_approximate = bool(payload.get("approximate", False))
            self._metrics_status = "ready"
        return True

    def warm_metrics(self) -> None:
        """Compute and cache betweenness centrality once per graph instance."""

        with self._metrics_lock:
            if self._betweenness is not None or self._metrics_status == "computing":
                return
            self._metrics_status = "computing"

        approximate = len(self.nodes) > BETWEENNESS_EXACT_LIMIT
        if approximate:
            pivots = self._sample_pivots(BETWEENNESS_SAMPLE_PIVOTS)
            computed = self._weighted_betweenness(pivots=pivots)
        else:
            computed = self._weighted_betweenness(pivots=None)

        with self._metrics_lock:
            self._betweenness = computed
            self._metrics_approximate = approximate
            self._metrics_status = "ready"

    def start_warm_metrics_background(self) -> threading.Thread | None:
        """Warm small graphs synchronously or large graphs in a daemon thread."""

        if len(self.nodes) <= BETWEENNESS_EXACT_LIMIT:
            self.warm_metrics()
            return None
        with self._metrics_lock:
            if self._betweenness is not None or self._metrics_status == "computing":
                return None
        worker = threading.Thread(
            target=self.warm_metrics,
            name="railify-metrics-warmup",
            daemon=True,
        )
        worker.start()
        return worker

    def _sample_pivots(self, k: int) -> list[str]:
        hashed = sorted(
            self.nodes,
            key=lambda code: (
                hashlib.sha256(code.encode("utf-8")).hexdigest(),
                code,
            ),
        )
        return hashed[: min(k, len(hashed))]

    def search_stations(
        self,
        query: str = "",
        limit: int = 20,
        offset: int = 0,
        *,
        state_code: str | None = None,
        zone_code: str | None = None,
    ) -> list[GraphNode]:
        needle = query.strip().casefold()
        start = max(offset, 0)
        state_filter = state_code.strip().upper() if state_code else None
        zone_filter = zone_code.strip().upper() if zone_code else None

        def matches_filters(station: GraphNode) -> bool:
            if state_filter and station.state_code != state_filter:
                return False
            if zone_filter and station.zone_code != zone_filter:
                return False
            return True

        if not needle:
            if not state_filter and not zone_filter:
                return self._sorted_nodes[start : start + limit]
            filtered = [station for station in self._sorted_nodes if matches_filters(station)]
            return filtered[start : start + limit]

        candidate_codes: set[str] = set()
        code_idx = bisect_left(self._sorted_codes, (needle, ""))
        while code_idx < len(self._sorted_codes):
            code_cf, code = self._sorted_codes[code_idx]
            if not code_cf.startswith(needle):
                break
            candidate_codes.add(code)
            code_idx += 1

        token_idx = bisect_left(self._sorted_tokens, (needle, ""))
        while token_idx < len(self._sorted_tokens):
            token, code = self._sorted_tokens[token_idx]
            if not token.startswith(needle):
                break
            candidate_codes.add(code)
            token_idx += 1

        matches = [
            self.nodes[code]
            for code in candidate_codes
            if matches_filters(self.nodes[code])
        ]
        if len(matches) < start + limit and (
            len(needle) >= 3 or len(self.nodes) <= 500
        ):
            for station in self._sorted_nodes:
                if station.code in candidate_codes or not matches_filters(station):
                    continue
                if needle in station.code.casefold() or needle in station.name.casefold():
                    candidate_codes.add(station.code)
                    matches.append(station)

        ordered = sorted(matches, key=lambda station: (station.name.casefold(), station.code))
        return ordered[start : start + limit]

    def nearby_stations(
        self, latitude: float, longitude: float, radius_km: float, limit: int, offset: int = 0
    ) -> list[tuple[GraphNode, float]]:
        start = max(offset, 0)
        lat_deg = radius_km / 110.5 + 1e-6
        max_abs_lat = min(abs(latitude) + lat_deg, 89.9)
        cos_lat = max(math.cos(math.radians(max_abs_lat)), 1e-6)
        lon_deg = radius_km / (111.32 * cos_lat) + 1e-6

        if lon_deg >= 180.0 or lat_deg >= 90.0:
            candidates = self._sorted_nodes
        else:
            min_lat = max(-90.0, latitude - lat_deg)
            max_lat = min(90.0, latitude + lat_deg)
            min_lon = longitude - lon_deg
            max_lon = longitude + lon_deg
            if min_lon < -180.0 or max_lon > 180.0:
                candidates = self._sorted_nodes
            else:
                candidates = self.stations_in_bbox(min_lon, min_lat, max_lon, max_lat)

        results = [
            (station, _haversine_km(latitude, longitude, station.latitude, station.longitude))
            for station in candidates
        ]
        return sorted(
            (item for item in results if item[1] <= radius_km),
            key=lambda item: (item[1], item[0].code),
        )[start : start + limit]

    def stations_in_bbox(
        self, min_lon: float, min_lat: float, max_lon: float, max_lat: float
    ) -> list[GraphNode]:
        min_row = math.floor(min_lat / GRID_CELL_DEG)
        max_row = math.floor(max_lat / GRID_CELL_DEG)
        min_col = math.floor(min_lon / GRID_CELL_DEG)
        max_col = math.floor(max_lon / GRID_CELL_DEG)
        hits: list[GraphNode] = []
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                for station in self._spatial_grid.get((row, col), ()):
                    if (
                        min_lon <= station.longitude <= max_lon
                        and min_lat <= station.latitude <= max_lat
                    ):
                        hits.append(station)
        return hits

    def station_profile(self, code: str) -> dict[str, object] | None:
        station = self.nodes.get(code.upper())
        if station is None:
            return None
        outgoing = self.adjacency[station.code]
        incoming = self.incoming[station.code]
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
            "bounds": list(self._bounds),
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
        if self._component_of[origin] != self._component_of[destination]:
            raise RouteNotFoundError(
                "origin and destination are in different network components"
            )

        first = self._shortest_path(origin, destination, blocked_edges=set())
        if first is None:
            raise RouteNotFoundError("no directed route exists between the requested stations")

        # Yen's algorithm keeps a candidate set across iterations, so a later
        # branch cannot be hidden by the first alternative that diverges from
        # the same edge.  This is bounded by the public alternatives limit.
        paths = [first]
        accepted_signatures = {self._path_signature(first)}
        candidates: list[tuple[float, tuple[str, ...], list[EdgeRecord]]] = []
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

            next_path: list[EdgeRecord] | None = None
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
    ) -> list[EdgeRecord] | None:
        excluded_nodes = blocked_nodes or set()
        if origin in excluded_nodes or destination in excluded_nodes:
            return None
        queue: list[tuple[float, tuple[str, ...], str, list[EdgeRecord]]] = [(0, (), origin, [])]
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
    def _path_signature(path: list[EdgeRecord]) -> tuple[str, ...]:
        return tuple(edge.id for edge in path)

    @staticmethod
    def _path_distance(path: list[EdgeRecord]) -> float:
        return sum(edge.distance_km for edge in path)

    def _route_result(self, origin: str, path: list[EdgeRecord]) -> RouteResult:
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
        incoming = len(self.incoming[code])
        total_degree = incoming + outgoing
        node_count = len(self.nodes)
        # Normalised undirected degree is transparent and avoids overstating a small fixture.
        degree_centrality = total_degree / (2 * (node_count - 1)) if node_count > 1 else 0.0

        with self._metrics_lock:
            betweenness_map = self._betweenness
            approximate = self._metrics_approximate
            status: MetricsStatus = "ready" if betweenness_map is not None else self._metrics_status

        if betweenness_map is None and node_count <= BETWEENNESS_EXACT_LIMIT:
            self.warm_metrics()
            with self._metrics_lock:
                betweenness_map = self._betweenness
                approximate = self._metrics_approximate
                status = "ready" if betweenness_map is not None else self._metrics_status

        if betweenness_map is None:
            self.start_warm_metrics_background()
            with self._metrics_lock:
                status = "ready" if self._betweenness is not None else self._metrics_status
                betweenness_map = self._betweenness
                approximate = self._metrics_approximate

        if betweenness_map is None:
            return {
                "in_degree": incoming,
                "out_degree": outgoing,
                "degree_centrality": round(degree_centrality, 6),
                "betweenness_centrality": None,
                "corridor_importance": None,
                "metrics_status": status,
                "formula": (
                    "approximate: 256-pivot sampled betweenness warm-up in progress; "
                    "corridor importance combines normalised degree and betweenness."
                ),
                "limitation": (
                    "Metrics describe this static declared graph, not passenger volume, capacity, "
                    "service frequency, or operational importance. "
                    "approximate: 256-pivot sampled betweenness."
                ),
            }

        betweenness_centrality = betweenness_map[code]
        corridor_importance = (degree_centrality + betweenness_centrality) / 2
        if approximate:
            formula = (
                "approximate: 256-pivot sampled betweenness; corridor importance equals the "
                "mean of normalised directed degree and sampled weighted directed betweenness."
            )
            limitation = (
                "Metrics describe this static declared graph, not passenger volume, capacity, "
                "service frequency, or operational importance. "
                "approximate: 256-pivot sampled betweenness."
            )
        else:
            formula = (
                "corridor importance equals the mean of normalised directed degree and "
                "weighted directed betweenness centrality."
            )
            limitation = (
                "Metrics describe this static declared graph, not passenger volume, capacity, "
                "service frequency, or operational importance."
            )
        return {
            "in_degree": incoming,
            "out_degree": outgoing,
            "degree_centrality": round(degree_centrality, 6),
            "betweenness_centrality": round(betweenness_centrality, 6),
            "corridor_importance": round(corridor_importance, 6),
            "metrics_status": "ready",
            "formula": formula,
            "limitation": limitation,
        }

    def _weighted_betweenness(self, *, pivots: list[str] | None) -> dict[str, float]:
        """Return normalized directed betweenness using declared edge distances."""

        sources = pivots if pivots is not None else sorted(self.nodes)
        centrality = {code: 0.0 for code in self.nodes}
        for idx, source in enumerate(sources):
            if pivots is not None and idx > 0 and idx % 2 == 0:
                time.sleep(0.001)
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
                    if candidate_distance < distances[neighbor] and not math.isclose(
                        candidate_distance, distances[neighbor], rel_tol=1e-9, abs_tol=1e-9
                    ):
                        distances[neighbor] = candidate_distance
                        heapq.heappush(queue, (candidate_distance, neighbor))
                        path_counts[neighbor] = path_counts[station]
                        predecessors[neighbor] = [station]
                    elif math.isclose(
                        candidate_distance, distances[neighbor], rel_tol=1e-9, abs_tol=1e-9
                    ):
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
        if node_count <= 2 or not sources:
            return centrality
        sample_scale = node_count / len(sources)
        scale = sample_scale / ((node_count - 1) * (node_count - 2))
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
