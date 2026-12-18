"""Causal as-of deterministic train position, dwell compression, and section state engine."""

from __future__ import annotations

import math
import threading
import time
from bisect import bisect_right
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal, cast

from app.delay_priors import DelayPrior, DelayPriorEngine, hour_bucket_ist
from app.geometry import bboxes_intersect, line_bbox
from app.radar_contracts import (
    ActiveTrainDescriptor,
    CompactActiveTrainDescriptor,
    ConfidenceTier,
    CrowdSighting,
    DataProvenance,
    EventType,
    NationalBottleneck,
    NationalPulseResponse,
    PositionBasis,
    RadarScheduleBundle,
    RunEvent,
    RunStatus,
    SectionLiveState,
    TrainCategory,
    TrainPositionDetail,
    TrainRouteLeg,
    TrainRunInstance,
    TrainTemplate,
    TrainTemplateStop,
    UpcomingStopETA,
)

if TYPE_CHECKING:
    from app.ripple import SectionRippleReport

IST = timezone(timedelta(hours=5, minutes=30))

UNCERTAINTY_CONSTANTS: dict[ConfidenceTier, tuple[float, float, float]] = {
    "crowd_spotted": (0.2, 0.04, 0.01),
    "live_anchored": (0.3, 0.05, 0.02),
    "delay_adjusted": (1.0, 0.15, 0.04),
    "historical_estimated": (3.0, 0.25, 0.06),
    "schedule_estimated": (5.0, 0.40, 0.08),
}

CROWD_SIGHTING_TTL_MIN = 10.0
CROWD_CORROBORATION_WINDOW_MIN = 5.0
CROWD_SINGLE_BASE_KM = 0.5
CROWD_CORROBORATED_BASE_KM = 0.2
PRIOR_SPREAD_KM_PER_MIN = 0.5
LEG_CACHE_MAX = 512
TRAIN_LEGS_CACHE_MAX = 128
TRAIN_LEG_SPANS_CACHE_MAX = 1024


@dataclass(slots=True, frozen=True)
class SlotsTemplate:
    train_number: str
    name: str
    category: TrainCategory
    rake_type: str
    livery: str
    run_days_bitmask: int
    origin_code: str
    destination_code: str
    corridor_3d_ready: bool
    valid_from: str
    valid_to: str | None
    data_provenance: DataProvenance


@dataclass(slots=True, frozen=True)
class SlotsStop:
    train_number: str
    seq: int
    station_code: str
    is_halt: bool
    arr_offset_min: int | None
    dep_offset_min: int | None
    min_halt_min: int
    dist_km: float


@dataclass(slots=True, frozen=True)
class SlotsRunInstance:
    train_number: str
    start_date_ist: str
    status: RunStatus
    last_station_code: str | None
    last_event_at: str | None
    delay_min: int
    confidence_tier: ConfidenceTier
    uncertainty_km: float
    source: str
    updated_at: str

    def to_model(self) -> TrainRunInstance:
        return TrainRunInstance(
            train_number=self.train_number,
            start_date_ist=self.start_date_ist,
            status=self.status,
            last_station_code=self.last_station_code,
            last_event_at=self.last_event_at,
            delay_min=self.delay_min,
            confidence_tier=self.confidence_tier,
            uncertainty_km=self.uncertainty_km,
            source=self.source,
            updated_at=self.updated_at,
        )


@dataclass(slots=True, frozen=True)
class SlotsRunEvent:
    id: str
    train_number: str
    start_date_ist: str
    station_code: str
    event_type: EventType
    observed_at: str
    delay_min: int
    source: str
    confidence: str

    def observed_dt(self) -> datetime:
        return datetime.fromisoformat(self.observed_at)


@dataclass(slots=True, frozen=True)
class SlotsLegSpan:
    """Lightweight __slots__ leg span without geometry coordinates for Trackside Radar."""

    from_seq: int
    to_seq: int
    from_code: str
    section_ids: tuple[str, ...] | list[str]
    start_cum_km: float
    end_cum_km: float


TemplateRecord = TrainTemplate | SlotsTemplate
StopRecord = TrainTemplateStop | SlotsStop
RunRecord = TrainRunInstance | SlotsRunInstance
EventRecord = RunEvent | SlotsRunEvent
LegBatchLoader = Callable[
    [Sequence[tuple[str, int, int]]],
    dict[tuple[str, int, int], TrainRouteLeg],
]
TrainLegsLoader = Callable[[str], dict[tuple[int, int], TrainRouteLeg]]
TrainLegSpansLoader = Callable[[str], dict[tuple[int, int], SlotsLegSpan]]


def _bearing_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1 = math.radians(a[0]), math.radians(a[1])
    lon2, lat2 = math.radians(b[0]), math.radians(b[1])
    dlon = lon2 - lon1
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    if x == 0.0 and y == 0.0:
        return 0.0
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def _scurve_progress(
    u: float,
    *,
    accel_start: bool,
    decel_end: bool,
    ramp: float = 0.1,
) -> tuple[float, float]:
    """Map linear leg time fraction u in [0, 1] to (position_fraction, speed_multiplier)."""

    u = max(0.0, min(1.0, u))
    if not accel_start and not decel_end:
        return u, 1.0
    if accel_start and decel_end:
        area = 1.0 - ramp
        if u <= ramp:
            return (0.5 * u * u / ramp) / area, (u / ramp) / area
        if u <= 1.0 - ramp:
            return (0.5 * ramp + (u - ramp)) / area, 1.0 / area
        rem = 1.0 - u
        return 1.0 - (0.5 * rem * rem / ramp) / area, (rem / ramp) / area
    area = 1.0 - 0.5 * ramp
    if accel_start:
        if u <= ramp:
            return (0.5 * u * u / ramp) / area, (u / ramp) / area
        return (0.5 * ramp + (u - ramp)) / area, 1.0 / area
    # decel_end only
    if u <= 1.0 - ramp:
        return u / area, 1.0 / area
    rem = 1.0 - u
    return 1.0 - (0.5 * rem * rem / ramp) / area, (rem / ramp) / area


def _inverse_scurve_progress(
    target_progress: float,
    *,
    accel_start: bool,
    decel_end: bool,
    ramp: float = 0.1,
) -> float:
    """Invert _scurve_progress monotonically via binary search to return linear u in [0, 1]."""

    p = max(0.0, min(1.0, target_progress))
    if not accel_start and not decel_end:
        return p
    lo = 0.0
    hi = 1.0
    for _ in range(32):
        mid = 0.5 * (lo + hi)
        val, _ = _scurve_progress(mid, accel_start=accel_start, decel_end=decel_end, ramp=ramp)
        if val < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _interpolate_along_leg(
    leg: TrainRouteLeg,
    progress: float,
) -> tuple[float, float, float, float]:
    """Return (longitude, latitude, heading_deg, along_km) along a precomputed leg."""

    p = max(0.0, min(1.0, progress))
    cum = leg.vertex_cum_km
    coords = leg.coordinates
    target_km = leg.start_cum_km + p * (leg.end_cum_km - leg.start_cum_km)

    if target_km <= cum[0]:
        return coords[0][0], coords[0][1], _bearing_deg(coords[0], coords[1]), cum[0]
    if target_km >= cum[-1]:
        return coords[-1][0], coords[-1][1], _bearing_deg(coords[-2], coords[-1]), cum[-1]

    idx = max(0, min(len(coords) - 2, bisect_right(cum, target_km) - 1))
    seg_start = cum[idx]
    seg_end = cum[idx + 1]
    frac = 0.0 if seg_end <= seg_start else (target_km - seg_start) / (seg_end - seg_start)
    lon = coords[idx][0] + frac * (coords[idx + 1][0] - coords[idx][0])
    lat = coords[idx][1] + frac * (coords[idx + 1][1] - coords[idx][1])
    heading = _bearing_deg(coords[idx], coords[idx + 1])
    return lon, lat, heading, target_km


