import logging
import os
import threading
import time
from collections import Counter, OrderedDict, deque
from pathlib import Path
from typing import Literal, cast

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as FastAPIPath
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response

from app.build_pipeline import (
    GraphBuildDeclaration,
    load_graph_build_declaration,
    project_path,
)
from app.connectors import ConnectorState, default_connector_status
from app.data_contracts import (
    DatasetVersion,
    ForecastEvaluationDataset,
    ImportBundle,
    OperationalHistory,
    Provenance,
    Section,
    Station,
    ValidationIssue,
    load_bundle,
    load_forecast_evaluation,
    load_operational_history,
    validate_bundle,
)
from app.forecasting import ForecastEvaluation
from app.graph_intelligence import RouteNotFoundError, RouteResult
from app.graph_snapshots import GraphNode, GraphStatistics
from app.operational_analytics import OperationalAnalytics
from app.runtime import load_declared_graph
from app.scenarios import ScenarioEngine, ScenarioRequest

APP_DIR = Path(__file__).parent
PROJECT_ROOT = APP_DIR.parent
FRONTEND_SOURCE_DIR = PROJECT_ROOT / "frontend"
STATIC_DIR = (
    FRONTEND_SOURCE_DIR / "dist" if FRONTEND_SOURCE_DIR.is_dir() else APP_DIR / "static"
)
STATIC_ASSET_DIR = STATIC_DIR / "assets"
LOGGER = logging.getLogger("railify.requests")
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_REQUESTS = 120
RATE_LIMIT_MAX_CLIENTS = 10_000


def configured_project_path(variable: str, default: str) -> Path:
    return project_path(PROJECT_ROOT, os.getenv(variable, default))


def configured_optional_project_path(variable: str, default: str) -> Path | None:
    """Return a configured project path, or None when an optional input is disabled."""

    value = os.getenv(variable)
    if value is not None and value.strip().lower() in {"", "none", "disabled", "off"}:
        return None
    return project_path(PROJECT_ROOT, value or default)


GRAPH_DECLARATION_PATH = configured_project_path(
    "RAILIFY_GRAPH_MANIFEST", "data/manifests/north-central-demo.graph.v1.json"
)
GRAPH_DECLARATION = load_graph_build_declaration(GRAPH_DECLARATION_PATH)
DEMO_BUNDLE = load_bundle(project_path(PROJECT_ROOT, GRAPH_DECLARATION.input_path))
LOADED_DEMO_GRAPH = load_declared_graph(
    PROJECT_ROOT,
    GRAPH_DECLARATION_PATH,
)
DEMO_GRAPH = LOADED_DEMO_GRAPH.intelligence
OPERATIONAL_HISTORY_PATH = configured_optional_project_path(
    "RAILIFY_HISTORY_PATH", "data/demo/north-central-history.v1.json"
)
OPERATIONAL_HISTORY = (
    load_operational_history(OPERATIONAL_HISTORY_PATH)
    if OPERATIONAL_HISTORY_PATH is not None
    else None
)
FORECAST_EVALUATION_PATH = configured_optional_project_path(
    "RAILIFY_FORECAST_EVALUATION_PATH",
    "data/demo/north-central-forecast-evaluation.v2.json",
)
FORECAST_DATASET = (
    load_forecast_evaluation(FORECAST_EVALUATION_PATH)
    if FORECAST_EVALUATION_PATH is not None
    else None
)


def validate_runtime_datasets(
    network: ImportBundle,
    history: OperationalHistory | None,
    forecast: ForecastEvaluationDataset | None,
) -> None:
    station_codes = {station.code for station in network.stations}
    section_ids = {section.id for section in network.sections}
    errors: list[str] = []
    if history is not None:
        history_station_codes = {record.station_code for record in history.stop_times}
        history_station_codes.update(record.station_code for record in history.events)
        if missing := sorted(history_station_codes - station_codes):
            errors.append(f"history references unknown stations: {', '.join(missing)}")
        if missing := sorted(
            {snapshot.section_id for snapshot in history.capacity_snapshots} - section_ids
        ):
            errors.append(f"history references unknown sections: {', '.join(missing)}")
    if forecast is not None:
        forecast_station_codes = {record.station_code for record in forecast.train}
        forecast_station_codes.update(record.station_code for record in forecast.holdout)
        if missing := sorted(forecast_station_codes - station_codes):
            errors.append(f"forecast references unknown stations: {', '.join(missing)}")
    if errors:
        raise RuntimeError("configured datasets are incompatible; " + "; ".join(errors))


