"""Fixture-only Phase 7 baseline evaluation; predictions are never operational truth."""

from __future__ import annotations

from collections import defaultdict
from statistics import median

from app.data_contracts import ForecastEvaluationDataset, ForecastObservation


def mae(actual: list[float], predicted: list[float]) -> float:
    total_error = sum(
        abs(value - estimate) for value, estimate in zip(actual, predicted, strict=True)
    )
    return round(total_error / len(actual), 6)


class ForecastEvaluation:
    def __init__(self, dataset: ForecastEvaluationDataset) -> None:
        self.dataset = dataset

    def _median_for(self, observation: ForecastObservation) -> float:
        values = [
            item.delay_minutes
            for item in self.dataset.train
            if item.station_code == observation.station_code
            and item.horizon_minutes == observation.horizon_minutes
        ]
        return float(median(values or [item.delay_minutes for item in self.dataset.train]))

    def _rolling_mean_for(self, observation: ForecastObservation) -> float:
        values = [
            item.delay_minutes
            for item in self.dataset.train
            if item.station_code == observation.station_code
            and item.horizon_minutes == observation.horizon_minutes
        ]
        return sum(values[-3:]) / len(values[-3:]) if values else self._median_for(observation)

    def summary(self) -> dict[str, object]:
        actual = [item.delay_minutes for item in self.dataset.holdout]
        median_predictions = [self._median_for(item) for item in self.dataset.holdout]
        candidate_predictions = [self._rolling_mean_for(item) for item in self.dataset.holdout]
        baseline_mae = mae(actual, median_predictions)
        candidate_mae = mae(actual, candidate_predictions)
        released = candidate_mae < baseline_mae
        by_zone: dict[str, list[int]] = defaultdict(list)
        for index, item in enumerate(self.dataset.holdout):
            by_zone[item.zone_code].append(index)
        return {
            "dataset_id": self.dataset.dataset.dataset.id,
            "dataset_version": self.dataset.dataset.version,
            "candidate": "rolling-mean-v1",
            "release_status": "candidate" if released else "not_released",
            "reason": (
                "Candidate beats historical median on this holdout fixture."
                if released
                else "Candidate does not beat historical median on this holdout fixture."
            ),
            "metrics": {
                "historical_median_mae": baseline_mae,
                "rolling_mean_mae": candidate_mae,
                "holdout_count": len(actual),
            },
            "by_zone": [
                {
                    "zone_code": zone,
                    "historical_median_mae": mae(
                        [actual[index] for index in indices],
                        [median_predictions[index] for index in indices],
                    ),
                    "rolling_mean_mae": mae(
                        [actual[index] for index in indices],
                        [candidate_predictions[index] for index in indices],
                    ),
                }
                for zone, indices in sorted(by_zone.items())
            ],
            "limitation": "Synthetic fixture evaluation only; no forecast is served to users.",
        }