def _project_stop_times(
    stops: Sequence[StopRecord],
    anchor_station: str,
    initial_delay_min: int,
) -> list[tuple[float | None, float | None, int]]:
    """Compute (projected_arr_offset, projected_dep_offset, delay_at_dep) with dwell compression."""

    anchor_idx = 0
    for idx, stop in enumerate(stops):
        if stop.station_code == anchor_station:
            anchor_idx = idx
            break

    running_delay = initial_delay_min
    projected: list[tuple[float | None, float | None, int]] = []
    for idx, stop in enumerate(stops):
        if idx < anchor_idx:
            arr_off = (
                float(stop.arr_offset_min + initial_delay_min)
                if stop.arr_offset_min is not None
                else None
            )
            dep_off = (
                float(stop.dep_offset_min + initial_delay_min)
                if stop.dep_offset_min is not None
                else None
            )
            projected.append((arr_off, dep_off, initial_delay_min))
            continue

        arr_off = (
            float(stop.arr_offset_min + running_delay)
            if stop.arr_offset_min is not None
            else None
        )
        if (
            stop.is_halt
            and stop.arr_offset_min is not None
            and stop.dep_offset_min is not None
            and running_delay > 0
        ):
            scheduled_halt = stop.dep_offset_min - stop.arr_offset_min
            absorbable = max(0, scheduled_halt - stop.min_halt_min)
            running_delay = max(0, running_delay - min(running_delay, absorbable))
        dep_off = (
            float(stop.dep_offset_min + running_delay)
            if stop.dep_offset_min is not None
            else None
        )
        projected.append((arr_off, dep_off, running_delay))
    return projected


def _locate_active_leg(
    projected: list[tuple[float | None, float | None, int]],
    query_offset_min: float,
) -> tuple[int, bool, float, float, float] | None:
    """Return (active_leg_idx, is_halted, linear_u, leg_t0_min, leg_t1_min) or None."""

    for idx in range(len(projected) - 1):
        arr_i, dep_i, _ = projected[idx]
        arr_next, _, _ = projected[idx + 1]
        if arr_i is not None and dep_i is not None and arr_i <= query_offset_min < dep_i:
            return idx, True, 0.0, arr_i, dep_i
        if dep_i is not None and arr_next is not None and dep_i <= query_offset_min <= arr_next:
            dur = max(arr_next - dep_i, 1e-6)
            linear_u = (query_offset_min - dep_i) / dur
            return idx, False, linear_u, dep_i, arr_next
    return None


def _current_section_for_leg(
    stops: Sequence[StopRecord],
    leg_geoms: Mapping[tuple[int, int], TrainRouteLeg],
    leg_idx: int,
    is_halted: bool,
    linear_u: float,
) -> str | None:
    from_stop = stops[leg_idx]
    to_stop = stops[leg_idx + 1]
    leg_geom = leg_geoms.get((from_stop.seq, to_stop.seq))
    if leg_geom is None:
        return None
    if is_halted:
        progress = 0.0
    else:
        progress, _ = _scurve_progress(
            linear_u, accel_start=from_stop.is_halt, decel_end=to_stop.is_halt
        )
    sec_idx = min(
        len(leg_geom.section_ids) - 1,
        max(0, int(progress * len(leg_geom.section_ids))),
    )
    return leg_geom.section_ids[sec_idx]


