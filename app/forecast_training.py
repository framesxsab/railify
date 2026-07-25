"""Offline deterministic forecast-baseline training; never imported by API runtime."""

from __future__ import annotations

import hashlib
import json
from statistics import median

from sklearn.ensemble import GradientBoostingRegressor  # type: ignore[import-untyped]

from app.data_contracts import (
    ForecastEvaluationDataset,
    ForecastFeatureDataset,
    ForecastFeatureSnapshot,
    ForecastModelRecord,
    ForecastModelRegistry,
    ForecastPrediction,
)

MODEL_CARD_PATH = "docs/FORECAST_MODEL_CARD.md"
GRADIENT_BOOSTING_PARAMETERS: dict[str, str | int | float | bool] = {
    "loss": "absolute_error",
    "learning_rate": 0.05,
    "n_estimators": 50,
    "max_depth": 2,
    "random_state": 0,
}


def canonical_checksum(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def mean_absolute_error(actual: list[float], predicted: list[float]) -> float:
    return sum(
        abs(value - estimate)
        for value, estimate in zip(actual, predicted, strict=True)
    ) / len(actual)


def matching_train_values(
    dataset: ForecastFeatureDataset,
    observation: ForecastFeatureSnapshot,
) -> list[float]:
    return [
        item.delay_minutes
        for item in sorted(dataset.train, key=lambda item: item.timestamp())
        if item.station_code == observation.station_code
        and item.horizon_minutes == observation.horizon_minutes
    ]


def historical_median(
    dataset: ForecastFeatureDataset,
    observation: ForecastFeatureSnapshot,
) -> float:
    values = matching_train_values(dataset, observation)
    if not values:
        values = [item.delay_minutes for item in dataset.train]
    return float(median(values))


def rolling_mean(
    dataset: ForecastFeatureDataset,
    observation: ForecastFeatureSnapshot,
) -> float:
    values = matching_train_values(dataset, observation)
    if not values:
        return historical_median(dataset, observation)
    recent = values[-3:]
    return sum(recent) / len(recent)


class FeatureEncoder:
    def __init__(self, dataset: ForecastFeatureDataset) -> None:
        self.station_codes = sorted({item.station_code for item in dataset.train})
        self.section_ids = sorted({item.section_id for item in dataset.train})
        self.zone_codes = sorted({item.zone_code for item in dataset.train})

    @staticmethod
    def category_index(value: str, choices: list[str], label: str) -> float:
        try:
            return float(choices.index(value))
        except ValueError as error:
            raise ValueError(f"holdout contains unseen {label}: {value}") from error

    def encode(self, item: ForecastFeatureSnapshot) -> list[float]:
        timestamp = item.timestamp()
        return [
            self.category_index(item.station_code, self.station_codes, "station"),
            self.category_index(item.section_id, self.section_ids, "section"),
            self.category_index(item.zone_code, self.zone_codes, "zone"),
            float(item.horizon_minutes),
            float(timestamp.hour),
            float(timestamp.weekday()),
            float(item.scheduled_stops_lookback),
            item.recent_mean_delay_minutes,
            item.adjacent_utilisation,
        ]


def train_evaluation(dataset: ForecastFeatureDataset) -> ForecastEvaluationDataset:
    encoder = FeatureEncoder(dataset)
    model = GradientBoostingRegressor(
        loss="absolute_error",
        learning_rate=0.05,
        n_estimators=50,
        max_depth=2,
        random_state=0,
    )
    model.fit(
        [encoder.encode(item) for item in dataset.train],
        [item.delay_minutes for item in dataset.train],
    )
    gradient_predictions = model.predict(
        [encoder.encode(item) for item in dataset.holdout]
    )
    predictions = [
        ForecastPrediction(
            observed_at=item.observed_at,
            station_code=item.station_code,
            section_id=item.section_id,
            horizon_minutes=item.horizon_minutes,
            historical_median=round(historical_median(dataset, item), 6),
            rolling_mean=round(rolling_mean(dataset, item), 6),
            gradient_boosting=round(max(0.0, float(gradient)), 6),
        )
        for item, gradient in zip(
            dataset.holdout,
            gradient_predictions,
            strict=True,
        )
    ]
    actual = [item.delay_minutes for item in dataset.holdout]
    median_mae = mean_absolute_error(
        actual,
        [item.historical_median for item in predictions],
    )
    candidate_scores = {
        "rolling-mean-v1": mean_absolute_error(
            actual,
            [item.rolling_mean for item in predictions],
        ),
        "gradient-boosting-v1": mean_absolute_error(
            actual,
            [item.gradient_boosting for item in predictions],
        ),
    }
    best_model_id = min(candidate_scores, key=candidate_scores.__getitem__)
    eligible = candidate_scores[best_model_id] < median_mae and not dataset.dataset.synthetic
    training_checksum = canonical_checksum(dataset.model_dump(mode="json"))
    models = [
        ForecastModelRecord(
            model_id="historical-median-v1",
            algorithm="historical_median",
            status="baseline",
            training_data_checksum=training_checksum,
            parameters={"grouping": "station_code+horizon_minutes"},
            model_card_path=MODEL_CARD_PATH,
        ),
        ForecastModelRecord(
            model_id="rolling-mean-v1",
            algorithm="rolling_mean",
            status="eligible" if eligible and best_model_id == "rolling-mean-v1" else "evaluated",
            training_data_checksum=training_checksum,
            parameters={"window": 3, "grouping": "station_code+horizon_minutes"},
            model_card_path=MODEL_CARD_PATH,
        ),
        ForecastModelRecord(
            model_id="gradient-boosting-v1",
            algorithm="gradient_boosting",
            status=(
                "eligible"
                if eligible and best_model_id == "gradient-boosting-v1"
                else "evaluated"
            ),
            training_data_checksum=training_checksum,
            parameters=GRADIENT_BOOSTING_PARAMETERS,
            model_card_path=MODEL_CARD_PATH,
        ),
    ]
    return ForecastEvaluationDataset(
        dataset=dataset.dataset,
        train=dataset.train,
        holdout=dataset.holdout,
        predictions=predictions,
        registry=ForecastModelRegistry(
            version="1.0.0",
            dataset_id=dataset.dataset.dataset.id,
            models=models,
        ),
    )
