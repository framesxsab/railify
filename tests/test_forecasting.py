from pathlib import Path

import pytest
from pydantic import ValidationError

from app.data_contracts import (
    ForecastFeatureDataset,
    ForecastModelRegistry,
    load_forecast_evaluation,
    load_forecast_features,
)
from app.forecast_training import train_evaluation
from app.forecasting import ForecastEvaluation
from app.model_registry import (
    ModelRegistryError,
    promote_model,
    rollback_model,
)

EVALUATION_PATH = Path("data/demo/north-central-forecast-evaluation.v2.json")
FEATURE_PATH = Path("data/demo/north-central-forecast-features.v2.json")


def test_gradient_boosting_beats_baseline_but_synthetic_fixture_is_not_released() -> None:
    summary = ForecastEvaluation(load_forecast_evaluation(EVALUATION_PATH)).summary()

    assert summary["candidate"] == "gradient-boosting-v1"
    assert summary["release_status"] == "not_released"
    assert summary["metric_gate_passed"] is True
    assert summary["metrics"] == {
        "historical_median_mae": 0.5,
        "rolling_mean_mae": 0.5,
        "gradient_boosting_mae": 0.280468,
        "holdout_count": 8,
    }
    assert summary["by_horizon"] == [
        {
            "horizon_minutes": 30,
            "historical_median_mae": 0.5,
            "rolling_mean_mae": 0.5,
            "gradient_boosting_mae": 0.157129,
        },
        {
            "horizon_minutes": 60,
            "historical_median_mae": 0.5,
            "rolling_mean_mae": 0.5,
            "gradient_boosting_mae": 0.403806,
        },
    ]
    assert len(summary["calibration"]) == 2
    assert "no forecast" in str(summary["limitation"])


def test_checked_in_evaluation_is_reproducible_from_hourly_features() -> None:
    expected = load_forecast_evaluation(EVALUATION_PATH)

    rebuilt = train_evaluation(load_forecast_features(FEATURE_PATH))

    assert rebuilt.model_dump(mode="json") == expected.model_dump(mode="json")


def test_feature_dataset_rejects_temporal_leakage() -> None:
    features = load_forecast_features(FEATURE_PATH)

    with pytest.raises(ValidationError, match="holdout must start after"):
        ForecastFeatureDataset(
            dataset=features.dataset,
            train=features.train,
            holdout=[
                features.holdout[0].model_copy(
                    update={"observed_at": "2026-07-01T05:00:00Z"}
                ),
                *features.holdout[1:],
            ],
        )


def test_registry_promotion_and_rollback_are_immutable_and_approved() -> None:
    registry = load_forecast_evaluation(EVALUATION_PATH).registry
    models = [
        model.model_copy(
            update={
                "status": (
                    "active"
                    if model.model_id == "rolling-mean-v1"
                    else "eligible"
                    if model.model_id == "gradient-boosting-v1"
                    else model.status
                )
            }
        )
        for model in registry.models
    ]
    active = ForecastModelRegistry.model_validate(
        registry.model_copy(
            update={
                "active_model_id": "rolling-mean-v1",
                "approval_reference": "IR-MODEL-1",
                "models": models,
            }
        ).model_dump()
    )

    promoted = promote_model(
        active,
        model_id="gradient-boosting-v1",
        approval_reference="IR-MODEL-2",
    )
    rolled_back = rollback_model(
        promoted,
        approval_reference="IR-ROLLBACK-1",
    )

    assert active.active_model_id == "rolling-mean-v1"
    assert promoted.active_model_id == "gradient-boosting-v1"
    assert promoted.previous_model_id == "rolling-mean-v1"
    assert rolled_back.active_model_id == "rolling-mean-v1"
    assert rolled_back.previous_model_id == "gradient-boosting-v1"
    assert [active.version, promoted.version, rolled_back.version] == [
        "1.0.0",
        "1.0.1",
        "1.0.2",
    ]


def test_registry_refuses_unapproved_or_ineligible_promotion() -> None:
    registry = load_forecast_evaluation(EVALUATION_PATH).registry

    with pytest.raises(ModelRegistryError, match="approval"):
        promote_model(registry, model_id="gradient-boosting-v1", approval_reference="")
    with pytest.raises(ModelRegistryError, match="eligible"):
        promote_model(
            registry,
            model_id="gradient-boosting-v1",
            approval_reference="IR-MODEL-1",
        )