def position_at(
    template: TemplateRecord,
    stops: Sequence[StopRecord],
    leg_geoms: Mapping[tuple[int, int], TrainRouteLeg],
    run_instance: RunRecord,
    run_events: Sequence[EventRecord],
    query_ts_ist: datetime,
    *,
    delay_priors: DelayPriorEngine | None = None,
    crowd_sightings: Sequence[CrowdSighting] | None = None,
    include_leg_coords: bool = True,
    include_upcoming_stops: bool = True,
) -> TrainPositionDetail | None:
    """Compute causal as-of train position and upcoming stop ETAs at query_ts_ist."""

    if run_instance.status == "cancelled" or len(stops) < 2:
        return None

    query_ist = query_ts_ist.astimezone(IST)
    start_day_ist = datetime.fromisoformat(f"{run_instance.start_date_ist}T00:00:00+05:30")
    query_offset_min = (query_ist - start_day_ist).total_seconds() / 60.0

    # Strict as-of causal filtering: never leak events observed after query_ts_ist
    valid_events = [
        ev
        for ev in run_events
        if ev.train_number == run_instance.train_number
        and ev.start_date_ist == run_instance.start_date_ist
        and ev.observed_dt().astimezone(IST) <= query_ist
    ]
    valid_events.sort(key=lambda ev: ev.observed_dt().astimezone(IST))
    last_ev = valid_events[-1] if valid_events else None
    last_ev_dt = last_ev.observed_dt().astimezone(IST) if last_ev is not None else None

    # Strict as-of accepted crowd sightings within 10-minute TTL
    active_sightings: list[tuple[CrowdSighting, datetime]] = []
    if crowd_sightings:
        for sighting in crowd_sightings:
            if (
                not sighting.accepted
                or sighting.train_number != run_instance.train_number
                or sighting.start_date_ist != run_instance.start_date_ist
            ):
                continue
            s_dt = sighting.observed_dt().astimezone(IST)
            if s_dt <= query_ist:
                age = (query_ist - s_dt).total_seconds() / 60.0
                if age <= CROWD_SIGHTING_TTL_MIN:
                    active_sightings.append((sighting, s_dt))
        active_sightings.sort(key=lambda item: item[1])

    latest_sighting_pair = active_sightings[-1] if active_sightings else None

    anchor_cum_km: float | None = None
    crowd_base_km: float | None = None
    matched_prior: DelayPrior | None = None
    confidence_tier: ConfidenceTier

    if latest_sighting_pair is not None and (
        last_ev_dt is None or latest_sighting_pair[1] >= last_ev_dt
    ):
        latest_s, latest_s_dt = latest_sighting_pair
        distinct_devices = {
            s.device_hash
            for s, s_dt in active_sightings
            if (latest_s_dt - s_dt).total_seconds() <= CROWD_CORROBORATION_WINDOW_MIN * 60.0
        }
        crowd_base_km = (
            CROWD_CORROBORATED_BASE_KM if len(distinct_devices) >= 2 else CROWD_SINGLE_BASE_KM
        )
        delay_min = latest_s.implied_delay_min
        event_age_min = max(0.0, (query_ist - latest_s_dt).total_seconds() / 60.0)
        # Pick closest stop before or at sighting along_track_km as basis station
        anchor_stop = stops[0]
        for st in stops:
            if st.dist_km <= latest_s.along_track_km + 0.5:
                anchor_stop = st
        last_station = anchor_stop.station_code
        anchor_cum_km = latest_s.along_track_km
        source = (
            "crowd_sighting_corroborated"
            if len(distinct_devices) >= 2
            else "crowd_sighting_single"
        )
        confidence_tier = "crowd_spotted"
    elif last_ev is not None:
        assert last_ev_dt is not None
        event_age_min = max(0.0, (query_ist - last_ev_dt).total_seconds() / 60.0)
        if last_ev.source == "crowd_sighting" and event_age_min <= CROWD_SIGHTING_TTL_MIN:
            delay_min = last_ev.delay_min
            last_station = last_ev.station_code
            source = last_ev.source
            confidence_tier = "crowd_spotted"
        elif event_age_min <= 15.0:
            delay_min = last_ev.delay_min
            last_station = last_ev.station_code
            source = last_ev.source
            confidence_tier = "live_anchored"
        elif event_age_min <= 90.0:
            delay_min = last_ev.delay_min
            last_station = last_ev.station_code
            source = last_ev.source
            confidence_tier = "delay_adjusted"
        else:
            # Event older than 90m: try hierarchical historical prior before stale fallback
            delay_min = last_ev.delay_min
            last_station = last_ev.station_code
            source = last_ev.source
            confidence_tier = "historical_estimated"
            if delay_priors is not None:
                probe_proj = _project_stop_times(stops, last_station, delay_min)
                probe_loc = _locate_active_leg(probe_proj, query_offset_min)
                if probe_loc is not None:
                    sec_id = _current_section_for_leg(
                        stops, leg_geoms, probe_loc[0], probe_loc[1], probe_loc[2]
                    )
                    if sec_id is not None:
                        matched_prior = delay_priors.lookup(
                            template.train_number,
                            template.category,
                            sec_id,
                            hour_bucket_ist(query_ist),
                        )
                        if matched_prior is not None:
                            delay_min = round(matched_prior.p50_delay_min)
                            source = f"historical_prior:{matched_prior.prior_tier}"
    else:
        first_dep = stops[0].dep_offset_min or stops[0].arr_offset_min or 0
        event_age_min = max(0.0, query_offset_min - first_dep)
        last_station = template.origin_code
        delay_min = 0
        source = "schedule_baseline"
        confidence_tier = "schedule_estimated"
        if delay_priors is not None:
            probe_proj = _project_stop_times(stops, last_station, 0)
            probe_loc = _locate_active_leg(probe_proj, query_offset_min)
            if probe_loc is not None:
                sec_id = _current_section_for_leg(
                    stops, leg_geoms, probe_loc[0], probe_loc[1], probe_loc[2]
                )
                if sec_id is not None:
                    matched_prior = delay_priors.lookup(
                        template.train_number,
                        template.category,
                        sec_id,
                        hour_bucket_ist(query_ist),
                    )
                    if matched_prior is not None:
                        delay_min = round(matched_prior.p50_delay_min)
                        source = f"historical_prior:{matched_prior.prior_tier}"
                        confidence_tier = "historical_estimated"

    projected = _project_stop_times(stops, last_station, delay_min)
    first_start = projected[0][1] if projected[0][1] is not None else projected[0][0]
    last_end = projected[-1][0] if projected[-1][0] is not None else projected[-1][1]
    if first_start is None or last_end is None:
        return None
    if query_offset_min < first_start or query_offset_min > last_end:
        return None

    if anchor_cum_km is None:
        anchor_cum_km = 0.0
        for st in stops:
            if st.station_code == last_station:
                anchor_cum_km = st.dist_km
                break

    located = _locate_active_leg(projected, query_offset_min)
    if located is None:
        return None
    active_leg_idx, is_halted, linear_u, leg_t0_min, leg_t1_min = located

    from_stop = stops[active_leg_idx]
    to_stop = stops[active_leg_idx + 1]
    leg_geom = leg_geoms.get((from_stop.seq, to_stop.seq))
    if leg_geom is None:
        return None

    if is_halted:
        progress, speed_mult = 0.0, 0.0
    else:
        progress, speed_mult = _scurve_progress(
            linear_u, accel_start=from_stop.is_halt, decel_end=to_stop.is_halt
        )

    lon, lat, heading_deg, along_km = _interpolate_along_leg(leg_geom, progress)
    leg_len_km = max(0.1, leg_geom.end_cum_km - leg_geom.start_cum_km)
    leg_duration_hr = max((leg_t1_min - leg_t0_min) / 60.0, 1e-4)
    speed_kmh = 0.0 if is_halted else round((leg_len_km / leg_duration_hr) * speed_mult, 1)

    sec_idx = min(
        len(leg_geom.section_ids) - 1,
        max(0, int(progress * len(leg_geom.section_ids))),
    )
    current_section_id = leg_geom.section_ids[sec_idx]

    base_km, k_min, d_km = UNCERTAINTY_CONSTANTS[confidence_tier]
    if crowd_base_km is not None:
        base_km = crowd_base_km
    dist_since_anchor = max(0.0, along_km - anchor_cum_km)
    raw_unc = base_km + event_age_min * k_min + dist_since_anchor * d_km
    if matched_prior is not None:
        spread_min = max(0.0, matched_prior.p90_delay_min - matched_prior.p50_delay_min)
        raw_unc += spread_min * PRIOR_SPREAD_KM_PER_MIN
    uncertainty_km = round(min(leg_len_km, max(0.05, raw_unc)), 3)

    t0_iso = (start_day_ist + timedelta(minutes=leg_t0_min)).isoformat()
    t1_iso = (start_day_ist + timedelta(minutes=leg_t1_min)).isoformat()

    descriptor = ActiveTrainDescriptor(
        run_id=f"{template.train_number}:{run_instance.start_date_ist}",
        train_number=template.train_number,
        start_date_ist=run_instance.start_date_ist,
        name=template.name,
        category=template.category,
        livery=template.livery,
        leg_seq=from_stop.seq,
        from_code=from_stop.station_code,
        to_code=to_stop.station_code,
        section_id=current_section_id,
        section_ids=leg_geom.section_ids,
        progress=round(progress, 5),
        latitude=round(lat, 6),
        longitude=round(lon, 6),
        speed_kmh=speed_kmh,
        heading_deg=round(heading_deg, 1),
        confidence_tier=confidence_tier,
        uncertainty_km=uncertainty_km,
        delay_min=delay_min,
        position_basis=PositionBasis(
            last_station=last_station,
            event_age_min=round(event_age_min, 1),
            delay_min=delay_min,
            source=source,
            prior_tier=matched_prior.prior_tier if matched_prior is not None else None,
            prior_sample_count=matched_prior.sample_count if matched_prior is not None else None,
            prior_p50_delay_min=matched_prior.p50_delay_min if matched_prior is not None else None,
            prior_p90_delay_min=matched_prior.p90_delay_min if matched_prior is not None else None,
        ),
        leg_coords=leg_geom.coordinates if include_leg_coords else [],
        t0_iso=t0_iso,
        t1_iso=t1_iso,
        corridor_3d_ready=template.corridor_3d_ready,
    )

    upcoming: list[UpcomingStopETA] = []
    if include_upcoming_stops:
        for idx in range(active_leg_idx + 1, len(stops)):
            st = stops[idx]
            p_arr, p_dep, p_delay = projected[idx]
            upcoming.append(
                UpcomingStopETA(
                    seq=st.seq,
                    station_code=st.station_code,
                    is_halt=st.is_halt,
                    scheduled_arr_iso=(
                        (start_day_ist + timedelta(minutes=st.arr_offset_min)).isoformat()
                        if st.arr_offset_min is not None
                        else None
                    ),
                    estimated_arr_iso=(
                        (start_day_ist + timedelta(minutes=p_arr)).isoformat()
                        if p_arr is not None
                        else None
                    ),
                    estimated_dep_iso=(
                        (start_day_ist + timedelta(minutes=p_dep)).isoformat()
                        if p_dep is not None
                        else None
                    ),
                    projected_delay_min=p_delay,
                )
            )

    return TrainPositionDetail(position=descriptor, upcoming_stops=upcoming)