validate_runtime_datasets(DEMO_BUNDLE, OPERATIONAL_HISTORY, FORECAST_DATASET)
deployment_mode_value = os.getenv("RAILIFY_DEPLOYMENT_MODE", "local").strip().lower()
if deployment_mode_value not in {"local", "production"}:
    raise RuntimeError("RAILIFY_DEPLOYMENT_MODE must be local or production")
DEPLOYMENT_MODE = cast(Literal["local", "production"], deployment_mode_value)

ALLOWED_HOSTS = tuple(
    host.strip()
    for host in os.getenv(
        "RAILIFY_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver"
    ).split(",")
    if host.strip()
)
if not ALLOWED_HOSTS:
    raise RuntimeError("RAILIFY_ALLOWED_HOSTS must contain at least one host")


def validate_deployment_configuration(
    mode: str,
    allowed_hosts: tuple[str, ...],
    declaration: GraphBuildDeclaration,
    network: ImportBundle,
    history: OperationalHistory | None,
    forecast: ForecastEvaluationDataset | None,
) -> None:
    if mode != "production":
        return
    local_hosts = {"*", "localhost", "127.0.0.1", "::1", "testserver"}
    if local_hosts.intersection(allowed_hosts):
        raise RuntimeError(
            "production RAILIFY_ALLOWED_HOSTS must contain only deployed hostnames"
        )
    if declaration.use_scope != "operational":
        raise RuntimeError(
            "production requires an operational graph declaration with approval_reference"
        )
    if history is None or forecast is None:
        raise RuntimeError("production requires configured history and forecast datasets")
    synthetic = [
        dataset.dataset.id
        for dataset in (network.dataset, history.dataset, forecast.dataset)
        if dataset.synthetic
    ]
    if synthetic:
        raise RuntimeError(
            "production refuses synthetic datasets: " + ", ".join(synthetic)
        )


validate_deployment_configuration(
    DEPLOYMENT_MODE,
    ALLOWED_HOSTS,
    GRAPH_DECLARATION,
    DEMO_BUNDLE,
    OPERATIONAL_HISTORY,
    FORECAST_DATASET,
)
OPERATIONAL_ANALYTICS = (
    OperationalAnalytics(OPERATIONAL_HISTORY) if OPERATIONAL_HISTORY is not None else None
)
FORECAST_EVALUATION = (
    ForecastEvaluation(FORECAST_DATASET) if FORECAST_DATASET is not None else None
)
SCENARIO_ENGINE = (
    ScenarioEngine(
        OPERATIONAL_ANALYTICS.section_utilisation(),
        [
            (edge.from_code, edge.to_code, edge.distance_km)
            for edge in DEMO_GRAPH.snapshot.edges
        ],
    )
    if OPERATIONAL_ANALYTICS is not None
    else None
)
request_times: OrderedDict[str, deque[float]] = OrderedDict()
METRICS_STARTED_AT = time.monotonic()
METRICS_LOCK = threading.Lock()
REQUEST_STATUS_COUNTS: Counter[int] = Counter()
REQUEST_DURATION_SECONDS = 0.0
REQUEST_OBSERVATION_COUNT = 0
RATE_LIMITED_COUNT = 0


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: Literal["railify"]
    phase: Literal["9"]


class ReadinessResponse(BaseModel):
    status: Literal["ready"]
    dataset_id: str
    dataset_version: str
    graph_checksum: str
    coverage_label: str
    deployment_mode: Literal["local", "production"]
    data_use_scope: Literal["demo", "pilot", "operational"]
    synthetic_inputs: bool
    snapshot_source: Literal["materialized_snapshot", "in_memory_rebuild"]


class NetworkValidationResponse(BaseModel):
    is_valid: bool
    issues: list[ValidationIssue]


class DemoNetworkResponse(BaseModel):
    dataset: DatasetVersion
    stations: list[Station]
    sections: list[Section]
    validation: NetworkValidationResponse


