"""Offline Phase 7 evaluation evidence; no prediction is served as operational truth."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable

from app.data_contracts import (
    ForecastEvaluationDataset,
    ForecastFeatureSnapshot,
    ForecastPrediction,
)


def mae(actual: list[float], predicted: list[float]) -> float:
    total_error = sum(
        abs(value - estimate)
        for value, estimate in zip(actual, predicted, strict=True)
    )
    return round(total_error / len(actual), 6)


def prediction_key(
    item: ForecastFeatureSnapshot | ForecastPrediction,
) -> tuple[str, str, str, int]:
    return (
        item.observed_at,
        item.station_code,
        item.section_id,
        item.horizon_minutes,
    )


class ForecastEvaluation:
    def __init__(self, dataset: ForecastEvaluationDataset) -> None:
        self.dataset = dataset
        self.predictions = {
            prediction_key(item): item for item in self.dataset.predictions
        }

    def values(
        self,
        observations: list[ForecastFeatureSnapshot],
        field: str,
    ) -> list[float]:
        return [
            float(getattr(self.predictions[prediction_key(item)], field))
            for item in observations
        ]

    def metrics_for(
        self,
        observations: list[ForecastFeatureSnapshot],
    ) -> dict[str, float]:
        actual = [item.delay_minutes for item in observations]
        return {
            "historical_median_mae": mae(
                actual,
                self.values(observations, "historical_median"),
            ),
            "rolling_mean_mae": mae(
                actual,
                self.values(observations, "rolling_mean"),
            ),
            "gradient_boosting_mae": mae(
                actual,
                self.values(observations, "gradient_boosting"),
            ),
        }

    def grouped_metrics(
        self,
        key: Callable[[ForecastFeatureSnapshot], str | int],
        label: str,
    ) -> list[dict[str, str | int | float]]:
        groups: dict[str | int, list[ForecastFeatureSnapshot]] = defaultdict(list)
        for observation in self.dataset.holdout:
            groups[key(observation)].append(observation)
        return [
            {label: group, **self.metrics_for(observations)}
            for group, observations in sorted(groups.items(), key=lambda item: item[0])
        ]

    def calibration_bins(self, candidate_field: str) -> list[dict[str, int | float]]:
        groups: dict[int, list[tuple[float, float]]] = defaultdict(list)
        for observation in self.dataset.holdout:
            prediction = float(
                getattr(self.predictions[prediction_key(observation)], candidate_field)
            )
            lower_bound = int(prediction // 5) * 5
            groups[lower_bound].append((prediction, observation.delay_minutes))
        return [
            {
                "lower_bound_minutes": lower_bound,
                "upper_bound_minutes": lower_bound + 5,
                "count": len(values),
                "mean_prediction_minutes": round(
                    sum(prediction for prediction, _ in values) / len(values),
                    6,
                ),
                "mean_actual_minutes": round(
                    sum(actual for _, actual in values) / len(values),
                    6,
                ),
                "mae": mae(
                    [actual for _, actual in values],
                    [prediction for prediction, _ in values],
                ),
            }
            for lower_bound, values in sorted(groups.items())
        ]

    def summary(self) -> dict[str, object]:
        metrics = self.metrics_for(self.dataset.holdout)
        candidates = {
            "rolling-mean-v1": metrics["rolling_mean_mae"],
            "gradient-boosting-v1": metrics["gradient_boosting_mae"],
        }
        candidate = min(candidates, key=candidates.__getitem__)
        candidate_field = (
            "gradient_boosting"
            if candidate == "gradient-boosting-v1"
            else "rolling_mean"
        )
        metric_gate_passed = candidates[candidate] < metrics["historical_median_mae"]
        if self.dataset.dataset.synthetic:
            release_status = "not_released"
            reason = (
                "The metric gate is fixture-only; synthetic data cannot release a model."
            )
        elif metric_gate_passed:
            release_status = "eligible_for_review"
            reason = (
                "Candidate beats historical median and is eligible for approval review; "
                "it is not automatically deployed."
            )
        else:
            release_status = "not_released"
            reason = "Candidate does not beat historical median on the held-out period."
        registry = self.dataset.registry
        return {
            "dataset_id": self.dataset.dataset.dataset.id,
            "dataset_version": self.dataset.dataset.version,
            "candidate": candidate,
            "release_status": release_status,
            "metric_gate_passed": metric_gate_passed,
            "reason": reason,
            "metrics": {
                **metrics,
                "holdout_count": len(self.dataset.holdout),
            },
            "by_zone": self.grouped_metrics(
                lambda observation: observation.zone_code,
                "zone_code",
            ),
            "by_horizon": self.grouped_metrics(
                lambda observation: observation.horizon_minutes,
                "horizon_minutes",
            ),
            "calibration": self.calibration_bins(candidate_field),
            "registry": {
                "version": registry.version,
                "active_model_id": registry.active_model_id,
                "previous_model_id": registry.previous_model_id,
                "models": [
                    {
                        "model_id": model.model_id,
                        "algorithm": model.algorithm,
                        "status": model.status,
                        "training_data_checksum": model.training_data_checksum,
                        "model_card_path": model.model_card_path,
                    }
                    for model in registry.models
                ],
            },
            "limitation": (
                "Synthetic hourly feature evaluation only; no forecast or model "
                "artifact is served to users."
            ),
        }
