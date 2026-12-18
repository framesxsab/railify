"""Versioned Phase 2/3 domain contracts for schedules, live runs, priors, and crowd sightings."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.data_contracts import Provenance

TrainCategory = Literal[
    "vande_bharat",
    "amrit_bharat",
    "rajdhani",
    "shatabdi",
    "duronto",
    "garib_rath",
    "superfast",
    "express",
    "mail",
    "memu",
    "passenger",
    "heritage",
    "freight_other",
]

ConfidenceTier = Literal[
    "crowd_spotted",
    "live_anchored",
    "delay_adjusted",
    "historical_estimated",
    "schedule_estimated",
]

PriorTier = Literal[
    "train_section_hour",
    "category_section_hour",
    "corridor_section_hour",
]

RunStatus = Literal["scheduled", "running", "completed", "cancelled", "diverted"]
EventType = Literal["arr", "dep", "pass"]
DataProvenance = Literal["real_timetable", "synthetic_scale_fixture", "mixed"]
SweeperState = Literal["disabled", "healthy", "degraded_circuit_open"]


class TrainTemplate(BaseModel):
    train_number: str = Field(pattern=r"^\d{5}$")
    name: str = Field(min_length=1)
    category: TrainCategory
    rake_type: str = Field(min_length=1)
    livery: str = Field(min_length=1)
    run_days_bitmask: int = Field(ge=1, le=127)
    origin_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    destination_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    corridor_3d_ready: bool = False
    valid_from: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    valid_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    data_provenance: DataProvenance = "real_timetable"
    provenance: Provenance


class TrainTemplateStop(BaseModel):
    train_number: str = Field(pattern=r"^\d{5}$")
    seq: int = Field(ge=1)
    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    is_halt: bool = True
    arr_offset_min: int | None = Field(default=None, ge=0)
    dep_offset_min: int | None = Field(default=None, ge=0)
    min_halt_min: int = Field(default=2, ge=0)
    dist_km: float = Field(ge=0)

    @model_validator(mode="after")
    def monotonic_times(self) -> TrainTemplateStop:
        if self.arr_offset_min is None and self.dep_offset_min is None:
            raise ValueError("stop must define at least arrival or departure offset")
        if (
            self.arr_offset_min is not None
            and self.dep_offset_min is not None
            and self.dep_offset_min < self.arr_offset_min
        ):
            raise ValueError("dep_offset_min cannot precede arr_offset_min")
        return self


class TrainRouteLeg(BaseModel):
    train_number: str = Field(pattern=r"^\d{5}$")
    from_seq: int = Field(ge=1)
    to_seq: int = Field(ge=2)
    from_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    to_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    section_ids: list[str] = Field(min_length=1)
    start_cum_km: float = Field(ge=0)
    end_cum_km: float = Field(gt=0)
    coordinates: list[tuple[float, float]] = Field(min_length=2)
    vertex_cum_km: list[float] = Field(min_length=2)
    graph_checksum: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def aligned_vertices(self) -> TrainRouteLeg:
        if len(self.coordinates) != len(self.vertex_cum_km):
            raise ValueError("vertex_cum_km must align 1:1 with coordinates")
        if self.end_cum_km <= self.start_cum_km:
            raise ValueError("end_cum_km must exceed start_cum_km")
        return self


class PositionBasis(BaseModel):
    last_station: str
    event_age_min: float = Field(ge=0)
    delay_min: int
    source: str
    prior_tier: PriorTier | None = None
    prior_sample_count: int | None = None
    prior_p50_delay_min: float | None = None
    prior_p90_delay_min: float | None = None


class TrainRunInstance(BaseModel):
    train_number: str = Field(pattern=r"^\d{5}$")
    start_date_ist: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    status: RunStatus
    last_station_code: str | None = None
    last_event_at: str | None = None
    delay_min: int = 0
    confidence_tier: ConfidenceTier = "schedule_estimated"
    uncertainty_km: float = Field(default=5.0, ge=0)
    position_basis: PositionBasis | None = None
    source: str = "schedule_baseline"
    updated_at: str


class RunEvent(BaseModel):
    id: str = Field(min_length=1)
    train_number: str = Field(pattern=r"^\d{5}$")
    start_date_ist: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    station_code: str = Field(pattern=r"^[A-Z0-9]{2,8}$")
    event_type: EventType
    observed_at: str
    delay_min: int
    source: str = Field(min_length=1)
    confidence: str = Field(min_length=1)

    def observed_dt(self) -> datetime:
        return datetime.fromisoformat(self.observed_at)


class CrowdSighting(BaseModel):
    id: str = Field(min_length=1)
    train_number: str = Field(pattern=r"^\d{5}$")
    start_date_ist: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    distance_to_track_m: float = Field(ge=0.0)
    along_track_km: float = Field(ge=0.0)
    implied_delay_min: int
    observed_at: str
    device_hash: str = Field(min_length=1)
    accepted: bool
    quarantine_reason: str | None = None

    def observed_dt(self) -> datetime:
        return datetime.fromisoformat(self.observed_at)


class ActiveTrainDescriptor(BaseModel):
    run_id: str
    train_number: str
    start_date_ist: str
    name: str
    category: TrainCategory
    livery: str
    leg_seq: int
    from_code: str
    to_code: str
    section_id: str
    section_ids: list[str]
    progress: float = Field(ge=0.0, le=1.0)
    latitude: float
    longitude: float
    speed_kmh: float = Field(ge=0.0)
    heading_deg: float = Field(ge=0.0, le=360.0)
    confidence_tier: ConfidenceTier
    uncertainty_km: float = Field(ge=0.0)
    delay_min: int
    position_basis: PositionBasis
    leg_coords: list[tuple[float, float]] = Field(default_factory=list)
    t0_iso: str
    t1_iso: str
    corridor_3d_ready: bool = False
    corridor_ripple: Literal["none", "low", "moderate", "high"] = "none"


class CompactActiveTrainDescriptor(BaseModel):
    """Lightweight wire descriptor for /api/radar/active (~290 B/train before gzip)."""

    run_id: str
    train_number: str
    start_date_ist: str
    category: TrainCategory
    livery: str
    section_id: str
    progress: float = Field(ge=0.0, le=1.0)
    lat: float
    lon: float
    speed_kmh: float = Field(ge=0.0)
    heading_deg: float = Field(ge=0.0, le=360.0)
    delay_min: int
    confidence_tier: ConfidenceTier
    uncertainty_km: float = Field(ge=0.0)
    corridor_3d_ready: bool = False
    corridor_ripple: Literal["none", "low", "moderate", "high"] = "none"


class NationalBottleneck(BaseModel):
    section_id: str
    label: str
    active_train_count: int = Field(ge=0)
    mean_delay_min: float
    ripple_risk: Literal["none", "low", "moderate", "high"]
    ripple_affected_count: int = Field(ge=0)
    center_lat: float
    center_lon: float
    bbox: tuple[float, float, float, float]


class NationalPulseResponse(BaseModel):
    query_time_ist: str
    active_trains: int = Field(ge=0)
    on_time_pct: float = Field(ge=0.0, le=100.0)
    mean_delay_min: float
    data_provenance: DataProvenance
    top_bottlenecks: list[NationalBottleneck]
    sweeper_state: SweeperState = "disabled"
    last_sweep_age_sec: float | None = None
    live_anchored_count: int = Field(default=0, ge=0)


class UpcomingStopETA(BaseModel):
    seq: int
    station_code: str
    is_halt: bool
    scheduled_arr_iso: str | None
    estimated_arr_iso: str | None
    estimated_dep_iso: str | None
    projected_delay_min: int


class TrainPositionDetail(BaseModel):
    position: ActiveTrainDescriptor
    upcoming_stops: list[UpcomingStopETA]


class SectionLiveState(BaseModel):
    section_id: str
    window_start: str
    active_train_count: int = Field(ge=0)
    mean_delay_delta_min: float
    p90_delay_min: float
    congestion_level: Literal["low", "moderate", "high"]
    updated_at: str
    ripple_risk: Literal["none", "low", "moderate", "high"] = "none"
    ripple_affected_count: int = 0


class RadarScheduleBundle(BaseModel):
    dataset_id: str
    dataset_version: str
    graph_checksum: str = Field(pattern=r"^[a-f0-9]{64}$")
    reference_time_ist: str
    data_provenance: DataProvenance = "real_timetable"
    templates: list[TrainTemplate]
    stops: list[TrainTemplateStop]
    route_legs: list[TrainRouteLeg]
    run_instances: list[TrainRunInstance]
    run_events: list[RunEvent]
    historical_events: list[RunEvent] = Field(default_factory=list)


def load_radar_schedule_bundle(path: Path) -> RadarScheduleBundle:
    return RadarScheduleBundle.model_validate(json.loads(path.read_text(encoding="utf-8")))