RADAR_GRID_CELL_DEG = 0.5
RADAR_FRAME_TTL_SECONDS = 10.0
RADAR_FRAME_CACHE_MAX = 3
ZOOM_TIER_LOW_MAX = 7.0
ZOOM_TIER_LOW_CAP = 250
FLAGSHIP_CATEGORIES = frozenset(
    {"vande_bharat", "amrit_bharat", "rajdhani", "shatabdi", "duronto"}
)
RIPPLE_ORDER: dict[str, int] = {"none": 0, "low": 1, "moderate": 2, "high": 3}


@dataclass
class _RadarFrame:
    query_ts_ist: datetime
    created_monotonic: float
    trains: list[ActiveTrainDescriptor]
    compact_trains: list[CompactActiveTrainDescriptor]
    real_timetable_flags: list[bool]
    spatial_grid: dict[tuple[int, int], list[int]]
    section_index: dict[str, list[int]]
    ripples: dict[str, SectionRippleReport]
    train_ripple: dict[str, Literal["none", "low", "moderate", "high"]]


def _to_compact_descriptor(
    pos: ActiveTrainDescriptor,
    ripple: Literal["none", "low", "moderate", "high"],
) -> CompactActiveTrainDescriptor:
    return CompactActiveTrainDescriptor(
        run_id=pos.run_id,
        train_number=pos.train_number,
        start_date_ist=pos.start_date_ist,
        category=pos.category,
        livery=pos.livery,
        section_id=pos.section_id,
        progress=pos.progress,
        lat=pos.latitude,
        lon=pos.longitude,
        speed_kmh=pos.speed_kmh,
        heading_deg=pos.heading_deg,
        delay_min=pos.delay_min,
        confidence_tier=pos.confidence_tier,
        uncertainty_km=pos.uncertainty_km,
        corridor_3d_ready=pos.corridor_3d_ready,
        corridor_ripple=ripple,
    )


