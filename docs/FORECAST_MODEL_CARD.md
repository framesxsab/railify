# Forecast baseline model card

## Status and intended use

`gradient-boosting-v1` is an offline evaluation baseline for Railify's Phase 7
release gate. It is not an operational model, has no active registry entry, and
is not served by a prediction endpoint. It may only support methodology review
until approved, representative railway history exists.

## Data and split

- Dataset: `north-central-forecast-evaluation` version `2.0.0`.
- Classification: derived; entirely synthetic CC0 fixture data.
- Scope: NDLS and CSB on one declared section in zone NR.
- Features: UTC snapshot hour/day, station, section, zone, forecast horizon,
  scheduled-stop lookback, recent mean delay, and adjacent utilisation.
- Target: non-negative delay minutes.
- Split: all training snapshots precede all holdout snapshots. Contract
  validation rejects overlap or temporal leakage.

The fixture has 16 training and 8 holdout rows at 30- and 60-minute horizons.
It is intentionally too small and synthetic for operational generalisation,
fairness claims, or safety decisions.

## Baselines and reproducibility

The evaluation compares station/horizon historical median, a three-observation
rolling mean, and scikit-learn 1.9.0 `GradientBoostingRegressor` with fixed
parameters and random state. Rebuild with:

```powershell
uv run --group forecast python scripts/build_forecast_evaluation.py --force
```

The checked-in evaluation contains the training-data checksum, parameters,
holdout predictions, registry state, and source provenance. A test rebuilds the
artifact and requires exact equality.

## Fixture metrics

| Baseline | Overall MAE |
|---|---:|
| Historical median | 0.500000 |
| Rolling mean | 0.500000 |
| Gradient boosting | 0.280468 |

Gradient-boosting MAE is `0.157129` at 30 minutes and `0.403806` at 60
minutes. Zone NR MAE is `0.280468`. The API also publishes fixed predicted
delay bins with mean prediction, mean actual, count, and MAE. These are
regression error summaries, not probability calibration.

## Release, monitoring, and rollback

The metric gate passes on the fixture, but the model remains `not_released`
because the dataset is synthetic. Promotion requires all of:

- approved, licence-reviewed, representative time-ordered data;
- better held-out MAE than historical median by zone and horizon;
- documented domain, safety, security, and bias review;
- a non-empty approval reference and immutable model artifact checksum;
- deployed drift, error, staleness, and rollback monitoring.

Registry transitions are immutable. Only an `eligible` model can be promoted;
promotion and rollback both require approval evidence and retain the previous
active model ID. Railify never promotes a model automatically from an API
request or a metric result.

## Limitations and risks

Delay reflects infrastructure, timetable, rolling stock, weather, regulation,
and operational decisions absent from this fixture. Sparse stations or unusual
disruptions can produce large errors. Outputs must never control signals,
dispatch, train movement, or passenger safety. Human railway-domain review is
mandatory before any operational interpretation.
