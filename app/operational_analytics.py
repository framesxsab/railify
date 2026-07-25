"""Deterministic Phase 5 analytics over declared, versioned historical inputs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from app.data_contracts import OperationalHistory


@dataclass(frozen=True)
class OperationalAnalytics:
    history: OperationalHistory

    @property
    def checksum(self) -> str:
        payload = json.dumps(
            self.history.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def summary(self) -> dict[str, object]:
        sections = self.section_utilisation()
        stations = self.station_density()
        return {
            "dataset_id": self.history.dataset.dataset.id,
            "dataset_version": self.history.dataset.version,
            "history_checksum": self.checksum,
            "coverage": {
                "label": "synthetic bounded history",
                "limitation": (
                    "Fixture-only schedule, delay, and capacity values; not live railway "
                    "operations "
                    "or a representative service sample."
                ),
            },
            "methodology": {
                "section_utilisation": "observed units / declared capacity units",
                "station_density": (
                    "mean of normalised scheduled stop count, mean delay minutes, and adjacent "
                    "section utilisation"
                ),
                "uncertainty": "low confidence: two-station synthetic fixture with no live feed",
            },
            "section_utilisation": sections,
            "station_density": stations,
            "bottlenecks": self.bottlenecks(sections, stations),
        }

    def section_utilisation(self) -> list[dict[str, float | str]]:
        grouped: dict[str, list[tuple[float, float]]] = {}
        for snapshot in self.history.capacity_snapshots:
            grouped.setdefault(snapshot.section_id, []).append(
                (snapshot.observed_units, snapshot.capacity_units)
            )
        records: list[dict[str, float | str]] = []
        for section_id, values in sorted(grouped.items()):
            observed_units = sum(value[0] for value in values)
            capacity_units = sum(value[1] for value in values)
            records.append(
                {
                    "section_id": section_id,
                    "observed_units": round(observed_units, 3),
                    "capacity_units": round(capacity_units, 3),
                    "utilisation": round(observed_units / capacity_units, 6),
                }
            )
        return records

    def station_density(self) -> list[dict[str, float | str]]:
        stop_counts: dict[str, int] = {}
        delays: dict[str, list[float]] = {}
        for stop in self.history.stop_times:
            stop_counts[stop.station_code] = stop_counts.get(stop.station_code, 0) + 1
        for event in self.history.events:
            delays.setdefault(event.station_code, []).append(event.delay_minutes)
        section_values = self.section_utilisation()
        adjacent_utilisation: dict[str, list[float]] = {}
        for section in section_values:
            _, endpoints = str(section["section_id"]).split(":", 1)
            for code in endpoints.split("-"):
                adjacent_utilisation.setdefault(code, []).append(float(section["utilisation"]))
        max_stops = max(stop_counts.values())
        max_delay = max((max(values) for values in delays.values()), default=1.0) or 1.0
        records: list[dict[str, float | str]] = []
        for station_code in sorted(stop_counts):
            mean_delay = sum(delays.get(station_code, [0.0])) / len(delays.get(station_code, [0.0]))
            local_utilisation = sum(adjacent_utilisation[station_code]) / len(
                adjacent_utilisation[station_code]
            )
            score = (
                (stop_counts[station_code] / max_stops)
                + (mean_delay / max_delay)
                + local_utilisation
            ) / 3
            records.append(
                {
                    "station_code": station_code,
                    "scheduled_stop_count": stop_counts[station_code],
                    "mean_delay_minutes": round(mean_delay, 3),
                    "adjacent_utilisation": round(local_utilisation, 6),
                    "density_score": round(score, 6),
                }
            )
        return sorted(
            records,
            key=lambda record: (-float(record["density_score"]), str(record["station_code"])),
        )

    @staticmethod
    def bottlenecks(
        sections: list[dict[str, float | str]], stations: list[dict[str, float | str]]
    ) -> list[dict[str, float | str]]:
        results: list[dict[str, float | str]] = [
            {
                "kind": "section",
                "id": str(section["section_id"]),
                "score": float(section["utilisation"]),
                "reason": "highest declared capacity utilisation",
            }
            for section in sections
        ]
        results.extend(
            {
                "kind": "station",
                "id": str(station["station_code"]),
                "score": float(station["density_score"]),
                "reason": "highest fixture density score",
            }
            for station in stations
        )
        return sorted(results, key=lambda record: (-float(record["score"]), str(record["id"])))
