"""Immutable, bounded Phase 8 scenario estimates over declared fixture snapshots."""

from __future__ import annotations

import hashlib
import json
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
        self, section_utilisation: list[dict[str, float | str]], station_codes: set[str]
    ) -> None:
        self.section_utilisation = section_utilisation
        self.station_codes = station_codes

    def run(self, request: ScenarioRequest) -> dict[str, object]:
        sections = {
            str(record["section_id"]): {
                "observed_units": float(record["observed_units"]),
                "capacity_units": float(record["capacity_units"]),
            }
            for record in self.section_utilisation
        }
        baseline = self._summary(sections, added_links=0)
        added_links = 0
        for action in request.actions:
            if isinstance(action, NewLinkAction):
                if {action.from_code, action.to_code} - self.station_codes:
                    raise ValueError("new link endpoints must exist in the declared graph")
                section_id = f"section:{action.from_code}-{action.to_code}"
                if section_id in sections:
                    raise ValueError("new link already exists in the declared graph")
                added_links += 1
            else:
                if action.section_id not in sections:
                    raise ValueError("scenario section is not in the declared history fixture")
                section = sections[action.section_id]
                if isinstance(action, NewTrainAction):
                    section["observed_units"] += action.additional_units
                else:
                    section["capacity_units"] *= 1 - action.capacity_reduction_fraction
        estimate = self._summary(sections, added_links=added_links)
        payload = request.model_dump(mode="json")
        return {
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
            },
            "limitation": (
                "Fixture-only estimate. Scenario inputs never mutate graph or history "
                "source data and "
                "do not model timetables, safety, dispatch, or operational feasibility."
            ),
        }

    @staticmethod
    def _summary(
        sections: dict[str, dict[str, float]], added_links: int
    ) -> dict[str, float | int | str]:
        utilisation = {
            section_id: values["observed_units"] / values["capacity_units"]
            for section_id, values in sections.items()
        }
        bottleneck = max(utilisation, key=lambda section_id: (utilisation[section_id], section_id))
        return {
            "max_utilisation": round(utilisation[bottleneck], 6),
            "bottleneck_section_id": bottleneck,
            "directed_link_count": len(sections) * 2 + added_links * 2,
        }
