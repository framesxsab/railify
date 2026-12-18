"""Anti-spoofed crowd-sighting ingestion with geo-fence, plausibility gate, and corroboration."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.geometry import project_point_onto_polyline
from app.persistence import CrowdSightingRow
from app.radar_contracts import ConfidenceTier, CrowdSighting, TrainRouteLeg
from app.radar_engine import (
    CROWD_CORROBORATION_WINDOW_MIN,
    CROWD_SIGHTING_TTL_MIN,
    IST,
    RadarEngine,
    _inverse_scurve_progress,
    _project_stop_times,
    _scurve_progress,
)

MAX_GEOFENCE_METERS = 1500.0
MAX_PLAUSIBLE_TEMPORAL_DIFF_MIN = 45.0
MAX_PLAUSIBLE_SPATIAL_DIFF_KM = 60.0


class SightingRateLimitError(RuntimeError):
    """Raised when a device or IP exceeds the crowd-sighting rate limit."""

    def __init__(
        self, retry_after_seconds: int, detail: str = "sighting rate limit exceeded"
    ) -> None:
        super().__init__(detail)
        self.retry_after_seconds = retry_after_seconds


class SightingGeofenceError(ValueError):
    """Raised when a sighting is more than 1500 m from the train's route polyline."""

    def __init__(self, distance_to_track_m: float) -> None:
        super().__init__(
            f"sighting is {distance_to_track_m:.0f} m from the train track (max 1500 m)"
        )
        self.distance_to_track_m = distance_to_track_m


class SightingRunNotFoundError(LookupError):
    """Raised when the referenced train run does not exist."""


class CrowdSightingRequest(BaseModel):
    train_number: str = Field(pattern=r"^\d{5}$")
    start_date_ist: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    device_id: str = Field(min_length=4, max_length=128)
    observed_at: str | None = None


class CrowdSightingResponse(BaseModel):
    sighting_id: str
    status: Literal["accepted", "quarantined"]
    accepted: bool
    quarantine_reason: str | None = None
    run_id: str
    distance_to_track_m: float
    spatial_diff_km: float | None = None
    temporal_diff_min: float | None = None
    corroborating_devices: int = Field(ge=0)
    corroborated: bool
    effective_confidence_tier: ConfidenceTier | None = None
    effective_uncertainty_km: float | None = None
    ttl_minutes: int
    message: str


class SightingRateLimiter:
    """Bounded per-device-hash and per-IP sliding-window rate limiter."""

    def __init__(
        self,
        *,
        window_seconds: int = 600,
        max_per_device: int = 6,
        max_per_ip: int = 12,
        max_keys: int = 10_000,
    ) -> None:
        self.window_seconds = window_seconds
        self.max_per_device = max_per_device
        self.max_per_ip = max_per_ip
        self.max_keys = max_keys
        self._lock = threading.Lock()
        self._device_windows: OrderedDict[str, deque[float]] = OrderedDict()
        self._ip_windows: OrderedDict[str, deque[float]] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._device_windows.clear()
            self._ip_windows.clear()

    def _get_window(
        self,
        store: OrderedDict[str, deque[float]],
        key: str,
        now: float,
    ) -> deque[float]:
        win = store.get(key)
        if win is not None:
            store.move_to_end(key)
        else:
            if len(store) >= self.max_keys:
                store.popitem(last=False)
            win = deque()
            store[key] = win
        cutoff = now - self.window_seconds
        while win and win[0] <= cutoff:
            win.popleft()
        return win

    def check_and_record(
        self,
        device_hash: str,
        client_ip_hash: str,
        *,
        now: float | None = None,
    ) -> None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            dev_win = self._get_window(self._device_windows, device_hash, ts)
            if len(dev_win) >= self.max_per_device:
                retry = max(1, int(dev_win[0] + self.window_seconds - ts) + 1)
                raise SightingRateLimitError(retry, "device sighting rate limit exceeded")

            ip_win = self._get_window(self._ip_windows, client_ip_hash, ts)
            if len(ip_win) >= self.max_per_ip:
                retry = max(1, int(ip_win[0] + self.window_seconds - ts) + 1)
                raise SightingRateLimitError(retry, "IP sighting rate limit exceeded")

            dev_win.append(ts)
            ip_win.append(ts)


