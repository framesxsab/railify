"""Live ripple-delay propagation across trunk corridors without mutating static graph weights."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from app.radar_contracts import ActiveTrainDescriptor
from app.radar_engine import IST

if TYPE_CHECKING:
    from app.radar_engine import RadarEngine


class RippleAffectedTrain(BaseModel):
    """Downstream train queued behind a delayed or stalled leader on the same trunk section."""

    run_id: str
    train_number: str
    name: str
    direction: str
    current_section_id: str
    headway_gap_min: float
    projected_ripple_delay_min: int = Field(ge=1)
    reason: str


class SectionRippleReport(BaseModel):
    """Projected headway ripple report for a single corridor section."""

    section_id: str
    query_time_ist: str
    risk_level: Literal["none", "low", "moderate", "high"]
    trigger_trains: list[str]
    affected_trains: list[RippleAffectedTrain]
    max_projected_ripple_min: int = Field(ge=0)
    downstream_sections: list[str]
    summary: str


def _section_span_in_leg(train: ActiveTrainDescriptor, section_id: str) -> tuple[float, float]:
    n = len(train.section_ids)
    if n <= 1:
        return 0.0, 1.0
    idx = train.section_ids.index(section_id)
    return idx / n, (idx + 1) / n


def _downstream_sections_for_train(
    train: ActiveTrainDescriptor,
    section_id: str,
    engine: RadarEngine,
) -> list[str]:
    result: list[str] = []
    if section_id in train.section_ids:
        idx = train.section_ids.index(section_id)
        result.extend(train.section_ids[idx + 1 :])
    legs = engine.get_train_legs(train.train_number)
    for (from_seq, _to_seq), leg in sorted(legs.items()):
        if from_seq > train.leg_seq:
            result.extend(leg.section_ids)
            break
    return list(dict.fromkeys(sid for sid in result if sid != section_id))


def compute_section_ripple(
    section_id: str,
    engine: RadarEngine,
    query_ts_ist: datetime | None = None,
    *,
    min_headway_min: float = 8.0,
    delay_threshold_min: int = 15,
    stall_speed_kmh: float = 15.0,
    active_trains: Sequence[ActiveTrainDescriptor] | None = None,
) -> SectionRippleReport:
    """Compute queued headway ripple delay along a section without mutating graph weights."""

    ts = (query_ts_ist or engine.reference_time_ist).astimezone(IST)
    trains = list(active_trains) if active_trains is not None else engine.active_trains(ts)

    grouped: dict[str, list[tuple[float, datetime, ActiveTrainDescriptor]]] = defaultdict(list)
    for train in trains:
        if section_id not in train.section_ids:
            continue
        sec_start, sec_end = _section_span_in_leg(train, section_id)
        if train.progress > sec_end + 1e-6:
            continue
        sec_p = (
            (train.progress - sec_start) / max(sec_end - sec_start, 1e-6)
        )
        t0 = datetime.fromisoformat(train.t0_iso).astimezone(IST)
        t1 = datetime.fromisoformat(train.t1_iso).astimezone(IST)
        exit_ts = t0 + (t1 - t0) * sec_end
        direction = f"{train.from_code}->{train.to_code}"
        grouped[direction].append((sec_p, exit_ts, train))

    trigger_trains: list[str] = []
    affected_trains: list[RippleAffectedTrain] = []
    downstream: list[str] = []

    for direction, items in sorted(grouped.items()):
        # Sort front-to-back along the section (highest sec_p is furthest ahead)
        items.sort(key=lambda item: (-item[0], item[1]))
        effective_leader_exit: datetime | None = None
        leader_congested = False
        leader_train_num = ""

        for _sec_p, exit_ts, train in items:
            is_delayed_or_stalled = (
                train.delay_min >= delay_threshold_min
                or (train.speed_kmh > 0.0 and train.speed_kmh < stall_speed_kmh)
                or (train.speed_kmh == 0.0 and train.delay_min >= 5)
            )
            if is_delayed_or_stalled:
                trigger_trains.append(train.run_id)
                downstream.extend(_downstream_sections_for_train(train, section_id, engine))

            if leader_congested and effective_leader_exit is not None:
                gap_min = (exit_ts - effective_leader_exit).total_seconds() / 60.0
                ripple_delay = 0
                if gap_min < min_headway_min:
                    ripple_delay = max(1, math.ceil(min_headway_min - gap_min))
                    reason = (
                        f"Headway {gap_min:.1f}m < {min_headway_min:.0f}m behind "
                        f"{leader_train_num}"
                    )
                elif gap_min < min_headway_min * 2.0:
                    ripple_delay = max(1, round((min_headway_min * 2.0 - gap_min) * 0.35))
                    reason = (
                        f"Caution-aspect spacing ({gap_min:.1f}m) behind "
                        f"delayed {leader_train_num}"
                    )
                else:
                    reason = ""

                if ripple_delay > 0:
                    affected_trains.append(
                        RippleAffectedTrain(
                            run_id=train.run_id,
                            train_number=train.train_number,
                            name=train.name,
                            direction=direction,
                            current_section_id=train.section_id,
                            headway_gap_min=round(gap_min, 1),
                            projected_ripple_delay_min=ripple_delay,
                            reason=reason,
                        )
                    )
                    downstream.extend(_downstream_sections_for_train(train, section_id, engine))
                    effective_leader_exit = exit_ts + timedelta(minutes=ripple_delay)
                    leader_congested = True
                    leader_train_num = train.train_number
                    continue

            if is_delayed_or_stalled:
                leader_congested = True
                leader_train_num = train.train_number
                effective_leader_exit = exit_ts
            elif not leader_congested:
                effective_leader_exit = exit_ts
                leader_train_num = train.train_number

    max_ripple = max((a.projected_ripple_delay_min for a in affected_trains), default=0)
    if max_ripple >= 15 or len(affected_trains) >= 3:
        risk_level: Literal["none", "low", "moderate", "high"] = "high"
    elif max_ripple >= 5 or len(affected_trains) >= 1:
        risk_level = "moderate"
    elif trigger_trains:
        risk_level = "low"
    else:
        risk_level = "none"

    dedup_downstream = list(dict.fromkeys(downstream))
    if risk_level == "none":
        summary = f"No ripple queue detected on {section_id}."
    elif affected_trains:
        summary = (
            f"{len(affected_trains)} follower(s) queued behind "
            f"{', '.join(trigger_trains)}; max projected ripple +{max_ripple}m."
        )
    else:
        summary = (
            f"Delayed leader(s) {', '.join(trigger_trains)} active on {section_id}; "
            "no follower headway conflict."
        )

    return SectionRippleReport(
        section_id=section_id,
        query_time_ist=ts.isoformat(),
        risk_level=risk_level,
        trigger_trains=trigger_trains,
        affected_trains=affected_trains,
        max_projected_ripple_min=max_ripple,
        downstream_sections=dedup_downstream,
        summary=summary,
    )


def compute_all_section_ripples(
    engine: RadarEngine,
    query_ts_ist: datetime | None = None,
    *,
    min_headway_min: float = 8.0,
    active_trains: Sequence[ActiveTrainDescriptor] | None = None,
) -> dict[str, SectionRippleReport]:
    """Compute ripple reports for all sections currently occupied by active trains."""

    ts = (query_ts_ist or engine.reference_time_ist).astimezone(IST)
    trains = list(active_trains) if active_trains is not None else engine.active_trains(ts)
    trains_by_section: dict[str, list[ActiveTrainDescriptor]] = defaultdict(list)
    for train in trains:
        for sid in train.section_ids:
            trains_by_section[sid].append(train)
    return {
        sid: compute_section_ripple(
            sid,
            engine,
            ts,
            min_headway_min=min_headway_min,
            active_trains=sec_trains,
        )
        for sid, sec_trains in sorted(trains_by_section.items())
    }
