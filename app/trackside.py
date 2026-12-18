"""Bidirectional Trackside Radar engine with PostGIS and pure-Python polyline projection."""

from __future__ import annotations

import math
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.data_contracts import Direction, Gauge, Geometry, Provenance, Section
from app.delay_priors import hour_bucket_ist
from app.geometry import (
    PolylineProjection,
    bboxes_intersect,
    line_bbox,
    project_point_onto_polyline,
)
from app.radar_contracts import (
    ConfidenceTier,
    TrainCategory,
    TrainRouteLeg,
)
from app.radar_engine import (
    CROWD_CORROBORATED_BASE_KM,
    CROWD_CORROBORATION_WINDOW_MIN,
    CROWD_SIGHTING_TTL_MIN,
    CROWD_SINGLE_BASE_KM,
    IST,
    PRIOR_SPREAD_KM_PER_MIN,
    UNCERTAINTY_CONSTANTS,
    RadarEngine,
    RunRecord,
    SlotsLegSpan,
    StopRecord,
    TemplateRecord,
    _inverse_scurve_progress,
    _project_stop_times,
)


@dataclass(slots=True, frozen=True)
class SlotsSection:
    """Compact __slots__ section representation for low-RSS national runtime."""

    id: str
    from_code: str
    to_code: str
    gauge: Gauge
    direction: Direction
    distance_km: float
    geometry: Geometry
    provenance: Provenance


SectionRecord = Section | SlotsSection


class NearbyTrainItem(BaseModel):
    """Train that just passed or is approaching a pinned trackside point."""

    run_id: str
    train_number: str
    start_date_ist: str
    train_name: str
    category: TrainCategory
    livery: str
    section_id: str
    direction_label: str
    heading_deg: float = Field(ge=0.0, le=360.0)
    track_distance_m: float = Field(ge=0.0)
    delta_min: float
    crossing_probability: float = Field(ge=0.0, le=1.0)
    confidence_tier: ConfidenceTier
    uncertainty_km: float = Field(ge=0.0)
    delay_min: int


class NearbyTrainsResponse(BaseModel):
    """Bidirectional Trackside Radar response split into just_passed and approaching."""

    query_time_ist: str
    latitude: float
    longitude: float
    radius_km: float
    from_min: float
    to_min: float
    nearest_section_id: str | None = None
    nearest_track_distance_m: float | None = None
    just_passed: list[NearbyTrainItem]
    approaching: list[NearbyTrainItem]


