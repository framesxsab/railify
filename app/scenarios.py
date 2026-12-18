"""Immutable, bounded Phase 8 scenario estimates over declared fixture snapshots."""

from __future__ import annotations

import hashlib
import heapq
import json
from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator


class NewTrainAction(BaseModel):
    kind: Literal["new_train"]
    section_id: str = Field(pattern=r"^section:[A-Z0-9]{2,8}-[A-Z0-9]{2,8}$")
    additional_units: float = Field(gt=0, le=10)


class MaintenanceBlockAction(BaseModel):
    kind: Literal["maintenance_block"]
    section_id: str = Field(pattern=r"^section:[A-Z0-9]{2,8}-[A-Z0-9]{2,8}$")
    capacity_reduction_fraction: float = Field(gt=0, lt=0.9)


class NewLinkAction(BaseModel):
    kind: Literal["new_link"]
    from_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    to_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    distance_km: float = Field(gt=0, le=200)


ScenarioAction = Annotated[
    NewTrainAction | MaintenanceBlockAction | NewLinkAction,
    Field(discriminator="kind"),
]


class ScenarioRequest(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    actions: list[ScenarioAction] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def actions_are_distinct(self) -> ScenarioRequest:
        keys = [action.model_dump_json() for action in self.actions]
        if len(keys) != len(set(keys)):
            raise ValueError("scenario actions must be distinct")
        return self


class ScenarioEngine:
    def __init__(
        self,
        section_utilisation: list[dict[str, float | str]],
        graph_edges: list[tuple[str, str, float]],
    ) -> None:
        self.section_utilisation = section_utilisation
        self.graph_edges = graph_edges
        self.station_codes = {code for edge in graph_edges for code in edge[:2]}
        self._baseline_sections = {
            str(record["section_id"]): {
                "observed_units": float(record["observed_units"]),
                "capacity_units": float(record["capacity_units"]),
            }
            for record in self.section_utilisation
        }
        self._baseline_topology_metrics = (
            len(self.graph_edges),
            self._reachable_pair_count(self.graph_edges),
            self._mean_shortest_distance(self.graph_edges),
        )
        self._baseline_summary = self._summary(
            self._baseline_sections,
            self.graph_edges,
            topology_metrics=self._baseline_topology_metrics,
        )

    def run(
        self,
        request: ScenarioRequest,
        *,
        live_overlay_sections: Mapping[str, Mapping[str, float]] | None = None,
        live_overlay_summary: dict[str, object] | None = None,
    ) -> dict[str, object]:
        sections = {
            section_id: dict(values)
            for section_id, values in self._baseline_sections.items()
        }
        if live_overlay_sections:
            for section_id, overlay in live_overlay_sections.items():
                if section_id in sections:
                    sections[section_id]["observed_units"] += float(
                        overlay.get("additional_units", 0.0)
                    )
        scenario_edges = list(self.graph_edges)
        baseline = dict(self._baseline_summary)
        topology_changed = False
        for action in request.actions:
            if isinstance(action, NewLinkAction):
                if {action.from_code, action.to_code} - self.station_codes:
                    raise ValueError("new link endpoints must exist in the declared graph")
                if (action.from_code, action.to_code) in {
                    (source, destination) for source, destination, _ in scenario_edges
                }:
                    raise ValueError("new link already exists in the declared graph")
                scenario_edges.extend(
                    [
                        (action.from_code, action.to_code, action.distance_km),
                        (action.to_code, action.from_code, action.distance_km),
                    ]
                )
                topology_changed = True
            else:
                if action.section_id not in sections:
                    raise ValueError("scenario section is not in the declared history fixture")
                section = sections[action.section_id]
                if isinstance(action, NewTrainAction):
                    section["observed_units"] += action.additional_units
                else:
                    section["capacity_units"] *= 1 - action.capacity_reduction_fraction
        estimate = self._summary(
            sections,
            scenario_edges,
            topology_metrics=None if topology_changed else self._baseline_topology_metrics,
        )
        payload = request.model_dump(mode="json")
        result: dict[str, object] = {
            "scenario_checksum": hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
            "name": request.name,
            "baseline": baseline,
            "estimate": estimate,
            "deltas": {
                "max_utilisation": round(
                    float(estimate["max_utilisation"]) - float(baseline["max_utilisation"]), 6
                ),
                "directed_link_count": int(estimate["directed_link_count"])
                - int(baseline["directed_link_count"]),
                "reachable_pair_count": int(estimate["reachable_pair_count"])
                - int(baseline["reachable_pair_count"]),
                "mean_shortest_distance_km": round(
                    float(estimate["mean_shortest_distance_km"])
                    - float(baseline["mean_shortest_distance_km"]),
                    6,
                ),
            },
            "limitation": (
                "Fixture-only estimate. Scenario inputs never mutate graph or history "
                "source data and "
                "do not model timetables, safety, dispatch, or operational feasibility."
            ),
        }
        if live_overlay_summary is not None:
            result["live_overlay"] = live_overlay_summary
        return result

    @staticmethod
    def _summary(
        sections: dict[str, dict[str, float]],
        graph_edges: list[tuple[str, str, float]],
        *,
        topology_metrics: tuple[int, int, float] | None = None,
    ) -> dict[str, float | int | str]:
        utilisation = {
            section_id: values["observed_units"] / values["capacity_units"]
            for section_id, values in sections.items()
        }
        bottleneck = max(utilisation, key=lambda section_id: (utilisation[section_id], section_id))
        if topology_metrics is None:
            directed_link_count = len(graph_edges)
            reachable_pair_count = ScenarioEngine._reachable_pair_count(graph_edges)
            mean_shortest_distance_km = ScenarioEngine._mean_shortest_distance(graph_edges)
        else:
            directed_link_count, reachable_pair_count, mean_shortest_distance_km = topology_metrics
        return {
            "max_utilisation": round(utilisation[bottleneck], 6),
            "bottleneck_section_id": bottleneck,
            "directed_link_count": directed_link_count,
            "reachable_pair_count": reachable_pair_count,
            "mean_shortest_distance_km": mean_shortest_distance_km,
        }

    @staticmethod
    def _reachable_pair_count(graph_edges: list[tuple[str, str, float]]) -> int:
        adjacency: dict[str, set[str]] = {}
        for source, destination, _ in graph_edges:
            adjacency.setdefault(source, set()).add(destination)
            adjacency.setdefault(destination, set())
        total = 0
        for source in adjacency:
            seen = {source}
            pending = [source]
            while pending:
                station = pending.pop()
                for neighbor in adjacency[station] - seen:
                    seen.add(neighbor)
                    pending.append(neighbor)
            total += len(seen) - 1
        return total

    @staticmethod
    def _mean_shortest_distance(graph_edges: list[tuple[str, str, float]]) -> float:
        adjacency: dict[str, list[tuple[str, float]]] = {}
        for source, destination, distance in graph_edges:
            adjacency.setdefault(source, []).append((destination, distance))
            adjacency.setdefault(destination, [])
        distances: list[float] = []
        for source in adjacency:
            best = {source: 0.0}
            pending = [(0.0, source)]
            while pending:
                distance, station = heapq.heappop(pending)
                if distance != best[station]:
                    continue
                for neighbor, edge_distance in adjacency[station]:
                    candidate = distance + edge_distance
                    if candidate < best.get(neighbor, float("inf")):
                        best[neighbor] = candidate
                        heapq.heappush(pending, (candidate, neighbor))
            distances.extend(distance for station, distance in best.items() if station != source)
        return round(sum(distances) / len(distances), 6) if distances else 0.0