class CoverageResponse(BaseModel):
    label: str
    limitation: str


class GraphMetadataResponse(BaseModel):
    dataset_id: str
    dataset_version: str
    graph_checksum: str
    statistics: GraphStatistics
    provenance: Provenance
    coverage: CoverageResponse


class StationSearchResponse(BaseModel):
    items: list[GraphNode]
    offset: int
    limit: int
    next_offset: int | None


class NearbyStationResponse(BaseModel):
    station: GraphNode
    distance_km: float


class NearbyStationsResponse(BaseModel):
    items: list[NearbyStationResponse]
    offset: int
    limit: int
    next_offset: int | None


class StationConnectionsResponse(BaseModel):
    outgoing: list[str]
    incoming: list[str]


class StationMetricsResponse(BaseModel):
    in_degree: int
    out_degree: int
    degree_centrality: float
    betweenness_centrality: float
    corridor_importance: float
    formula: str
    limitation: str


class StationProfileResponse(BaseModel):
    station: GraphNode
    connections: StationConnectionsResponse
    metrics: StationMetricsResponse


class RouteQueryResponse(BaseModel):
    routes: list[RouteResult]
    coverage: CoverageResponse


class OperationalMethodologyResponse(BaseModel):
    section_utilisation: str
    station_density: str
    uncertainty: str


class SectionUtilisationResponse(BaseModel):
    section_id: str
    observed_units: float
    capacity_units: float
    utilisation: float


class StationDensityResponse(BaseModel):
    station_code: str
    scheduled_stop_count: int
    mean_delay_minutes: float
    adjacent_utilisation: float
    density_score: float


class BottleneckResponse(BaseModel):
    kind: Literal["section", "station"]
    id: str
    score: float
    reason: str


class OperationalAnalyticsResponse(BaseModel):
    dataset_id: str
    dataset_version: str
    history_checksum: str
    coverage: CoverageResponse
    methodology: OperationalMethodologyResponse
    section_utilisation: list[SectionUtilisationResponse]
    station_density: list[StationDensityResponse]
    bottlenecks: list[BottleneckResponse]


class RetryPolicyResponse(BaseModel):
    max_attempts: int
    initial_delay_seconds: int
    max_delay_seconds: int


class ConnectorStatusResponse(BaseModel):
    state: ConnectorState
    provider: str | None
    retention_minutes: int
    retry_policy: RetryPolicyResponse
    detail: str
    last_success_at: str | None


class ForecastMetricsResponse(BaseModel):
    historical_median_mae: float
    rolling_mean_mae: float
    gradient_boosting_mae: float
    holdout_count: int | None = None


class ZoneForecastMetricsResponse(BaseModel):
    zone_code: str
    historical_median_mae: float
    rolling_mean_mae: float
    gradient_boosting_mae: float


class HorizonForecastMetricsResponse(BaseModel):
    horizon_minutes: int
    historical_median_mae: float
    rolling_mean_mae: float
    gradient_boosting_mae: float


class ForecastCalibrationResponse(BaseModel):
    lower_bound_minutes: int
    upper_bound_minutes: int
    count: int
    mean_prediction_minutes: float
    mean_actual_minutes: float
    mae: float


class ForecastRegistryModelResponse(BaseModel):
    model_id: str
    algorithm: str
    status: str
    training_data_checksum: str
    model_card_path: str


class ForecastRegistryResponse(BaseModel):
    version: str
    active_model_id: str | None
    previous_model_id: str | None
    models: list[ForecastRegistryModelResponse]


class ForecastEvaluationResponse(BaseModel):
    dataset_id: str
    dataset_version: str
    candidate: str
    release_status: Literal["eligible_for_review", "not_released"]
    metric_gate_passed: bool
    reason: str
    metrics: ForecastMetricsResponse
    by_zone: list[ZoneForecastMetricsResponse]
    by_horizon: list[HorizonForecastMetricsResponse]
    calibration: list[ForecastCalibrationResponse]
    registry: ForecastRegistryResponse
    limitation: str


class ScenarioSummaryResponse(BaseModel):
    max_utilisation: float
    bottleneck_section_id: str
    directed_link_count: int
    reachable_pair_count: int
    mean_shortest_distance_km: float


