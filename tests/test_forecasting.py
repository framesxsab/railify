from pathlib import Path

from app.data_contracts import load_forecast_evaluation
from app.forecasting import ForecastEvaluation


def test_candidate_is_not_released_when_it_does_not_beat_historical_median() -> None:
    evaluation = ForecastEvaluation(
        load_forecast_evaluation(Path("data/demo/north-central-forecast-evaluation.v1.json"))
    )

    summary = evaluation.summary()

    assert summary["release_status"] == "not_released"
    assert summary["metrics"] == {
        "historical_median_mae": 0.0,
        "rolling_mean_mae": 0.0,
        "holdout_count": 2,
    }
    assert "no forecast" in str(summary["limitation"])
