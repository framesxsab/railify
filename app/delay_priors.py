"""3-tier hierarchical historical delay priors with p50/p90 fog-spread uncertainty."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field

from app.radar_contracts import (
    PriorTier,
    RunEvent,
    TrainCategory,
    TrainRouteLeg,
    TrainTemplate,
)

IST = timezone(timedelta(hours=5, minutes=30))


def hour_bucket_ist(dt: datetime) -> int:
    """Bucket an IST timestamp into 8 three-hour windows (0..7)."""

    return dt.astimezone(IST).hour // 3


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]))


class DelayPrior(BaseModel):
    """Resolved historical delay distribution for a train/category/corridor bucket."""

    p50_delay_min: float
    p90_delay_min: float
    sample_count: int = Field(ge=1)
    prior_tier: PriorTier
    section_id: str
    hour_bucket: int = Field(ge=0, le=7)


class DelayPriorEngine:
    """3-tier hierarchical fallback: (train, sec, hr) -> (category, sec, hr) -> (sec, hr)."""

    def __init__(
        self,
        *,
        min_train_samples: int = 5,
        min_category_samples: int = 3,
        min_corridor_samples: int = 1,
    ) -> None:
        self.min_train_samples = min_train_samples
        self.min_category_samples = min_category_samples
        self.min_corridor_samples = min_corridor_samples
        self._by_train: dict[tuple[str, str, int], list[float]] = defaultdict(list)
        self._by_category: dict[tuple[TrainCategory, str, int], list[float]] = defaultdict(list)
        self._by_corridor: dict[tuple[str, int], list[float]] = defaultdict(list)

    def add_observation(
        self,
        train_number: str,
        train_category: TrainCategory,
        section_id: str,
        hour_bucket: int,
        delay_min: float,
    ) -> None:
        val = float(delay_min)
        self._by_train[(train_number, section_id, hour_bucket)].append(val)
        self._by_category[(train_category, section_id, hour_bucket)].append(val)
        self._by_corridor[(section_id, hour_bucket)].append(val)

    def ingest_run_events(
        self,
        events: Sequence[RunEvent],
        templates: Mapping[str, TrainTemplate],
        legs_by_train: Mapping[str, Mapping[tuple[int, int], TrainRouteLeg]],
    ) -> int:
        ingested = 0
        for ev in events:
            tpl = templates.get(ev.train_number)
            legs = legs_by_train.get(ev.train_number)
            if tpl is None or not legs:
                continue
            bucket = hour_bucket_ist(ev.observed_dt())
            matched_sections: list[str] = []
            for leg in legs.values():
                if leg.to_code == ev.station_code:
                    matched_sections.extend(leg.section_ids)
            if not matched_sections:
                for leg in legs.values():
                    if leg.from_code == ev.station_code:
                        matched_sections.extend(leg.section_ids)
            for sid in dict.fromkeys(matched_sections):
                self.add_observation(ev.train_number, tpl.category, sid, bucket, ev.delay_min)
                ingested += 1
        return ingested

    def lookup(
        self,
        train_number: str,
        train_category: TrainCategory,
        section_id: str,
        hour_bucket: int,
    ) -> DelayPrior | None:
        train_samples = self._by_train.get((train_number, section_id, hour_bucket))
        if train_samples and len(train_samples) >= self.min_train_samples:
            ordered = sorted(train_samples)
            p50 = _percentile(ordered, 50.0)
            p90 = max(p50, _percentile(ordered, 90.0))
            return DelayPrior(
                p50_delay_min=round(p50, 2),
                p90_delay_min=round(p90, 2),
                sample_count=len(ordered),
                prior_tier="train_section_hour",
                section_id=section_id,
                hour_bucket=hour_bucket,
            )

        cat_samples = self._by_category.get((train_category, section_id, hour_bucket))
        if cat_samples and len(cat_samples) >= self.min_category_samples:
            ordered = sorted(cat_samples)
            p50 = _percentile(ordered, 50.0)
            p90 = max(p50, _percentile(ordered, 90.0))
            return DelayPrior(
                p50_delay_min=round(p50, 2),
                p90_delay_min=round(p90, 2),
                sample_count=len(ordered),
                prior_tier="category_section_hour",
                section_id=section_id,
                hour_bucket=hour_bucket,
            )

        corr_samples = self._by_corridor.get((section_id, hour_bucket))
        if corr_samples and len(corr_samples) >= self.min_corridor_samples:
            ordered = sorted(corr_samples)
            p50 = _percentile(ordered, 50.0)
            p90 = max(p50, _percentile(ordered, 90.0))
            return DelayPrior(
                p50_delay_min=round(p50, 2),
                p90_delay_min=round(p90, 2),
                sample_count=len(ordered),
                prior_tier="corridor_section_hour",
                section_id=section_id,
                hour_bucket=hour_bucket,
            )

        return None
