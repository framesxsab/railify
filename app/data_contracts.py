"""Versioned, provenance-first contracts for Railway network imports."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, Field, field_validator, model_validator


class DataClassification(StrEnum):
    OPEN = "open"
    PUBLIC_QUERY = "public-query"
    CONTROLLED = "controlled"
    DERIVED = "derived"


class Gauge(StrEnum):
    BROAD = "broad"
    METER = "meter"
    NARROW = "narrow"
    UNKNOWN = "unknown"


class Direction(StrEnum):
    BIDIRECTIONAL = "bidirectional"
    FORWARD = "forward"


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class Provenance(BaseModel):
    source_name: str = Field(min_length=1)
    source_url: AnyHttpUrl
    license: str = Field(min_length=1)
    retrieved_at: str = Field(min_length=1)
    confidence: str = Field(min_length=1)


class Dataset(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    name: str = Field(min_length=1)


class DatasetVersion(BaseModel):
    dataset: Dataset
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    classification: DataClassification
    synthetic: bool
    provenance: Provenance


class State(BaseModel):
    code: str = Field(pattern=r"^[A-Z]{2,3}$")
    name: str = Field(min_length=1)


class Zone(BaseModel):
    code: str = Field(pattern=r"^[A-Z]{2,6}$")
    name: str = Field(min_length=1)


class Geometry(BaseModel):
    type: Literal["LineString"] = "LineString"
    coordinates: list[tuple[float, float]] = Field(min_length=2)

    @field_validator("coordinates")
    @classmethod
    def validate_coordinates(
        cls, coordinates: list[tuple[float, float]]
    ) -> list[tuple[float, float]]:
        for longitude, latitude in coordinates:
            if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
                raise ValueError("geometry coordinates must be longitude, latitude pairs")
        return coordinates


class Station(BaseModel):
    id: str = Field(pattern=r"^station:[A-Z0-9]{2,8}$")
    code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    name: str = Field(min_length=1)
    state: State
    zone: Zone
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    provenance: Provenance

    @model_validator(mode="after")
    def id_matches_code(self) -> Station:
        if self.id != f"station:{self.code}":
            raise ValueError("station id must use its station code")
        return self


class Section(BaseModel):
    id: str = Field(pattern=r"^section:[A-Z0-9]{2,8}-[A-Z0-9]{2,8}$")
    from_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    to_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    gauge: Gauge
    direction: Direction
    distance_km: float = Field(gt=0)
    geometry: Geometry
    provenance: Provenance

    @model_validator(mode="after")
    def endpoints_are_distinct_and_match_id(self) -> Section:
        if self.from_code == self.to_code:
            raise ValueError("section endpoints must be distinct")
        if self.id != f"section:{self.from_code}-{self.to_code}":
            raise ValueError("section id must use ordered endpoint codes")
        return self


class ImportBundle(BaseModel):
    dataset: DatasetVersion
    stations: list[Station] = Field(min_length=2)
    sections: list[Section] = Field(min_length=1)


class RouteVariant(BaseModel):
    id: str = Field(pattern=r"^route:[a-z0-9-]{3,63}$")
    name: str = Field(min_length=1)


class Trip(BaseModel):
    id: str = Field(pattern=r"^trip:[a-z0-9-]{3,63}$")
    route_variant_id: str = Field(pattern=r"^route:[a-z0-9-]{3,63}$")


class ServiceDay(BaseModel):
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    trip_id: str = Field(pattern=r"^trip:[a-z0-9-]{3,63}$")


class StopTime(BaseModel):
    trip_id: str = Field(pattern=r"^trip:[a-z0-9-]{3,63}$")
    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    sequence: int = Field(ge=1)
    scheduled_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class HistoricalEvent(BaseModel):
    service_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    trip_id: str = Field(pattern=r"^trip:[a-z0-9-]{3,63}$")
    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    delay_minutes: float = Field(ge=0)


class CapacitySnapshot(BaseModel):
    service_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    section_id: str = Field(pattern=r"^section:[A-Z0-9]{2,8}-[A-Z0-9]{2,8}$")
    observed_units: float = Field(ge=0)
    capacity_units: float = Field(gt=0)


class OperationalHistory(BaseModel):
    """Small, versioned history fixture used before approved operational ingestion exists."""

    dataset: DatasetVersion
    route_variants: list[RouteVariant] = Field(min_length=1)
    trips: list[Trip] = Field(min_length=1)
    service_days: list[ServiceDay] = Field(min_length=1)
    stop_times: list[StopTime] = Field(min_length=2)
    events: list[HistoricalEvent] = Field(min_length=1)
    capacity_snapshots: list[CapacitySnapshot] = Field(min_length=1)

    @model_validator(mode="after")
    def references_are_declared(self) -> OperationalHistory:
        route_ids = {route.id for route in self.route_variants}
        trip_ids = {trip.id for trip in self.trips}
        if {trip.route_variant_id for trip in self.trips} - route_ids:
            raise ValueError("trip references an unknown route variant")
        for records, label in (
            (self.service_days, "service day"),
            (self.stop_times, "stop time"),
            (self.events, "event"),
        ):
            if {record.trip_id for record in records} - trip_ids:
                raise ValueError(f"{label} references an unknown trip")
        return self


class ForecastObservation(BaseModel):
    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    zone_code: str = Field(pattern=r"^[A-Z]{2,6}$")
    horizon_minutes: int = Field(gt=0, le=1_440)
    delay_minutes: float = Field(ge=0)


class ForecastEvaluationDataset(BaseModel):
    dataset: DatasetVersion
    train: list[ForecastObservation] = Field(min_length=2)
    holdout: list[ForecastObservation] = Field(min_length=1)


class ValidationIssue(BaseModel):
    severity: Severity
    code: str
    message: str
    record_id: str | None = None


class ValidationReport(BaseModel):
    dataset_id: str
    issues: list[ValidationIssue]

    @property
    def is_valid(self) -> bool:
        return not any(issue.severity is Severity.ERROR for issue in self.issues)


def validate_bundle(bundle: ImportBundle) -> ValidationReport:
    issues: list[ValidationIssue] = []
    station_codes = [station.code for station in bundle.stations]
    known_codes = set(station_codes)

    for code in sorted({code for code in station_codes if station_codes.count(code) > 1}):
        issues.append(
            ValidationIssue(
                severity=Severity.ERROR,
                code="duplicate_station_code",
                message=f"station code {code} appears more than once",
                record_id=f"station:{code}",
            )
        )

    section_ids = [section.id for section in bundle.sections]
    for section_id in sorted({item for item in section_ids if section_ids.count(item) > 1}):
        issues.append(
            ValidationIssue(
                severity=Severity.ERROR,
                code="duplicate_section_id",
                message=f"section {section_id} appears more than once",
                record_id=section_id,
            )
        )

    for section in bundle.sections:
        missing = sorted({section.from_code, section.to_code} - known_codes)
        if missing:
            issues.append(
                ValidationIssue(
                    severity=Severity.ERROR,
                    code="unknown_section_endpoint",
                    message=f"section references unknown station code(s): {', '.join(missing)}",
                    record_id=section.id,
                )
            )
        if section.gauge is Gauge.UNKNOWN:
            issues.append(
                ValidationIssue(
                    severity=Severity.WARNING,
                    code="unknown_section_gauge",
                    message="section gauge requires source review",
                    record_id=section.id,
                )
            )

    return ValidationReport(dataset_id=bundle.dataset.dataset.id, issues=issues)


@dataclass
class ImportOutcome:
    status: str
    content_hash: str
    report: ValidationReport


@dataclass
class ImportRegistry:
    """In-memory Phase 1 registry; database persistence starts after schema stabilises."""

    accepted_hashes: set[str] = field(default_factory=set)
    quarantined: dict[str, ValidationReport] = field(default_factory=dict)

    def import_bundle(self, bundle: ImportBundle) -> ImportOutcome:
        content_hash = bundle_content_hash(bundle)
        report = validate_bundle(bundle)
        if not report.is_valid:
            self.quarantined[content_hash] = report
            return ImportOutcome("quarantined", content_hash, report)
        if content_hash in self.accepted_hashes:
            return ImportOutcome("already_imported", content_hash, report)
        self.accepted_hashes.add(content_hash)
        return ImportOutcome("imported", content_hash, report)


def bundle_content_hash(bundle: ImportBundle) -> str:
    payload = json.dumps(bundle.model_dump(mode="json", exclude_none=True), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def load_bundle(path: Path) -> ImportBundle:
    return ImportBundle.model_validate(json.loads(path.read_text(encoding="utf-8")))


def load_operational_history(path: Path) -> OperationalHistory:
    return OperationalHistory.model_validate(json.loads(path.read_text(encoding="utf-8")))


def load_forecast_evaluation(path: Path) -> ForecastEvaluationDataset:
    return ForecastEvaluationDataset.model_validate(json.loads(path.read_text(encoding="utf-8")))