def compass_direction(heading_deg: float) -> str:
    """Convert bearing in [0, 360) to 8-point compass abbreviation."""

    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    idx = int((heading_deg % 360.0 + 22.5) // 45.0) % 8
    return dirs[idx]


def _normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def crossing_probability(
    delta_min: float,
    sigma_min: float,
    from_min: float,
    to_min: float,
) -> float:
    """Probability that the train crosses within [0, to_min] or [from_min, 0]."""

    sigma = max(0.5, sigma_min)
    if delta_min >= 0.0:
        lo, hi = 0.0, max(0.1, to_min)
    else:
        lo, hi = min(-0.1, from_min), 0.0
    prob = _normal_cdf((hi - delta_min) / sigma) - _normal_cdf((lo - delta_min) / sigma)
    return round(max(0.01, min(1.0, prob)), 3)


def project_nearby_sections_postgis(
    session: Session,
    dataset_version_id: str,
    lat: float,
    lon: float,
    radius_km: float,
) -> dict[str, tuple[float, float]]:
    """Query PostGIS ST_DWithin + ST_LineLocatePoint for nearby canonical sections."""

    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        raise NotImplementedError("PostGIS spatial projection requires PostgreSQL")

    stmt = text(
        """
        SELECT
            section_id,
            ST_Distance(
                geometry::geography,
                ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography
            ) AS distance_m,
            ST_LineLocatePoint(
                geometry,
                ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)
            ) AS line_fraction
        FROM sections
        WHERE dataset_version_id = :version_id
          AND ST_DWithin(
              geometry::geography,
              ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
              :radius_m
          )
        ORDER BY distance_m ASC
        """
    )
    rows = session.execute(
        stmt,
        {
            "version_id": dataset_version_id,
            "lat": lat,
            "lon": lon,
            "radius_m": radius_km * 1000.0,
        },
    )
    return {
        str(row.section_id): (float(row.distance_m), float(row.line_fraction))
        for row in rows
    }


def _resolve_causal_run_basis(
    engine: RadarEngine,
    template: TemplateRecord,
    stops: Sequence[StopRecord],
    run: RunRecord,
    query_ist: datetime,
    section_hint: str,
) -> tuple[str, int, ConfidenceTier, float]:
    """Return (last_station, delay_min, confidence_tier, uncertainty_km) without loading WKT."""

    events = [
        ev
        for ev in engine.events.get((run.train_number, run.start_date_ist), ())
        if ev.observed_dt().astimezone(IST) <= query_ist
    ]
    events.sort(key=lambda ev: ev.observed_dt().astimezone(IST))
    last_ev = events[-1] if events else None

    sightings = [
        s
        for s in engine.sightings.get((run.train_number, run.start_date_ist), ())
        if s.accepted
        and s.observed_dt().astimezone(IST) <= query_ist
        and (query_ist - s.observed_dt().astimezone(IST)).total_seconds() / 60.0
        <= CROWD_SIGHTING_TTL_MIN
    ]
    sightings.sort(key=lambda s: s.observed_dt().astimezone(IST))

    if sightings and (
        last_ev is None
        or sightings[-1].observed_dt().astimezone(IST)
        >= last_ev.observed_dt().astimezone(IST)
    ):
        latest_s = sightings[-1]
        latest_dt = latest_s.observed_dt().astimezone(IST)
        distinct = {
            s.device_hash
            for s in sightings
            if (latest_dt - s.observed_dt().astimezone(IST)).total_seconds()
            <= CROWD_CORROBORATION_WINDOW_MIN * 60.0
        }
        base_km = CROWD_CORROBORATED_BASE_KM if len(distinct) >= 2 else CROWD_SINGLE_BASE_KM
        age_min = max(0.0, (query_ist - latest_dt).total_seconds() / 60.0)
        _, k_min, _ = UNCERTAINTY_CONSTANTS["crowd_spotted"]
        anchor_stop = stops[0]
        for st in stops:
            if st.dist_km <= latest_s.along_track_km + 0.5:
                anchor_stop = st
        return (
            anchor_stop.station_code,
            latest_s.implied_delay_min,
            "crowd_spotted",
            round(base_km + age_min * k_min, 3),
        )

    if last_ev is not None:
        ev_dt = last_ev.observed_dt().astimezone(IST)
        age_min = max(0.0, (query_ist - ev_dt).total_seconds() / 60.0)
        delay_val = last_ev.delay_min
        spread_unc = 0.0
        if age_min <= 15.0:
            tier: ConfidenceTier = "live_anchored"
        elif age_min <= 90.0:
            tier = "delay_adjusted"
        else:
            tier = "historical_estimated"
            if engine.delay_priors is not None:
                prior = engine.delay_priors.lookup(
                    template.train_number,
                    template.category,
                    section_hint,
                    hour_bucket_ist(query_ist),
                )
                if prior is not None:
                    delay_val = round(prior.p50_delay_min)
                    spread_unc = max(0.0, prior.p90_delay_min - prior.p50_delay_min)
        base_km, k_min, _ = UNCERTAINTY_CONSTANTS[tier]
        raw_unc = base_km + age_min * k_min + spread_unc * PRIOR_SPREAD_KM_PER_MIN
        return last_ev.station_code, delay_val, tier, round(raw_unc, 3)

    if engine.delay_priors is not None:
        prior = engine.delay_priors.lookup(
            template.train_number,
            template.category,
            section_hint,
            hour_bucket_ist(query_ist),
        )
        if prior is not None:
            base_km, _, _ = UNCERTAINTY_CONSTANTS["historical_estimated"]
            spread = max(0.0, prior.p90_delay_min - prior.p50_delay_min)
            return (
                template.origin_code,
                round(prior.p50_delay_min),
                "historical_estimated",
                round(base_km + spread * PRIOR_SPREAD_KM_PER_MIN, 3),
            )

    return (
        template.origin_code,
        0,
        "schedule_estimated",
        UNCERTAINTY_CONSTANTS["schedule_estimated"][0],
    )


class TracksideRadarEngine:
    """Bidirectional trackside radar over canonical sections and active/scheduled train legs."""

    GRID_CELL_DEG = 0.5
    COORDS_CACHE_MAX = 4096

    def __init__(
        self,
        radar_engine: RadarEngine,
        sections: Sequence[SectionRecord],
        *,
        section_bboxes: Mapping[str, tuple[float, float, float, float]] | None = None,
        section_coords_loader: Callable[[Sequence[str]], dict[str, list[tuple[float, float]]]]
        | None = None,
    ) -> None:
        self.radar_engine = radar_engine
        self._sections: dict[str, SectionRecord] = {sec.id: sec for sec in sections}
        self._section_bboxes: dict[str, tuple[float, float, float, float]] = {}
        self._section_lengths_km: dict[str, float] = {}
        self._section_grid: dict[tuple[int, int], list[str]] = defaultdict(list)
        self._section_coords_loader = section_coords_loader
        self._coords_cache: OrderedDict[str, list[tuple[float, float]]] = OrderedDict()
        self._nearby_cache: OrderedDict[
            tuple[float, float, float], list[tuple[SectionRecord, PolylineProjection]]
        ] = OrderedDict()
        self._train_sec_indices: OrderedDict[str, dict[str, tuple[int, ...]]] = OrderedDict()

        for sec in sections:
            bbox = (
                section_bboxes[sec.id]
                if section_bboxes is not None and sec.id in section_bboxes
                else line_bbox(sec.geometry.coordinates)
            )
            self._section_bboxes[sec.id] = bbox
            self._section_lengths_km[sec.id] = max(0.05, sec.distance_km)
            min_r = math.floor(bbox[1] / self.GRID_CELL_DEG)
            max_r = math.floor(bbox[3] / self.GRID_CELL_DEG)
            min_c = math.floor(bbox[0] / self.GRID_CELL_DEG)
            max_c = math.floor(bbox[2] / self.GRID_CELL_DEG)
            for r in range(min_r, max_r + 1):
                for c in range(min_c, max_c + 1):
                    self._section_grid[(r, c)].append(sec.id)

    def _get_section_coords(self, sec_ids: Sequence[str]) -> dict[str, list[tuple[float, float]]]:
        out: dict[str, list[tuple[float, float]]] = {}
        missing: list[str] = []
        for sid in sec_ids:
            sec = self._sections[sid]
            if sec.geometry.coordinates:
                out[sid] = sec.geometry.coordinates
                continue
            cached = self._coords_cache.get(sid)
            if cached is not None:
                self._coords_cache.move_to_end(sid)
                out[sid] = cached
            else:
                missing.append(sid)
        if missing and self._section_coords_loader is not None:
            fetched = self._section_coords_loader(missing)
            for sid, coords in fetched.items():
                self._coords_cache[sid] = coords
                self._coords_cache.move_to_end(sid)
                while len(self._coords_cache) > self.COORDS_CACHE_MAX:
                    self._coords_cache.popitem(last=False)
                out[sid] = coords
        return out

    def _nearby_sections(
        self,
        lat: float,
        lon: float,
        radius_km: float,
    ) -> list[tuple[SectionRecord, PolylineProjection]]:
        cache_key = (round(lat, 5), round(lon, 5), round(radius_km, 2))
        cached = self._nearby_cache.get(cache_key)
        if cached is not None:
            self._nearby_cache.move_to_end(cache_key)
            return cached

        deg_lat = radius_km / 111.0 + 0.02
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        deg_lon = radius_km / (111.0 * cos_lat) + 0.02
        query_box = (lon - deg_lon, lat - deg_lat, lon + deg_lon, lat + deg_lat)
        radius_m = radius_km * 1000.0

        min_r = math.floor((lat - deg_lat) / self.GRID_CELL_DEG)
        max_r = math.floor((lat + deg_lat) / self.GRID_CELL_DEG)
        min_c = math.floor((lon - deg_lon) / self.GRID_CELL_DEG)
        max_c = math.floor((lon + deg_lon) / self.GRID_CELL_DEG)
        candidate_ids: set[str] = set()
        for r in range(min_r, max_r + 1):
            for c in range(min_c, max_c + 1):
                candidate_ids.update(self._section_grid.get((r, c), ()))

        bbox_filtered = [
            sec_id
            for sec_id in sorted(candidate_ids)
            if bboxes_intersect(self._section_bboxes[sec_id], query_box)
        ]
        coords_map = self._get_section_coords(bbox_filtered)
        matches: list[tuple[SectionRecord, PolylineProjection]] = []
        for sec_id in bbox_filtered:
            coords = coords_map.get(sec_id)
            if not coords:
                continue
            proj = project_point_onto_polyline(lon, lat, coords)
            if proj.distance_m <= radius_m:
                matches.append((self._sections[sec_id], proj))
        matches.sort(key=lambda item: item[1].distance_m)
        self._nearby_cache[cache_key] = matches
        self._nearby_cache.move_to_end(cache_key)
        while len(self._nearby_cache) > 256:
            self._nearby_cache.popitem(last=False)
        return matches

    def _sec_leg_indices(
        self,
        train_number: str,
        stops: Sequence[StopRecord],
        legs: Mapping[tuple[int, int], TrainRouteLeg | SlotsLegSpan],
    ) -> dict[str, tuple[int, ...]]:
        cached = self._train_sec_indices.get(train_number)
        if cached is not None:
            self._train_sec_indices.move_to_end(train_number)
            return cached
        by_sec: dict[str, list[int]] = defaultdict(list)
        for idx in range(len(stops) - 1):
            leg = legs.get((stops[idx].seq, stops[idx + 1].seq))
            if leg is None:
                continue
            for sid in leg.section_ids:
                by_sec[sid].append(idx)
        built = {sid: tuple(idxs) for sid, idxs in by_sec.items()}
        self._train_sec_indices[train_number] = built
        self._train_sec_indices.move_to_end(train_number)
        while len(self._train_sec_indices) > 2048:
            self._train_sec_indices.popitem(last=False)
        return built

    def _section_span_and_orientation(
        self,
        leg: TrainRouteLeg | SlotsLegSpan,
        target_section_id: str,
    ) -> tuple[float, float, bool] | None:
        """Return (start_rel_km, end_rel_km, is_reversed) for target_section_id in leg."""

        curr_code = leg.from_code
        spans: list[tuple[str, float, bool]] = []
        total_raw_km = 0.0

        for sid in leg.section_ids:
            sec = self._sections.get(sid)
            if sec is None:
                return None
            if sec.from_code == curr_code:
                is_rev = False
                curr_code = sec.to_code
            elif sec.to_code == curr_code:
                is_rev = True
                curr_code = sec.from_code
            else:
                # Fallback if section direction cannot be chained by code
                is_rev = False
            sec_len = self._section_lengths_km[sid]
            spans.append((sid, sec_len, is_rev))
            total_raw_km += sec_len

        leg_len_km = max(0.05, leg.end_cum_km - leg.start_cum_km)
        scale = leg_len_km / max(0.05, total_raw_km)

        cursor_km = 0.0
        for sid, sec_len, is_rev in spans:
            scaled_len = sec_len * scale
            if sid == target_section_id:
                return cursor_km, cursor_km + scaled_len, is_rev
            cursor_km += scaled_len
        return None

    def query_nearby(
        self,
        lat: float,
        lon: float,
        *,
        radius_km: float = 5.0,
        from_min: float = -15.0,
        to_min: float = 30.0,
        query_ts_ist: datetime | None = None,
    ) -> NearbyTrainsResponse:
        ts = (query_ts_ist or self.radar_engine.reference_time_ist).astimezone(IST)
        nearby_secs = self._nearby_sections(lat, lon, radius_km)
        if not nearby_secs:
            return NearbyTrainsResponse(
                query_time_ist=ts.isoformat(),
                latitude=lat,
                longitude=lon,
                radius_km=radius_km,
                from_min=from_min,
                to_min=to_min,
                nearest_section_id=None,
                nearest_track_distance_m=None,
                just_passed=[],
                approaching=[],
            )

        nearest_sec, nearest_proj = nearby_secs[0]
        nearby_map = {sec.id: (sec, proj) for sec, proj in nearby_secs}

        best_by_run: dict[str, NearbyTrainItem] = {}

        # Use inverted section -> runs index + active run window pre-filter
        section_to_runs = self.radar_engine.ensure_section_to_runs()
        run_windows = self.radar_engine._run_windows
        window_lo = ts + timedelta(minutes=from_min - 240.0)
        window_hi = ts + timedelta(minutes=to_min + 60.0)
        candidate_runs: list[RunRecord] = []
        seen_run_keys: set[tuple[str, str]] = set()
        for sec_id in nearby_map:
            for r in section_to_runs.get(sec_id, ()):
                rk = (r.train_number, r.start_date_ist)
                if rk in seen_run_keys:
                    continue
                seen_run_keys.add(rk)
                win = run_windows.get(rk)
                if win is not None and (win[1] < window_lo or win[0] > window_hi):
                    continue
                candidate_runs.append(r)

        for run in candidate_runs:
            if run.status == "cancelled":
                continue
            template = self.radar_engine.templates.get(run.train_number)
            stops = self.radar_engine.stops.get(run.train_number)
            legs = self.radar_engine.get_train_leg_spans(run.train_number)
            if not template or not stops or not legs:
                continue

            sec_indices = self._sec_leg_indices(run.train_number, stops, legs)
            idx_set: set[int] = set()
            for sid in nearby_map:
                idxs = sec_indices.get(sid)
                if idxs:
                    idx_set.update(idxs)
            if not idx_set:
                continue

            start_day_ist = datetime.fromisoformat(f"{run.start_date_ist}T00:00:00+05:30")
            query_offset_min = (ts - start_day_ist).total_seconds() / 60.0

            rk = (run.train_number, run.start_date_ist)
            has_dynamic = bool(self.radar_engine.events.get(rk)) or bool(
                self.radar_engine.sightings.get(rk)
            )
            if not has_dynamic and self.radar_engine.delay_priors is None:
                last_station = template.origin_code
                delay_min = 0
                confidence_tier: ConfidenceTier = "schedule_estimated"
                base_uncertainty_km = UNCERTAINTY_CONSTANTS["schedule_estimated"][0]
                projected = None
            else:
                last_station, delay_min, confidence_tier, base_uncertainty_km = (
                    _resolve_causal_run_basis(
                        self.radar_engine, template, stops, run, ts, nearest_sec.id
                    )
                )
                projected = _project_stop_times(stops, last_station, delay_min)

            anchor_dist_km = 0.0
            for st in stops:
                if st.station_code == last_station:
                    anchor_dist_km = st.dist_km
                    break
            d_km_unc = UNCERTAINTY_CONSTANTS[confidence_tier][2]

            for idx in sorted(idx_set):
                from_stop = stops[idx]
                to_stop = stops[idx + 1]
                leg = legs.get((from_stop.seq, to_stop.seq))
                if leg is None:
                    continue
                if projected is None:
                    leg_dep_raw = from_stop.dep_offset_min
                    leg_arr_raw = to_stop.arr_offset_min
                    leg_dep_min = float(leg_dep_raw) if leg_dep_raw is not None else None
                    leg_arr_min = float(leg_arr_raw) if leg_arr_raw is not None else None
                else:
                    _, leg_dep_min, _ = projected[idx]
                    leg_arr_min, _, _ = projected[idx + 1]
                if leg_dep_min is None or leg_arr_min is None:
                    continue
                if (
                    leg_arr_min - query_offset_min < from_min - 1.0
                    or leg_dep_min - query_offset_min > to_min + 1.0
                ):
                    continue

                leg_dur_min = max(1e-3, leg_arr_min - leg_dep_min)
                leg_len_km = max(0.05, leg.end_cum_km - leg.start_cum_km)
                leg_speed_kmh = max(20.0, leg_len_km / (leg_dur_min / 60.0))

                for sid in leg.section_ids:
                    if sid not in nearby_map:
                        continue
                    _sec, raw_proj = nearby_map[sid]
                    span = self._section_span_and_orientation(leg, sid)
                    if span is None:
                        continue
                    sec_start_rel, sec_end_rel, is_reversed = span
                    oriented_f = (1.0 - raw_proj.fraction) if is_reversed else raw_proj.fraction
                    heading_deg = (
                        (raw_proj.segment_heading_deg + 180.0) % 360.0
                        if is_reversed
                        else raw_proj.segment_heading_deg
                    )
                    point_along_rel = sec_start_rel + oriented_f * (sec_end_rel - sec_start_rel)
                    point_leg_p = max(0.0, min(1.0, point_along_rel / leg_len_km))
                    u_point = _inverse_scurve_progress(
                        point_leg_p,
                        accel_start=from_stop.is_halt,
                        decel_end=to_stop.is_halt,
                    )
                    t_cross_min = leg_dep_min + u_point * leg_dur_min
                    delta_min = t_cross_min - query_offset_min
                    if not (from_min <= delta_min <= to_min):
                        continue

                    dist_since_anchor = max(
                        0.0, (leg.start_cum_km + point_along_rel) - anchor_dist_km
                    )
                    uncertainty_km = round(
                        min(
                            leg_len_km,
                            max(0.05, base_uncertainty_km + dist_since_anchor * d_km_unc),
                        ),
                        3,
                    )
                    sigma_min = max(1.0, (uncertainty_km / leg_speed_kmh) * 60.0)
                    prob = crossing_probability(delta_min, sigma_min, from_min, to_min)
                    run_id = f"{template.train_number}:{run.start_date_ist}"
                    candidate = NearbyTrainItem(
                        run_id=run_id,
                        train_number=template.train_number,
                        start_date_ist=run.start_date_ist,
                        train_name=template.name,
                        category=template.category,
                        livery=template.livery,
                        section_id=sid,
                        direction_label=(
                            f"Towards {template.destination_code} "
                            f"({compass_direction(heading_deg)})"
                        ),
                        heading_deg=round(heading_deg, 1),
                        track_distance_m=round(raw_proj.distance_m, 1),
                        delta_min=round(delta_min, 2),
                        crossing_probability=prob,
                        confidence_tier=confidence_tier,
                        uncertainty_km=round(uncertainty_km, 3),
                        delay_min=delay_min,
                    )
                    existing = best_by_run.get(run_id)
                    if existing is None or candidate.track_distance_m < existing.track_distance_m:
                        best_by_run[run_id] = candidate

        just_passed = sorted(
            (item for item in best_by_run.values() if item.delta_min < 0.0),
            key=lambda item: abs(item.delta_min),
        )
        approaching = sorted(
            (item for item in best_by_run.values() if item.delta_min >= 0.0),
            key=lambda item: item.delta_min,
        )

        return NearbyTrainsResponse(
            query_time_ist=ts.isoformat(),
            latitude=lat,
            longitude=lon,
            radius_km=radius_km,
            from_min=from_min,
            to_min=to_min,
            nearest_section_id=nearest_sec.id,
            nearest_track_distance_m=round(nearest_proj.distance_m, 1),
            just_passed=just_passed,
            approaching=approaching,
        )