class ScenarioDeltaResponse(BaseModel):
    max_utilisation: float
    directed_link_count: int
    reachable_pair_count: int
    mean_shortest_distance_km: float


class ScenarioResponse(BaseModel):
    scenario_checksum: str
    name: str
    baseline: ScenarioSummaryResponse
    estimate: ScenarioSummaryResponse
    deltas: ScenarioDeltaResponse
    limitation: str


SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; "
        "object-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self'; font-src 'self' data:; worker-src blob:"
    ),
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
if DEPLOYMENT_MODE == "production":
    SECURITY_HEADERS["Strict-Transport-Security"] = (
        "max-age=31536000; includeSubDomains"
    )

app = FastAPI(
    title="Railify",
    version="0.1.0",
    description="Open-source, provenance-aware railway graph intelligence.",
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(ALLOWED_HOSTS))
app.mount("/assets", StaticFiles(directory=STATIC_ASSET_DIR, check_dir=False), name="assets")


def apply_security_headers(response: Response) -> None:
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)


def rate_limit_window(client: str) -> deque[float]:
    window = request_times.get(client)
    if window is not None:
        request_times.move_to_end(client)
        return window
    if len(request_times) >= RATE_LIMIT_MAX_CLIENTS:
        request_times.popitem(last=False)
    window = deque()
    request_times[client] = window
    return window


def record_request(status: int, duration_seconds: float, *, limited: bool = False) -> None:
    global RATE_LIMITED_COUNT, REQUEST_DURATION_SECONDS, REQUEST_OBSERVATION_COUNT
    with METRICS_LOCK:
        REQUEST_STATUS_COUNTS[status] += 1
        REQUEST_DURATION_SECONDS += duration_seconds
        REQUEST_OBSERVATION_COUNT += 1
        if limited:
            RATE_LIMITED_COUNT += 1


def render_metrics() -> str:
    with METRICS_LOCK:
        counts = sorted(REQUEST_STATUS_COUNTS.items())
        duration = REQUEST_DURATION_SECONDS
        observations = REQUEST_OBSERVATION_COUNT
        limited = RATE_LIMITED_COUNT
    lines = [
        "# HELP railify_uptime_seconds Process uptime in seconds.",
        "# TYPE railify_uptime_seconds gauge",
        f"railify_uptime_seconds {time.monotonic() - METRICS_STARTED_AT:.6f}",
        "# HELP railify_http_requests_total HTTP responses by status code.",
        "# TYPE railify_http_requests_total counter",
    ]
    lines.extend(
        f'railify_http_requests_total{{status="{status}"}} {count}'
        for status, count in counts
    )
    lines.extend(
        [
            "# HELP railify_http_request_duration_seconds_sum Total HTTP response time.",
            "# TYPE railify_http_request_duration_seconds_sum counter",
            f"railify_http_request_duration_seconds_sum {duration:.6f}",
            "# HELP railify_http_request_duration_seconds_count Timed HTTP responses.",
            "# TYPE railify_http_request_duration_seconds_count counter",
            f"railify_http_request_duration_seconds_count {observations}",
            "# HELP railify_rate_limited_total Requests rejected by local rate limiting.",
            "# TYPE railify_rate_limited_total counter",
            f"railify_rate_limited_total {limited}",
        ]
    )
    return "\n".join(lines) + "\n"