class CrowdSightingService:
    """Validates, gate-checks, corroborates, and persists crowd train sightings."""

    def __init__(
        self,
        radar_engine: RadarEngine,
        *,
        rate_limiter: SightingRateLimiter | None = None,
        hash_salt: str | None = None,
    ) -> None:
        self.radar_engine = radar_engine
        self.rate_limiter = rate_limiter or SightingRateLimiter()
        self._hash_salt = hash_salt or os.getenv("RAILIFY_SIGHTING_HASH_SALT", "railify-phase3")
        self.audit_records: list[CrowdSighting] = []

    def hash_identifier(self, raw_value: str) -> str:
        return hashlib.sha256(f"{self._hash_salt}:{raw_value}".encode()).hexdigest()

    def _project_onto_train_route(
        self,
        train_number: str,
        lon: float,
        lat: float,
    ) -> tuple[TrainRouteLeg, float, float]:
        legs = self.radar_engine.get_train_legs(train_number)
        if not legs:
            raise SightingRunNotFoundError(f"no route legs found for train {train_number}")

        best_leg: TrainRouteLeg | None = None
        best_dist_m = float("inf")
        best_along_km = 0.0

        for leg in legs.values():
            proj = project_point_onto_polyline(
                lon,
                lat,
                leg.coordinates,
                vertex_cum_km=leg.vertex_cum_km,
            )
            if proj.distance_m < best_dist_m:
                best_dist_m = proj.distance_m
                best_leg = leg
                best_along_km = leg.start_cum_km + proj.along_km

        assert best_leg is not None
        return best_leg, best_dist_m, best_along_km

    def _persist_row(
        self,
        db_engine: Engine | None,
        sighting: CrowdSighting,
        client_ip_hash: str,
    ) -> None:
        if db_engine is None:
            return
        with Session(db_engine) as session, session.begin():
            session.add(
                CrowdSightingRow(
                    id=sighting.id,
                    train_number=sighting.train_number,
                    start_date_ist=sighting.start_date_ist,
                    latitude=sighting.latitude,
                    longitude=sighting.longitude,
                    distance_to_track_m=sighting.distance_to_track_m,
                    along_track_km=sighting.along_track_km,
                    observed_at=sighting.observed_at,
                    device_hash=sighting.device_hash,
                    client_ip_hash=client_ip_hash,
                    accepted=sighting.accepted,
                    quarantine_reason=sighting.quarantine_reason,
                )
            )

    def submit_sighting(
        self,
        req: CrowdSightingRequest,
        client_ip: str,
        *,
        db_engine: Engine | None = None,
    ) -> CrowdSightingResponse:
        device_hash = self.hash_identifier(req.device_id)
        ip_hash = self.hash_identifier(client_ip)
        self.rate_limiter.check_and_record(device_hash, ip_hash)

        run = next(
            (
                r
                for r in self.radar_engine.runs.get(req.train_number, ())
                if r.start_date_ist == req.start_date_ist
            ),
            None,
        )
        template = self.radar_engine.templates.get(req.train_number)
        stops = self.radar_engine.stops.get(req.train_number)
        if run is None or template is None or not stops or run.status == "cancelled":
            raise SightingRunNotFoundError(
                f"train run {req.train_number}:{req.start_date_ist} not found"
            )

        if req.observed_at:
            try:
                parsed_obs = datetime.fromisoformat(req.observed_at)
            except ValueError as exc:
                raise ValueError("observed_at must be a valid ISO-8601 timestamp") from exc
            observed_ist = (
                parsed_obs.replace(tzinfo=IST)
                if parsed_obs.tzinfo is None
                else parsed_obs.astimezone(IST)
            )
        else:
            observed_ist = self.radar_engine.reference_time_ist

        # Gate 1: Server-side track geo-fence (never trust client distance)
        matched_leg, dist_to_track_m, along_track_km = self._project_onto_train_route(
            req.train_number, req.longitude, req.latitude
        )
        if dist_to_track_m > MAX_GEOFENCE_METERS:
            raise SightingGeofenceError(dist_to_track_m)

        # Gate 2: Spatio-temporal plausibility check against schedule/live envelope
        start_day_ist = datetime.fromisoformat(f"{req.start_date_ist}T00:00:00+05:30")
        observed_offset_min = (observed_ist - start_day_ist).total_seconds() / 60.0

        from_stop = next(s for s in stops if s.seq == matched_leg.from_seq)
        to_stop = next(s for s in stops if s.seq == matched_leg.to_seq)
        leg_len_km = max(0.05, matched_leg.end_cum_km - matched_leg.start_cum_km)
        leg_p = max(0.0, min(1.0, (along_track_km - matched_leg.start_cum_km) / leg_len_km))
        u_point = _inverse_scurve_progress(
            leg_p, accel_start=from_stop.is_halt, decel_end=to_stop.is_halt
        )

        sched_dep = from_stop.dep_offset_min or from_stop.arr_offset_min or 0
        sched_arr = to_stop.arr_offset_min or to_stop.dep_offset_min or sched_dep
        scheduled_crossing_min = sched_dep + u_point * max(0.0, sched_arr - sched_dep)

        baseline_detail = self.radar_engine.train_position(
            req.train_number,
            req.start_date_ist,
            observed_ist,
            include_crowd_sightings=False,
        )
        if baseline_detail is not None:
            b_pos = baseline_detail.position
            proj_stops = _project_stop_times(
                stops,
                b_pos.position_basis.last_station,
                b_pos.delay_min,
            )
            # Expected along_track_km of the baseline train at observed_ist
            b_leg = self.radar_engine.get_train_legs(req.train_number)[
                (b_pos.leg_seq, b_pos.leg_seq + 1)
            ]
            expected_along_km = b_leg.start_cum_km + b_pos.progress * (
                b_leg.end_cum_km - b_leg.start_cum_km
            )
            from_idx = next(i for i, s in enumerate(stops) if s.seq == matched_leg.from_seq)
            to_idx = next(i for i, s in enumerate(stops) if s.seq == matched_leg.to_seq)
            proj_dep = proj_stops[from_idx][1] or proj_stops[from_idx][0] or float(sched_dep)
            proj_arr = proj_stops[to_idx][0] or proj_stops[to_idx][1] or float(sched_arr)
            expected_crossing_min = proj_dep + u_point * max(0.0, proj_arr - proj_dep)
        else:
            # Outside active schedule/live window: compare against schedule baseline
            expected_crossing_min = scheduled_crossing_min
            first_dep = stops[0].dep_offset_min or stops[0].arr_offset_min or 0
            last_arr = stops[-1].arr_offset_min or stops[-1].dep_offset_min or first_dep
            if observed_offset_min < first_dep:
                expected_along_km = 0.0
            elif observed_offset_min > last_arr:
                expected_along_km = stops[-1].dist_km
            else:
                # Linearly interpolate along schedule if needed
                u_all = (observed_offset_min - first_dep) / max(1.0, last_arr - first_dep)
                p_all, _ = _scurve_progress(u_all, accel_start=True, decel_end=True)
                expected_along_km = p_all * stops[-1].dist_km

        temporal_diff_min = abs(observed_offset_min - expected_crossing_min)
        spatial_diff_km = abs(along_track_km - expected_along_km)
        run_id = f"{req.train_number}:{req.start_date_ist}"
        sighting_id = f"sight-{uuid4().hex[:16]}"
        implied_delay = max(-60, min(1440, round(observed_offset_min - scheduled_crossing_min)))

        if (
            temporal_diff_min > MAX_PLAUSIBLE_TEMPORAL_DIFF_MIN
            or spatial_diff_km > MAX_PLAUSIBLE_SPATIAL_DIFF_KM
        ):
            quarantined = CrowdSighting(
                id=sighting_id,
                train_number=req.train_number,
                start_date_ist=req.start_date_ist,
                latitude=req.latitude,
                longitude=req.longitude,
                distance_to_track_m=round(dist_to_track_m, 2),
                along_track_km=round(along_track_km, 3),
                implied_delay_min=implied_delay,
                observed_at=observed_ist.isoformat(),
                device_hash=device_hash,
                accepted=False,
                quarantine_reason="spatio_temporal_implausible",
            )
            self.audit_records.append(quarantined)
            self._persist_row(db_engine, quarantined, ip_hash)
            return CrowdSightingResponse(
                sighting_id=sighting_id,
                status="quarantined",
                accepted=False,
                quarantine_reason="spatio_temporal_implausible",
                run_id=run_id,
                distance_to_track_m=round(dist_to_track_m, 1),
                spatial_diff_km=round(spatial_diff_km, 2),
                temporal_diff_min=round(temporal_diff_min, 1),
                corroborating_devices=0,
                corroborated=False,
                effective_confidence_tier=(
                    baseline_detail.position.confidence_tier if baseline_detail else None
                ),
                effective_uncertainty_km=(
                    baseline_detail.position.uncertainty_km if baseline_detail else None
                ),
                ttl_minutes=0,
                message=(
                    f"Sighting quarantined: {spatial_diff_km:.1f} km / "
                    f"{temporal_diff_min:.0f} min outside plausible envelope."
                ),
            )

        accepted_sighting = CrowdSighting(
            id=sighting_id,
            train_number=req.train_number,
            start_date_ist=req.start_date_ist,
            latitude=req.latitude,
            longitude=req.longitude,
            distance_to_track_m=round(dist_to_track_m, 2),
            along_track_km=round(along_track_km, 3),
            implied_delay_min=implied_delay,
            observed_at=observed_ist.isoformat(),
            device_hash=device_hash,
            accepted=True,
            quarantine_reason=None,
        )
        self.audit_records.append(accepted_sighting)
        self.radar_engine.add_crowd_sighting(accepted_sighting)
        self._persist_row(db_engine, accepted_sighting, ip_hash)

        recent_devices = {
            s.device_hash
            for s in self.radar_engine.accepted_sightings_for(req.train_number, req.start_date_ist)
            if 0.0
            <= (observed_ist - s.observed_dt().astimezone(IST)).total_seconds()
            <= CROWD_CORROBORATION_WINDOW_MIN * 60.0
        }
        corroborating_devices = len(recent_devices)
        corroborated = corroborating_devices >= 2

        updated_detail = self.radar_engine.train_position(
            req.train_number,
            req.start_date_ist,
            observed_ist,
            include_crowd_sightings=True,
        )
        eff_tier: ConfidenceTier = (
            updated_detail.position.confidence_tier if updated_detail else "crowd_spotted"
        )
        eff_unc = (
            updated_detail.position.uncertainty_km
            if updated_detail
            else (0.2 if corroborated else 0.5)
        )

        msg = (
            f"Sighting corroborated by {corroborating_devices} devices; "
            f"locked at ±{eff_unc:.2f} km for {int(CROWD_SIGHTING_TTL_MIN)} min."
            if corroborated
            else (
                f"Sighting accepted (±{eff_unc:.2f} km for {int(CROWD_SIGHTING_TTL_MIN)} min). "
                "Awaiting second device to tighten to 0.2 km."
            )
        )

        return CrowdSightingResponse(
            sighting_id=sighting_id,
            status="accepted",
            accepted=True,
            quarantine_reason=None,
            run_id=run_id,
            distance_to_track_m=round(dist_to_track_m, 1),
            spatial_diff_km=round(spatial_diff_km, 2),
            temporal_diff_min=round(temporal_diff_min, 1),
            corroborating_devices=corroborating_devices,
            corroborated=corroborated,
            effective_confidence_tier=eff_tier,
            effective_uncertainty_km=eff_unc,
            ttl_minutes=int(CROWD_SIGHTING_TTL_MIN),
            message=msg,
        )
