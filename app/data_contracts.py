"""Versioned, provenance-first contracts for Railway network imports."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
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


class ForecastFeatureSnapshot(BaseModel):
    observed_at: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}T([01]\d|2[0-3]):00:00Z$"
    )
    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    section_id: str = Field(pattern=r"^section:[A-Z0-9]{2,8}-[A-Z0-9]{2,8}$")
    zone_code: str = Field(pattern=r"^[A-Z]{2,6}$")
    horizon_minutes: int = Field(gt=0, le=1_440)
    scheduled_stops_lookback: int = Field(ge=0)
    recent_mean_delay_minutes: float = Field(ge=0)
    adjacent_utilisation: float = Field(ge=0, le=2)
    delay_minutes: float = Field(ge=0)

    def timestamp(self) -> datetime:
        return datetime.fromisoformat(self.observed_at.replace("Z", "+00:00")).astimezone(
            UTC
        )


class ForecastFeatureDataset(BaseModel):
    dataset: DatasetVersion
    train: list[ForecastFeatureSnapshot] = Field(min_length=8)
    holdout: list[ForecastFeatureSnapshot] = Field(min_length=2)

    @model_validator(mode="after")
    def split_is_time_ordered(self) -> ForecastFeatureDataset:
        if max(item.timestamp() for item in self.train) >= min(
            item.timestamp() for item in self.holdout
        ):
            raise ValueError("forecast holdout must start after every training snapshot")
        return self


class ForecastPrediction(BaseModel):
    observed_at: str
    station_code: str
    section_id: str
    horizon_minutes: int
    historical_median: float = Field(ge=0)
    rolling_mean: float = Field(ge=0)
    gradient_boosting: float = Field(ge=0)


class ForecastModelRecord(BaseModel):
    model_id: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{2,63}$")
    algorithm: Literal["historical_median", "rolling_mean", "gradient_boosting"]
    status: Literal["baseline", "evaluated", "eligible", "active", "retired"]
    training_data_checksum: str = Field(pattern=r"^[a-f0-9]{64}$")
    parameters: dict[str, str | int | float | bool]
    model_card_path: str = Field(pattern=r"^docs/[A-Za-z0-9_./-]+\.md$")


class ForecastModelRegistry(BaseModel):
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    dataset_id: str
    active_model_id: str | None = None
    previous_model_id: str | None = None
    approval_reference: str | None = None
    models: list[ForecastModelRecord] = Field(min_length=3)

    @model_validator(mode="after")
    def references_declared_models(self) -> ForecastModelRegistry:
        model_ids = [model.model_id for model in self.models]
        if len(model_ids) != len(set(model_ids)):
            raise ValueError("forecast registry model IDs must be unique")
        for reference in (self.active_model_id, self.previous_model_id):
            if reference is not None and reference not in model_ids:
                raise ValueError("forecast registry references an unknown model")
        if self.active_model_id is not None and not self.approval_reference:
            raise ValueError("an active forecast model requires approval_reference")
        active_ids = [
            model.model_id for model in self.models if model.status == "active"
        ]
        if active_ids != ([self.active_model_id] if self.active_model_id else []):
            raise ValueError("forecast registry active status must match active_model_id")
        return self


class ForecastEvaluationDataset(ForecastFeatureDataset):
    predictions: list[ForecastPrediction]
    registry: ForecastModelRegistry

    @model_validator(mode="after")
    def predictions_and_registry_match_dataset(self) -> ForecastEvaluationDataset:
        holdout_keys = {
            (
                item.observed_at,
                item.station_code,
                item.section_id,
                item.horizon_minutes,
            )
            for item in self.holdout
        }
        prediction_keys = {
            (
                item.observed_at,
                item.station_code,
                item.section_id,
                item.horizon_minutes,
            )
            for item in self.predictions
        }
        if prediction_keys != holdout_keys or len(self.predictions) != len(holdout_keys):
            raise ValueError("forecast predictions must cover every holdout snapshot once")
        if self.registry.dataset_id != self.dataset.dataset.id:
            raise ValueError("forecast registry dataset ID must match the evaluation")
        if self.dataset.synthetic and self.registry.active_model_id is not None:
            raise ValueError("synthetic forecast data cannot have an active model")
        return self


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
    station_counts = Counter(station.code for station in bundle.stations)
    known_codes = set(station_counts)

    for code in sorted(code for code, count in station_counts.items() if count > 1):
        issues.append(
            ValidationIssue(
                severity=Severity.ERROR,
                code="duplicate_station_code",
                message=f"station code {code} appears more than once",
                record_id=f"station:{code}",
            )
        )

    section_counts = Counter(section.id for section in bundle.sections)
    for section_id in sorted(
        item for item, count in section_counts.items() if count > 1
    ):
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


def load_forecast_features(path: Path) -> ForecastFeatureDataset:
    return ForecastFeatureDataset.model_validate(json.loads(path.read_text(encoding="utf-8")))