@app.middleware("http")
async def enforce_public_api_limits_and_log(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    """Apply a process-local public API ceiling without logging query values."""

    started = time.perf_counter()
    is_public_api_request = request.url.path.startswith("/api/")
    if is_public_api_request:
        client = request.client.host if request.client else "unknown"
        now = time.monotonic()
        window = rate_limit_window(client)
        while window and window[0] <= now - RATE_LIMIT_WINDOW_SECONDS:
            window.popleft()
        if len(window) >= RATE_LIMIT_MAX_REQUESTS:
            retry_after = max(1, int(window[0] + RATE_LIMIT_WINDOW_SECONDS - now) + 1)
            limited_response = JSONResponse(
                status_code=429,
                content={"detail": "rate limit exceeded"},
                headers={"Retry-After": str(retry_after)},
            )
            apply_security_headers(limited_response)
            duration_seconds = time.perf_counter() - started
            record_request(429, duration_seconds, limited=True)
            LOGGER.info(
                "request_complete method=%s path=%s status=%s duration_ms=%.3f",
                request.method,
                request.url.path,
                limited_response.status_code,
                duration_seconds * 1000,
            )
            return limited_response
        window.append(now)

    response = await call_next(request)
    apply_security_headers(response)
    duration_seconds = time.perf_counter() - started
    record_request(response.status_code, duration_seconds)
    LOGGER.info(
        "request_complete method=%s path=%s status=%s duration_ms=%.3f",
        request.method,
        request.url.path,
        response.status_code,
        duration_seconds * 1000,
    )
    return response


@app.get("/api/health", tags=["operations"], response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok", service="railify", phase="9")


@app.get("/api/ready", tags=["operations"], response_model=ReadinessResponse)
def readiness() -> ReadinessResponse:
    metadata = DEMO_GRAPH.metadata()
    return ReadinessResponse(
        status="ready",
        dataset_id=str(metadata["dataset_id"]),
        dataset_version=str(metadata["dataset_version"]),
        graph_checksum=DEMO_GRAPH.snapshot.manifest.graph_checksum,
        coverage_label=DEMO_GRAPH.coverage_label,
        deployment_mode=DEPLOYMENT_MODE,
        data_use_scope=GRAPH_DECLARATION.use_scope,
        synthetic_inputs=any(
            dataset.synthetic
            for dataset in (
                DEMO_BUNDLE.dataset,
                *(
                    dataset.dataset
                    for dataset in (OPERATIONAL_HISTORY, FORECAST_DATASET)
                    if dataset
                ),
            )
        ),
        snapshot_source=LOADED_DEMO_GRAPH.source,
    )


@app.get("/api/metrics", tags=["operations"], response_class=PlainTextResponse)
def metrics() -> PlainTextResponse:
    return PlainTextResponse(
        render_metrics(),
        media_type="text/plain; version=0.0.4",
    )


@app.get("/api/network/demo", tags=["network"], response_model=DemoNetworkResponse)
def demo_network() -> DemoNetworkResponse:
    return current_network()


@app.get("/api/network/current", tags=["network"], response_model=DemoNetworkResponse)
def current_network() -> DemoNetworkResponse:
    report = validate_bundle(DEMO_BUNDLE)
    return DemoNetworkResponse(
        dataset=DEMO_BUNDLE.dataset,
        stations=DEMO_BUNDLE.stations,
        sections=DEMO_BUNDLE.sections,
        validation=NetworkValidationResponse(is_valid=report.is_valid, issues=report.issues),
    )


@app.get("/api/graph", tags=["graph"], response_model=GraphMetadataResponse)
def graph_metadata() -> GraphMetadataResponse:
    return GraphMetadataResponse.model_validate(DEMO_GRAPH.metadata())


@app.get("/api/stations", tags=["stations"], response_model=StationSearchResponse)
def station_search(
    q: str = Query(min_length=1, max_length=80, pattern=r".*\S.*"),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
) -> StationSearchResponse:
    matches = DEMO_GRAPH.search_stations(q, limit + 1, offset)
    return StationSearchResponse(
        items=matches[:limit],
        offset=offset,
        limit=limit,
        next_offset=offset + limit if len(matches) > limit else None,
    )


@app.get("/api/stations/nearby", tags=["stations"], response_model=NearbyStationsResponse)
def nearby_stations(
    latitude: float = Query(ge=-90, le=90),
    longitude: float = Query(ge=-180, le=180),
    radius_km: float = Query(default=10, gt=0, le=100),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
) -> NearbyStationsResponse:
    matches = DEMO_GRAPH.nearby_stations(latitude, longitude, radius_km, limit + 1, offset)
    return NearbyStationsResponse(
        items=[
            NearbyStationResponse(station=station, distance_km=round(distance, 3))
            for station, distance in matches[:limit]
        ],
        offset=offset,
        limit=limit,
        next_offset=offset + limit if len(matches) > limit else None,
    )


@app.get("/api/stations/{code}", tags=["stations"], response_model=StationProfileResponse)
def station_profile(
    code: str = FastAPIPath(min_length=2, max_length=8, pattern=r"^[A-Za-z0-9]+$")
) -> StationProfileResponse:
    profile = DEMO_GRAPH.station_profile(code)
    if profile is None:
        raise HTTPException(
            status_code=404, detail="station not found in the declared graph snapshot"
        )
    return StationProfileResponse.model_validate(profile)


@app.get("/api/routes", tags=["routing"], response_model=RouteQueryResponse)
def route_query(
    from_code: str = Query(min_length=2, max_length=8, pattern=r"^[A-Za-z0-9]+$"),
    to_code: str = Query(min_length=2, max_length=8, pattern=r"^[A-Za-z0-9]+$"),
    alternatives: int = Query(default=1, ge=1, le=3),
) -> RouteQueryResponse:
    try:
        routes = DEMO_GRAPH.routes(from_code, to_code, alternatives)
    except RouteNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return RouteQueryResponse(
        routes=routes,
        coverage=CoverageResponse.model_validate(DEMO_GRAPH.metadata()["coverage"]),
    )


@app.get(
    "/api/analytics/summary",
    tags=["analytics"],
    response_model=OperationalAnalyticsResponse,
)
def analytics_summary() -> OperationalAnalyticsResponse:
    if OPERATIONAL_ANALYTICS is None:
        raise HTTPException(status_code=503, detail="historical analytics input is not configured")
    return OperationalAnalyticsResponse.model_validate(OPERATIONAL_ANALYTICS.summary())


@app.get(
    "/api/analytics/stations/{code}",
    tags=["analytics"],
    response_model=StationDensityResponse,
)
def station_analytics(
    code: str = FastAPIPath(min_length=2, max_length=8, pattern=r"^[A-Za-z0-9]+$")
) -> StationDensityResponse:
    if OPERATIONAL_ANALYTICS is None:
        raise HTTPException(status_code=503, detail="historical analytics input is not configured")
    station = next(
        (
            record
            for record in OPERATIONAL_ANALYTICS.station_density()
            if record["station_code"] == code.upper()
        ),
        None,
    )
    if station is None:
        raise HTTPException(status_code=404, detail="station has no declared historical fixture")
    return StationDensityResponse.model_validate(station)


@app.get("/api/connectors/status", tags=["operations"], response_model=ConnectorStatusResponse)
def connector_status() -> ConnectorStatusResponse:
    status = default_connector_status()
    return ConnectorStatusResponse(
        state=status.state,
        provider=status.provider,
        retention_minutes=status.retention_minutes,
        retry_policy=RetryPolicyResponse(
            max_attempts=status.retry_policy.max_attempts,
            initial_delay_seconds=status.retry_policy.initial_delay_seconds,
            max_delay_seconds=status.retry_policy.max_delay_seconds,
        ),
        detail=status.detail,
        last_success_at=status.last_success_at.isoformat() if status.last_success_at else None,
    )


@app.get(
    "/api/forecasts/evaluation",
    tags=["forecasting"],
    response_model=ForecastEvaluationResponse,
)
def forecast_evaluation() -> ForecastEvaluationResponse:
    if FORECAST_EVALUATION is None:
        raise HTTPException(status_code=503, detail="forecast evaluation input is not configured")
    return ForecastEvaluationResponse.model_validate(FORECAST_EVALUATION.summary())


@app.post("/api/scenarios/evaluate", tags=["scenarios"], response_model=ScenarioResponse)
def evaluate_scenario(request: ScenarioRequest) -> ScenarioResponse:
    if SCENARIO_ENGINE is None:
        raise HTTPException(status_code=503, detail="scenario estimates require historical input")
    try:
        return ScenarioResponse.model_validate(SCENARIO_ENGINE.run(request))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.get("/", include_in_schema=False)
def home() -> Response:
    index_path = STATIC_DIR / "index.html"
    if not index_path.is_file():
        return PlainTextResponse(
            "The explorer bundle is not built. Run npm ci and npm run build from frontend.",
            status_code=503,
        )
    return FileResponse(index_path)


@app.get("/favicon.svg", include_in_schema=False)
def favicon() -> FileResponse:
    favicon_path = STATIC_DIR / "favicon.svg"
    if not favicon_path.is_file():
        raise HTTPException(status_code=404, detail="frontend favicon is not built")
    return FileResponse(favicon_path, media_type="image/svg+xml")