class RadarEngine:
    """In-memory query engine over a loaded Phase 2/3/4/5 schedule store (eager or lazy)."""

    def __init__(
        self,
        bundle: RadarScheduleBundle | None,
        *,
        delay_priors: DelayPriorEngine | None = None,
        frame_build_observer: Callable[[float], None] | None = None,
    ) -> None:
        self.bundle = bundle
        self._lock = threading.RLock()
        self.frame_build_observer = frame_build_observer
        self._batch_leg_loader: LegBatchLoader | None = None
        self._train_legs_loader: TrainLegsLoader | None = None
        self._train_leg_spans_loader: TrainLegSpansLoader | None = None
        self._section_runs_loader: Callable[[], dict[str, list[RunRecord]]] | None = None
        self._leg_cache: OrderedDict[tuple[str, int, int], TrainRouteLeg] = OrderedDict()
        self._train_legs_cache: OrderedDict[str, dict[tuple[int, int], TrainRouteLeg]] = (
            OrderedDict()
        )
        self._train_leg_spans_cache: OrderedDict[str, dict[tuple[int, int], SlotsLegSpan]] = (
            OrderedDict()
        )
        self._event_idempotency_keys: set[tuple[str, str, str, str, str]] = set()
        self._event_idempotency_ts: dict[tuple[str, str, str, str, str], datetime] = {}
        self.sightings: dict[tuple[str, str], list[CrowdSighting]] = defaultdict(list)
        self._frame_cache: OrderedDict[str, _RadarFrame] = OrderedDict()

        if bundle is None:
            self.data_provenance: DataProvenance = "real_timetable"
            self.reference_time_ist = datetime.now(IST)
            self.templates: dict[str, TemplateRecord] = {}
            self.stops: dict[str, list[StopRecord]] = {}
            self.legs: dict[str, dict[tuple[int, int], TrainRouteLeg]] = {}
            self.runs: dict[str, list[RunRecord]] = {}
            self._run_instances: list[RunRecord] = []
            self._run_windows: dict[tuple[str, str], tuple[datetime, datetime]] = {}
            self.section_to_runs: dict[str, list[RunRecord]] = {}
            self._base_events: dict[tuple[str, str], list[EventRecord]] = {}
            self.events: dict[tuple[str, str], list[EventRecord]] = {}
            self.delay_priors: DelayPriorEngine | None = delay_priors
            return

        self.data_provenance = bundle.data_provenance
        self.reference_time_ist = datetime.fromisoformat(bundle.reference_time_ist).astimezone(IST)
        self.templates = {t.train_number: t for t in bundle.templates}

        stops_by_train: dict[str, list[StopRecord]] = defaultdict(list)
        for stop in bundle.stops:
            stops_by_train[stop.train_number].append(stop)
        self.stops = {
            num: sorted(items, key=lambda s: s.seq) for num, items in stops_by_train.items()
        }

        legs_by_train: dict[str, dict[tuple[int, int], TrainRouteLeg]] = defaultdict(dict)
        section_to_trains: dict[str, set[str]] = defaultdict(set)
        for leg in bundle.route_legs:
            legs_by_train[leg.train_number][(leg.from_seq, leg.to_seq)] = leg
            for sid in leg.section_ids:
                section_to_trains[sid].add(leg.train_number)
        self.legs = dict(legs_by_train)

        runs_by_train: dict[str, list[RunRecord]] = defaultdict(list)
        for run in bundle.run_instances:
            runs_by_train[run.train_number].append(run)
        self.runs = {
            num: sorted(items, key=lambda r: r.start_date_ist)
            for num, items in runs_by_train.items()
        }
        self._run_instances = list(bundle.run_instances)

        # Precompute interval index (min_start_ts, max_end_ts) per run for O(active) evaluation
        self._run_windows = self._build_run_windows(self._run_instances, self.stops)

        # Inverted section -> runs index for O(1) Trackside Radar filtering
        sec_runs: dict[str, list[RunRecord]] = defaultdict(list)
        for sid, train_nums in section_to_trains.items():
            for num in sorted(train_nums):
                sec_runs[sid].extend(self.runs.get(num, ()))
        self.section_to_runs = dict(sec_runs)

        events_by_run: dict[tuple[str, str], list[EventRecord]] = defaultdict(list)
        for ev in bundle.run_events:
            events_by_run[(ev.train_number, ev.start_date_ist)].append(ev)
        self._base_events = {k: list(v) for k, v in events_by_run.items()}
        self.events = {
            k: list(v) for k, v in events_by_run.items()
        }

        if delay_priors is not None:
            self.delay_priors = delay_priors
        elif bundle.historical_events:
            priors = DelayPriorEngine()
            priors.ingest_run_events(
                bundle.historical_events,
                cast(Mapping[str, TrainTemplate], self.templates),
                self.legs,
            )
            self.delay_priors = priors
        else:
            self.delay_priors = None

    @staticmethod
    def _build_run_windows(
        run_instances: Sequence[RunRecord],
        stops_by_train: Mapping[str, Sequence[StopRecord]],
    ) -> dict[tuple[str, str], tuple[datetime, datetime]]:
        windows: dict[tuple[str, str], tuple[datetime, datetime]] = {}
        day_cache: dict[str, datetime] = {}
        for run in run_instances:
            t_stops = stops_by_train.get(run.train_number)
            if not t_stops or len(t_stops) < 2:
                continue
            start_day = day_cache.get(run.start_date_ist)
            if start_day is None:
                start_day = datetime.fromisoformat(f"{run.start_date_ist}T00:00:00+05:30")
                day_cache[run.start_date_ist] = start_day
            first_min = t_stops[0].dep_offset_min or t_stops[0].arr_offset_min or 0
            last_min = t_stops[-1].arr_offset_min or t_stops[-1].dep_offset_min or first_min
            max_delay_margin = max(240, run.delay_min + 60)
            windows[(run.train_number, run.start_date_ist)] = (
                start_day + timedelta(minutes=first_min - 30),
                start_day + timedelta(minutes=last_min + max_delay_margin),
            )
        return windows

    @classmethod
    def from_lazy_store(
        cls,
        *,
        reference_time_ist: datetime,
        data_provenance: DataProvenance,
        templates: dict[str, TemplateRecord],
        stops: dict[str, list[StopRecord]],
        runs: dict[str, list[RunRecord]],
        run_instances: list[RunRecord],
        events: dict[tuple[str, str], list[EventRecord]],
        section_to_runs: dict[str, list[RunRecord]],
        batch_leg_loader: LegBatchLoader,
        train_legs_loader: TrainLegsLoader,
        train_leg_spans_loader: TrainLegSpansLoader | None = None,
        section_runs_loader: Callable[[], dict[str, list[RunRecord]]] | None = None,
        delay_priors: DelayPriorEngine | None = None,
        frame_build_observer: Callable[[float], None] | None = None,
    ) -> RadarEngine:
        engine = cls(None, delay_priors=delay_priors, frame_build_observer=frame_build_observer)
        engine.reference_time_ist = reference_time_ist.astimezone(IST)
        engine.data_provenance = data_provenance
        engine.templates = templates
        engine.stops = stops
        engine.runs = runs
        engine._run_instances = run_instances
        engine._run_windows = cls._build_run_windows(run_instances, stops)
        engine.section_to_runs = section_to_runs
        engine._section_runs_loader = section_runs_loader
        engine._batch_leg_loader = batch_leg_loader
        engine._train_legs_loader = train_legs_loader
        engine._train_leg_spans_loader = train_leg_spans_loader
        engine._base_events = {k: list(v) for k, v in events.items()}
        engine.events = {k: list(v) for k, v in events.items()}
        return engine

    def ensure_section_to_runs(self) -> dict[str, list[RunRecord]]:
        with self._lock:
            if self._section_runs_loader is not None:
                self.section_to_runs = self._section_runs_loader()
                self._section_runs_loader = None
            return self.section_to_runs

    def _put_cached_leg(self, key: tuple[str, int, int], leg: TrainRouteLeg) -> None:
        self._leg_cache[key] = leg
        self._leg_cache.move_to_end(key)
        while len(self._leg_cache) > LEG_CACHE_MAX:
            self._leg_cache.popitem(last=False)

    def _prefetch_legs(
        self,
        keys: Sequence[tuple[str, int, int]],
    ) -> dict[tuple[str, int, int], TrainRouteLeg]:
        frame_legs: dict[tuple[str, int, int], TrainRouteLeg] = {}
        if not keys or self._batch_leg_loader is None:
            return frame_legs
        missing: list[tuple[str, int, int]] = []
        for k in dict.fromkeys(keys):
            cached = self._leg_cache.get(k)
            if cached is not None:
                self._leg_cache.move_to_end(k)
                frame_legs[k] = cached
            else:
                missing.append(k)
        if missing:
            loaded = self._batch_leg_loader(missing)
            for k, leg in loaded.items():
                frame_legs[k] = leg
                self._put_cached_leg(k, leg)
        return frame_legs

    def get_train_legs(self, train_number: str) -> dict[tuple[int, int], TrainRouteLeg]:
        with self._lock:
            if self._train_legs_loader is None:
                return self.legs.get(train_number, {})
            cached = self._train_legs_cache.get(train_number)
            if cached is not None:
                self._train_legs_cache.move_to_end(train_number)
                return cached
            fetched = self._train_legs_loader(train_number)
            self._train_legs_cache[train_number] = fetched
            self._train_legs_cache.move_to_end(train_number)
            while len(self._train_legs_cache) > TRAIN_LEGS_CACHE_MAX:
                self._train_legs_cache.popitem(last=False)
            return fetched

    def get_train_leg_spans(
        self, train_number: str
    ) -> Mapping[tuple[int, int], TrainRouteLeg | SlotsLegSpan]:
        with self._lock:
            if self._train_leg_spans_loader is not None:
                cached = self._train_leg_spans_cache.get(train_number)
                if cached is not None:
                    self._train_leg_spans_cache.move_to_end(train_number)
                    return cached
                fetched = self._train_leg_spans_loader(train_number)
                self._train_leg_spans_cache[train_number] = fetched
                self._train_leg_spans_cache.move_to_end(train_number)
                while len(self._train_leg_spans_cache) > TRAIN_LEG_SPANS_CACHE_MAX:
                    self._train_leg_spans_cache.popitem(last=False)
                return fetched
            if self._train_legs_loader is not None:
                return self.get_train_legs(train_number)
            return self.legs.get(train_number, {})

    def invalidate_frame_cache(self) -> None:
        with self._lock:
            self._frame_cache.clear()

    def clear_runtime_mutations(self) -> None:
        """Reset runtime-ingested sweep events and crowd sightings back to bundle baseline."""

        with self._lock:
            self.events = {k: list(v) for k, v in self._base_events.items()}
            self._event_idempotency_keys.clear()
            self._event_idempotency_ts.clear()
            self.sightings.clear()
            self._frame_cache.clear()

    def evict_stale_events(
        self,
        as_of: datetime | None = None,
        *,
        max_age_hours: float = 48.0,
    ) -> int:
        """Evict in-memory run_events and idempotency keys older than max_age_hours."""

        ref = (as_of or self.reference_time_ist).astimezone(IST)
        cutoff = ref - timedelta(hours=max(1.0, max_age_hours))
        evicted = 0
        with self._lock:
            new_events: dict[tuple[str, str], list[EventRecord]] = {}
            for run_key, ev_list in self.events.items():
                kept: list[EventRecord] = []
                for ev in ev_list:
                    if ev.observed_dt().astimezone(IST) >= cutoff:
                        kept.append(ev)
                    else:
                        evicted += 1
                if kept:
                    new_events[run_key] = kept
            self.events = new_events

            expired_keys = [
                k for k, ts in self._event_idempotency_ts.items() if ts < cutoff
            ]
            for k in expired_keys:
                self._event_idempotency_ts.pop(k, None)
                self._event_idempotency_keys.discard(k)

            if evicted > 0:
                self._frame_cache.clear()
        return evicted

    def live_anchored_count(self, as_of: datetime | None = None) -> int:
        """Return non-sensitive count of runs with fresh (<=15m) live junction events."""

        with self._lock:
            if as_of is None and self._frame_cache:
                latest_frame = next(reversed(self._frame_cache.values()))
                return sum(
                    1
                    for t in latest_frame.compact_trains
                    if t.confidence_tier == "live_anchored"
                )
            ref = (as_of or self.reference_time_ist).astimezone(IST)
            count = 0
            for ev_list in self.events.values():
                latest_dt: datetime | None = None
                for ev in ev_list:
                    ev_dt = ev.observed_dt().astimezone(IST)
                    if ev_dt <= ref and (latest_dt is None or ev_dt > latest_dt):
                        latest_dt = ev_dt
                if latest_dt is not None:
                    age_min = (ref - latest_dt).total_seconds() / 60.0
                    if 0.0 <= age_min <= 15.0:
                        count += 1
            return count

    def ingest_run_event(
        self,
        event: RunEvent,
        *,
        idempotency_key: tuple[str, str, str, str, str] | None = None,
    ) -> bool:
        """Append a run event if not already seen under idempotency_key."""

        with self._lock:
            if idempotency_key is not None and idempotency_key in self._event_idempotency_keys:
                return False
            key = (event.train_number, event.start_date_ist)
            existing = self.events.setdefault(key, [])
            if any(ev.id == event.id for ev in existing):
                return False
            existing.append(event)
            if idempotency_key is not None:
                self._event_idempotency_keys.add(idempotency_key)
                self._event_idempotency_ts[idempotency_key] = event.observed_dt().astimezone(IST)
            self._frame_cache.clear()
            return True

    def add_crowd_sighting(self, sighting: CrowdSighting) -> None:
        with self._lock:
            key = (sighting.train_number, sighting.start_date_ist)
            self.sightings[key].append(sighting)
            self._frame_cache.clear()

    def accepted_sightings_for(
        self,
        train_number: str,
        start_date_ist: str,
    ) -> list[CrowdSighting]:
        with self._lock:
            return [
                s
                for s in self.sightings.get((train_number, start_date_ist), ())
                if s.accepted
            ]

    def _resolve_active_leg_key(
        self,
        template: TemplateRecord,
        stops: Sequence[StopRecord],
        run_instance: RunRecord,
        run_events: Sequence[EventRecord],
        query_ist: datetime,
        crowd_sightings: Sequence[CrowdSighting] | None,
    ) -> tuple[str, int, int] | None:
        if run_instance.status == "cancelled" or len(stops) < 2:
            return None
        start_day_ist = datetime.fromisoformat(f"{run_instance.start_date_ist}T00:00:00+05:30")
        query_offset_min = (query_ist - start_day_ist).total_seconds() / 60.0

        valid_events = [
            ev
            for ev in run_events
            if ev.train_number == run_instance.train_number
            and ev.start_date_ist == run_instance.start_date_ist
            and ev.observed_dt().astimezone(IST) <= query_ist
        ]
        valid_events.sort(key=lambda ev: ev.observed_dt().astimezone(IST))
        last_ev = valid_events[-1] if valid_events else None
        last_ev_dt = last_ev.observed_dt().astimezone(IST) if last_ev is not None else None

        latest_s_pair: tuple[CrowdSighting, datetime] | None = None
        if crowd_sightings:
            for sighting in crowd_sightings:
                if (
                    not sighting.accepted
                    or sighting.train_number != run_instance.train_number
                    or sighting.start_date_ist != run_instance.start_date_ist
                ):
                    continue
                s_dt = sighting.observed_dt().astimezone(IST)
                age_min = (query_ist - s_dt).total_seconds() / 60.0
                if s_dt <= query_ist and age_min <= CROWD_SIGHTING_TTL_MIN:
                    if latest_s_pair is None or s_dt > latest_s_pair[1]:
                        latest_s_pair = (sighting, s_dt)

        if latest_s_pair is not None and (last_ev_dt is None or latest_s_pair[1] >= last_ev_dt):
            latest_s, _ = latest_s_pair
            delay_min = latest_s.implied_delay_min
            anchor_stop = stops[0]
            for st in stops:
                if st.dist_km <= latest_s.along_track_km + 0.5:
                    anchor_stop = st
            last_station = anchor_stop.station_code
        elif last_ev is not None:
            delay_min = last_ev.delay_min
            last_station = last_ev.station_code
        else:
            last_station = template.origin_code
            delay_min = 0

        projected = _project_stop_times(stops, last_station, delay_min)
        located = _locate_active_leg(projected, query_offset_min)
        if located is None:
            return None
        active_leg_idx = located[0]
        return (
            run_instance.train_number,
            stops[active_leg_idx].seq,
            stops[active_leg_idx + 1].seq,
        )

    def _get_or_build_frame(self, ts: datetime) -> _RadarFrame:
        from app.ripple import compute_all_section_ripples

        ts_ist = ts.astimezone(IST)
        cache_key = ts_ist.isoformat(timespec="seconds")
        now_mono = time.monotonic()

        with self._lock:
            cached = self._frame_cache.get(cache_key)
            if (
                cached is not None
                and (now_mono - cached.created_monotonic) <= RADAR_FRAME_TTL_SECONDS
            ):
                self._frame_cache.move_to_end(cache_key)
                return cached

            build_started = time.perf_counter()
            active: list[ActiveTrainDescriptor] = []

            if self._batch_leg_loader is not None:
                candidates: list[
                    tuple[
                        TemplateRecord,
                        Sequence[StopRecord],
                        RunRecord,
                        Sequence[EventRecord],
                        Sequence[CrowdSighting] | None,
                        tuple[str, int, int],
                    ]
                ] = []
                for run in self._run_instances:
                    win = self._run_windows.get((run.train_number, run.start_date_ist))
                    if win is not None and not (win[0] <= ts_ist <= win[1]):
                        continue
                    template = self.templates.get(run.train_number)
                    stops = self.stops.get(run.train_number)
                    if not template or not stops:
                        continue
                    evs = self.events.get((run.train_number, run.start_date_ist), ())
                    sights = self.sightings.get((run.train_number, run.start_date_ist))
                    leg_key = self._resolve_active_leg_key(
                        template, stops, run, evs, ts_ist, sights
                    )
                    if leg_key is not None:
                        candidates.append((template, stops, run, evs, sights, leg_key))

                for chunk_start in range(0, len(candidates), 256):
                    chunk = candidates[chunk_start : chunk_start + 256]
                    chunk_keys = [item[5] for item in chunk]
                    prefetched_legs = self._prefetch_legs(chunk_keys)
                    for c_tpl, c_stops, c_run, c_evs, c_sights, leg_key in chunk:
                        if self.delay_priors is not None:
                            leg_map = self.get_train_legs(c_run.train_number)
                        else:
                            leg_obj = prefetched_legs.get(leg_key)
                            if leg_obj is None:
                                continue
                            leg_map = {(leg_key[1], leg_key[2]): leg_obj}
                        detail = position_at(
                            c_tpl,
                            c_stops,
                            leg_map,
                            c_run,
                            c_evs,
                            ts_ist,
                            delay_priors=self.delay_priors,
                            crowd_sightings=c_sights,
                            include_leg_coords=False,
                            include_upcoming_stops=False,
                        )
                        if detail is not None:
                            active.append(detail.position)
            else:
                for run in self._run_instances:
                    win = self._run_windows.get((run.train_number, run.start_date_ist))
                    if win is not None and not (win[0] <= ts_ist <= win[1]):
                        continue
                    template = self.templates.get(run.train_number)
                    stops = self.stops.get(run.train_number)
                    leg_geoms = self.legs.get(run.train_number)
                    if not template or not stops or not leg_geoms:
                        continue
                    detail = position_at(
                        template,
                        stops,
                        leg_geoms,
                        run,
                        self.events.get((run.train_number, run.start_date_ist), []),
                        ts_ist,
                        delay_priors=self.delay_priors,
                        crowd_sightings=self.sightings.get((run.train_number, run.start_date_ist)),
                        include_leg_coords=False,
                        include_upcoming_stops=False,
                    )
                    if detail is not None:
                        active.append(detail.position)

            active.sort(key=lambda item: item.run_id)
            ripples = compute_all_section_ripples(self, ts_ist, active_trains=active)

            spatial_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
            section_index: dict[str, list[int]] = defaultdict(list)
            train_ripple: dict[str, Literal["none", "low", "moderate", "high"]] = {}
            compact_trains: list[CompactActiveTrainDescriptor] = []
            real_timetable_flags: list[bool] = []

            for idx, pos in enumerate(active):
                cell = (
                    math.floor(pos.latitude / RADAR_GRID_CELL_DEG),
                    math.floor(pos.longitude / RADAR_GRID_CELL_DEG),
                )
                spatial_grid[cell].append(idx)
                for sid in pos.section_ids:
                    section_index[sid].append(idx)
                rep = ripples.get(pos.section_id)
                ripple_lvl: Literal["none", "low", "moderate", "high"] = (
                    rep.risk_level if rep is not None else "none"
                )
                train_ripple[pos.run_id] = ripple_lvl
                compact_trains.append(_to_compact_descriptor(pos, ripple_lvl))
                tpl = self.templates.get(pos.train_number)
                real_timetable_flags.append(
                    tpl is not None and tpl.data_provenance == "real_timetable"
                )

            frame = _RadarFrame(
                query_ts_ist=ts_ist,
                created_monotonic=now_mono,
                trains=active,
                compact_trains=compact_trains,
                real_timetable_flags=real_timetable_flags,
                spatial_grid=dict(spatial_grid),
                section_index=dict(section_index),
                ripples=ripples,
                train_ripple=train_ripple,
            )
            self._frame_cache[cache_key] = frame
            if len(self._frame_cache) > RADAR_FRAME_CACHE_MAX:
                self._frame_cache.popitem(last=False)
            if self.frame_build_observer is not None:
                self.frame_build_observer(time.perf_counter() - build_started)
            return frame

    def _indices_in_bbox(
        self,
        frame: _RadarFrame,
        bbox: tuple[float, float, float, float] | None,
    ) -> list[int]:
        if bbox is None:
            return list(range(len(frame.trains)))
        min_lon, min_lat, max_lon, max_lat = bbox
        min_row = math.floor(min_lat / RADAR_GRID_CELL_DEG)
        max_row = math.floor(max_lat / RADAR_GRID_CELL_DEG)
        min_col = math.floor(min_lon / RADAR_GRID_CELL_DEG)
        max_col = math.floor(max_lon / RADAR_GRID_CELL_DEG)
        indices: list[int] = []
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                for idx in frame.spatial_grid.get((row, col), ()):
                    pos = frame.compact_trains[idx]
                    if min_lon <= pos.lon <= max_lon and min_lat <= pos.lat <= max_lat:
                        indices.append(idx)
        indices.sort()
        return indices

    def active_trains(
        self,
        query_ts_ist: datetime | None = None,
        bbox: tuple[float, float, float, float] | None = None,
    ) -> list[ActiveTrainDescriptor]:
        ts = query_ts_ist or self.reference_time_ist
        frame = self._get_or_build_frame(ts)
        if bbox is None:
            return list(frame.trains)
        return [frame.trains[idx] for idx in self._indices_in_bbox(frame, bbox)]

    def active_trains_viewport(
        self,
        query_ts_ist: datetime | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        zoom: float | None = None,
        *,
        data_provenance: Literal["all", "real_timetable"] = "all",
    ) -> tuple[list[CompactActiveTrainDescriptor], int]:
        """Return compact descriptors with spatial-grid bbox slicing & zoom decluttering."""

        ts = query_ts_ist or self.reference_time_ist
        frame = self._get_or_build_frame(ts)
        indices = self._indices_in_bbox(frame, bbox)
        if data_provenance == "real_timetable":
            indices = [idx for idx in indices if frame.real_timetable_flags[idx]]
        total_in_bbox = len(indices)

        if zoom is not None and zoom < ZOOM_TIER_LOW_MAX and total_in_bbox > ZOOM_TIER_LOW_CAP:
            # z4-z6: prioritize flagship services + delayed/ripple-affected trains
            def _priority(idx: int) -> tuple[int, int, int, str]:
                t = frame.compact_trains[idx]
                is_flagship = 0 if t.category in FLAGSHIP_CATEGORIES else 1
                ripple_prio = -RIPPLE_ORDER.get(t.corridor_ripple, 0)
                delay_prio = -max(0, t.delay_min)
                return (is_flagship, ripple_prio, delay_prio, t.run_id)

            ranked = sorted(indices, key=_priority)[:ZOOM_TIER_LOW_CAP]
            ranked.sort()
            return [frame.compact_trains[idx] for idx in ranked], total_in_bbox

        return [frame.compact_trains[idx] for idx in indices], total_in_bbox

    def national_pulse(
        self,
        query_ts_ist: datetime | None = None,
        section_bboxes: dict[str, tuple[float, float, float, float]] | None = None,
        *,
        top_n: int = 5,
        data_provenance: Literal["all", "real_timetable"] = "all",
    ) -> NationalPulseResponse:
        ts = query_ts_ist or self.reference_time_ist
        frame = self._get_or_build_frame(ts)
        if data_provenance == "real_timetable":
            trains_slice = [
                t
                for i, t in enumerate(frame.compact_trains)
                if frame.real_timetable_flags[i]
            ]
            effective_provenance: DataProvenance = "real_timetable"
        else:
            trains_slice = frame.compact_trains
            effective_provenance = self.data_provenance

        total = len(trains_slice)
        on_time = sum(1 for t in trains_slice if t.delay_min <= 5)
        mean_delay = (
            round(sum(t.delay_min for t in trains_slice) / total, 1)
            if total > 0
            else 0.0
        )
        on_time_pct = round(100.0 * on_time / total, 1) if total > 0 else 100.0

        # Rank bottleneck sections by ripple severity, affected count, active trains & delay
        delays_by_sec: dict[str, list[int]] = defaultdict(list)
        coords_by_sec: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for t in trains_slice:
            delays_by_sec[t.section_id].append(t.delay_min)
            coords_by_sec[t.section_id].append((t.lon, t.lat))

        candidates: list[tuple[tuple[int, int, float, int, str], NationalBottleneck]] = []
        for sid, sec_delays in delays_by_sec.items():
            rep = frame.ripples.get(sid)
            risk_lvl = rep.risk_level if rep is not None else "none"
            affected = len(rep.affected_trains) if rep is not None else 0
            sec_mean_delay = sum(sec_delays) / len(sec_delays)
            if risk_lvl == "none" and sec_mean_delay < 5.0 and len(sec_delays) < 2:
                continue

            sb = section_bboxes.get(sid) if section_bboxes else None
            if sb is not None:
                bbox = sb
            else:
                pts = coords_by_sec[sid]
                lons = [p[0] for p in pts]
                lats = [p[1] for p in pts]
                bbox = (
                    round(min(lons) - 0.15, 4),
                    round(min(lats) - 0.15, 4),
                    round(max(lons) + 0.15, 4),
                    round(max(lats) + 0.15, 4),
                )
            center_lon = round(0.5 * (bbox[0] + bbox[2]), 4)
            center_lat = round(0.5 * (bbox[1] + bbox[3]), 4)
            label = sid.removeprefix("section:")
            sort_key = (
                RIPPLE_ORDER.get(risk_lvl, 0),
                affected,
                sec_mean_delay,
                len(sec_delays),
                sid,
            )
            candidates.append(
                (
                    sort_key,
                    NationalBottleneck(
                        section_id=sid,
                        label=label,
                        active_train_count=len(sec_delays),
                        mean_delay_min=round(sec_mean_delay, 1),
                        ripple_risk=risk_lvl,
                        ripple_affected_count=affected,
                        center_lat=center_lat,
                        center_lon=center_lon,
                        bbox=bbox,
                    ),
                )
            )

        candidates.sort(key=lambda item: item[0], reverse=True)
        anchored = sum(1 for t in trains_slice if t.confidence_tier == "live_anchored")
        return NationalPulseResponse(
            query_time_ist=frame.query_ts_ist.isoformat(),
            active_trains=total,
            on_time_pct=on_time_pct,
            mean_delay_min=mean_delay,
            data_provenance=effective_provenance,
            top_bottlenecks=[item[1] for item in candidates[:top_n]],
            live_anchored_count=anchored,
        )

    def train_runs(self, train_number: str) -> list[TrainRunInstance]:
        return [
            r if isinstance(r, TrainRunInstance) else r.to_model()
            for r in self.runs.get(train_number, [])
        ]

    def train_position(
        self,
        train_number: str,
        start_date_ist: str,
        query_ts_ist: datetime | None = None,
        *,
        include_crowd_sightings: bool = True,
    ) -> TrainPositionDetail | None:
        ts = query_ts_ist or self.reference_time_ist
        template = self.templates.get(train_number)
        stops = self.stops.get(train_number)
        leg_geoms = self.get_train_legs(train_number)
        run = next(
            (r for r in self.runs.get(train_number, ()) if r.start_date_ist == start_date_ist),
            None,
        )
        if not template or not stops or not leg_geoms or run is None:
            return None
        with self._lock:
            events = list(self.events.get((train_number, start_date_ist), []))
            sightings = (
                list(self.sightings.get((train_number, start_date_ist), []))
                if include_crowd_sightings
                else None
            )
        return position_at(
            template,
            stops,
            leg_geoms,
            run,
            events,
            ts,
            delay_priors=self.delay_priors,
            crowd_sightings=sightings,
        )

    def section_live_state(
        self,
        query_ts_ist: datetime | None = None,
        section_bboxes: dict[str, tuple[float, float, float, float]] | None = None,
        bbox: tuple[float, float, float, float] | None = None,
    ) -> list[SectionLiveState]:
        """Aggregate congestion, delay & ripple risk directly from active legs' section_ids."""

        ts = (query_ts_ist or self.reference_time_ist).astimezone(IST)
        window_start = (ts - timedelta(minutes=15)).isoformat()
        updated_at = ts.isoformat()

        frame = self._get_or_build_frame(ts)
        active = frame.trains
        ripples = frame.ripples

        delays_by_section: dict[str, list[int]] = defaultdict(list)
        for train in active:
            for sid in train.section_ids:
                if bbox is not None and section_bboxes is not None:
                    sb = section_bboxes.get(sid)
                    if sb is not None and not bboxes_intersect(sb, bbox):
                        continue
                delays_by_section[sid].append(train.delay_min)

        states: list[SectionLiveState] = []
        for sid in sorted(delays_by_section):
            delays = sorted(delays_by_section[sid])
            count = len(delays)
            mean_delay = sum(delays) / count
            p90_idx = min(count - 1, math.ceil(0.9 * count) - 1)
            p90_delay = float(delays[p90_idx])
            if mean_delay >= 15.0 or count >= 3:
                congestion: str = "high"
            elif mean_delay >= 5.0 or count >= 2:
                congestion = "moderate"
            else:
                congestion = "low"
            ripple_report = ripples.get(sid)
            states.append(
                SectionLiveState(
                    section_id=sid,
                    window_start=window_start,
                    active_train_count=count,
                    mean_delay_delta_min=round(mean_delay, 2),
                    p90_delay_min=round(p90_delay, 2),
                    congestion_level=congestion,  # type: ignore[arg-type]
                    updated_at=updated_at,
                    ripple_risk=ripple_report.risk_level if ripple_report else "none",
                    ripple_affected_count=(
                        len(ripple_report.affected_trains) if ripple_report else 0
                    ),
                )
            )
        return states


def build_section_bbox_map(
    bundle_sections: Sequence[object],
) -> dict[str, tuple[float, float, float, float]]:
    result: dict[str, tuple[float, float, float, float]] = {}
    for sec in bundle_sections:
        sec_id = getattr(sec, "id", None)
        geom = getattr(sec, "geometry", None)
        if sec_id and geom and getattr(geom, "coordinates", None):
            result[sec_id] = line_bbox(geom.coordinates)
    return result
