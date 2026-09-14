# API contract

FastAPI publishes the authoritative interactive OpenAPI document at `/docs`
and machine-readable schema at `/openapi.json`. All endpoints describe only the
configured, checksum-verified datasets.

## Operations

- `GET /api/health`: process liveness.
- `GET /api/ready`: graph and configured-dataset readiness.
- `GET /api/metrics`: low-cardinality Prometheus text; restrict at the edge.
- `GET /api/connectors/status`: secret-free controlled-connector state.

## Static network and graph

- `GET /api/network/current`: canonical stations, sections, validation, and
  source evidence for the active snapshot.
- `GET /api/graph`: graph checksum, build statistics, coverage, and provenance.
- `GET /api/stations`: bounded search with `q`, `limit`, and `offset`.
- `GET /api/stations/nearby`: bounded geographic lookup.
- `GET /api/stations/{code}`: station profile and explainable graph metrics.
- `GET /api/routes`: declared-distance shortest route and bounded alternatives.

## Derived decision support

- `GET /api/analytics/summary` and
  `GET /api/analytics/stations/{code}`: versioned historical analytics. These
  return `503` when `RAILIFY_HISTORY_PATH` is disabled, allowing a static-only
  Alpha deployment to run without an analytics input.
- `GET /api/forecasts/evaluation`: offline median/rolling/gradient-boosting
  metrics by zone/horizon, regression error bins, and inactive registry
  evidence; not a live prediction endpoint. It returns `503` when
  `RAILIFY_FORECAST_EVALUATION_PATH` is disabled.
- `POST /api/scenarios/evaluate`: immutable, bounded planning estimate. It
  returns `503` when historical input is disabled.

Pydantic response models in `app/main.py` are the source of truth. Invalid
queries use structured FastAPI errors. Rate limits, pagination, host validation,
and configured path/checksum validation apply before results are trusted.
