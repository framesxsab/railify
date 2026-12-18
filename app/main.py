import ipaddress
import logging
import math
import os
import threading
import time
from collections import Counter, OrderedDict, defaultdict, deque
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as FastAPIPath
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.build_pipeline import (
    GraphBuildDeclaration,
    load_graph_build_declaration,
    project_path,
)
from app.connectors import (
    ConnectorState,
    HttpJunctionBoardProvider,
    JunctionBoardProvider,
    ReplayJunctionBoardProvider,
    default_connector_status,
)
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
from app.geometry import bboxes_intersect, douglas_peucker, line_bbox
from app.graph_intelligence import MetricsStatus, RouteNotFoundError, RouteResult
from app.graph_snapshots import GraphNode, GraphStatistics
from app.operational_analytics import OperationalAnalytics
from app.persistence import (
    StationBoardSweepRow,
    SweeperLeaseRow,
    create_database_engine,
)
from app.radar_contracts import (
    CompactActiveTrainDescriptor,
    DataProvenance,
    NationalPulseResponse,
    SectionLiveState,
    SweeperState,
    TrainPositionDetail,
    TrainRunInstance,
    load_radar_schedule_bundle,
)
from app.radar_engine import IST, RadarEngine, build_section_bbox_map
from app.ripple import SectionRippleReport, compute_all_section_ripples, compute_section_ripple
from app.runtime import (
    load_declared_graph,
    load_national_sqlite_runtime,
    load_postgres_runtime,
)
from app.scenarios import ScenarioEngine, ScenarioRequest
from app.sightings import (
    CrowdSightingRequest,
    CrowdSightingResponse,
    CrowdSightingService,
    SightingGeofenceError,
    SightingRateLimitError,
    SightingRunNotFoundError,
)
from app.sweeper import (
    DEFAULT_JUNCTION_HUBS,
    BackgroundSweeperService,
    JunctionSweeper,
    SweeperLeaseManager,
)
from app.terrain import (
    TERRAIN_MAX_ZOOM,
    TERRAIN_MIN_ZOOM,
    TERRAIN_PROVENANCE,
    TERRAIN_TILE_SIZE,
    USBRL_BBOX,
    TerrainTileStore,
    TrainElevationProfileResponse,
    build_train_elevation_profile,
)
from app.tiles import PmTilesReader
from app.trackside import NearbyTrainsResponse, SectionRecord, TracksideRadarEngine

APP_DIR = Path(__file__).parent
PROJECT_ROOT = APP_DIR.parent
FRONTEND_SOURCE_DIR = PROJECT_ROOT / "frontend"
STATIC_DIR = (
    FRONTEND_SOURCE_DIR / "dist" if FRONTEND_SOURCE_DIR.is_dir() else APP_DIR / "static"
)
STATIC_ASSET_DIR = STATIC_DIR / "assets"
LOGGER = logging.getLogger("railify.requests")
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_REQUESTS = 360
TILE_RATE_LIMIT_MAX_REQUESTS = 2_400
RATE_LIMIT_MAX_CLIENTS = 10_000


def configured_project_path(variable: str, default: str) -> Path:
    return project_path(PROJECT_ROOT, os.getenv(variable, default))


def configured_optional_project_path(variable: str, default: str) -> Path | None:
    """Return a configured project path, or None when an optional input is disabled."""

    value = os.getenv(variable)
    if value is not None and value.strip().lower() in {"", "none", "disabled", "off"}:
        return None
    return project_path(PROJECT_ROOT, value or default)


runtime_backend_value = os.getenv("RAILIFY_RUNTIME_BACKEND", "dual_corridor").strip().lower()
if runtime_backend_value not in {"dual_corridor", "national_sqlite", "postgres"}:
    raise RuntimeError(
        "RAILIFY_RUNTIME_BACKEND must be dual_corridor, national_sqlite, or postgres"
    )
RUNTIME_BACKEND = cast(
    Literal["dual_corridor", "national_sqlite", "postgres"], runtime_backend_value
)

GRAPH_DECLARATION_PATH = configured_project_path(
    "RAILIFY_GRAPH_MANIFEST", "data/manifests/dual-corridor.graph.v1.json"
)
GRAPH_DECLARATION = load_graph_build_declaration(GRAPH_DECLARATION_PATH)
_SECTION_COORDS_LOADER: (
    Callable[[Sequence[str]], dict[str, list[tuple[float, float]]]] | None
) = None

if RUNTIME_BACKEND == "national_sqlite":
    NATIONAL_DB_PATH = configured_project_path(
        "RAILIFY_NATIONAL_DB_PATH", "data/local/railify-national.db"
    )
    _nat_rt = load_national_sqlite_runtime(NATIONAL_DB_PATH)
    DEMO_BUNDLE = _nat_rt.bundle
    LOADED_DEMO_GRAPH = _nat_rt.declared_graph
    DEMO_GRAPH = LOADED_DEMO_GRAPH.intelligence
    RADAR_BUNDLE = None
    RADAR_ENGINE: RadarEngine | None = _nat_rt.radar_engine
    SECTION_BBOX_MAP = _nat_rt.section_bboxes
    _SECTION_COORDS_LOADER = _nat_rt.section_coords_loader
    TRACKSIDE_RADAR: TracksideRadarEngine | None = TracksideRadarEngine(
        _nat_rt.radar_engine,
        _nat_rt.sections,
        section_bboxes=SECTION_BBOX_MAP,
        section_coords_loader=_SECTION_COORDS_LOADER,
    )
    CROWD_SIGHTING_SERVICE: CrowdSightingService | None = CrowdSightingService(
        _nat_rt.radar_engine
    )
    OPERATIONAL_HISTORY_PATH = (
        configured_optional_project_path("RAILIFY_HISTORY_PATH", "")
        if "RAILIFY_HISTORY_PATH" in os.environ
        else None
    )
    FORECAST_EVALUATION_PATH = (
        configured_optional_project_path("RAILIFY_FORECAST_EVALUATION_PATH", "")
        if "RAILIFY_FORECAST_EVALUATION_PATH" in os.environ
        else None
    )
elif RUNTIME_BACKEND == "postgres":
    _pg_rt = load_postgres_runtime(os.getenv("RAILIFY_DATABASE_URL", ""))
    DEMO_BUNDLE = _pg_rt.bundle
    LOADED_DEMO_GRAPH = _pg_rt.declared_graph
    DEMO_GRAPH = LOADED_DEMO_GRAPH.intelligence
    RADAR_BUNDLE = None
    RADAR_ENGINE = _pg_rt.radar_engine
    SECTION_BBOX_MAP = _pg_rt.section_bboxes
    _SECTION_COORDS_LOADER = _pg_rt.section_coords_loader
    TRACKSIDE_RADAR = TracksideRadarEngine(
        RADAR_ENGINE,
        _pg_rt.sections,
        section_bboxes=SECTION_BBOX_MAP,
        section_coords_loader=_SECTION_COORDS_LOADER,
    )
    CROWD_SIGHTING_SERVICE = CrowdSightingService(RADAR_ENGINE)
    OPERATIONAL_HISTORY_PATH = (
        configured_optional_project_path("RAILIFY_HISTORY_PATH", "")
        if "RAILIFY_HISTORY_PATH" in os.environ
        else None
    )
    FORECAST_EVALUATION_PATH = (
        configured_optional_project_path("RAILIFY_FORECAST_EVALUATION_PATH", "")
        if "RAILIFY_FORECAST_EVALUATION_PATH" in os.environ
        else None
    )
else:
    DEMO_BUNDLE = load_bundle(project_path(PROJECT_ROOT, GRAPH_DECLARATION.input_path))
    LOADED_DEMO_GRAPH = load_declared_graph(
        PROJECT_ROOT,
        GRAPH_DECLARATION_PATH,
    )
    DEMO_GRAPH = LOADED_DEMO_GRAPH.intelligence
    RADAR_SCHEDULES_PATH = configured_optional_project_path(
        "RAILIFY_RADAR_SCHEDULES_PATH", "data/phase2/dual-corridor-schedules.v1.json"
    )
    RADAR_BUNDLE = (
        load_radar_schedule_bundle(RADAR_SCHEDULES_PATH)
        if RADAR_SCHEDULES_PATH is not None
        else None
    )
    RADAR_ENGINE = RadarEngine(RADAR_BUNDLE) if RADAR_BUNDLE is not None else None
    SECTION_BBOX_MAP = build_section_bbox_map(DEMO_BUNDLE.sections)
    TRACKSIDE_RADAR = (
        TracksideRadarEngine(RADAR_ENGINE, DEMO_BUNDLE.sections)
        if RADAR_ENGINE is not None
        else None
    )
    CROWD_SIGHTING_SERVICE = (
        CrowdSightingService(RADAR_ENGINE) if RADAR_ENGINE is not None else None
    )
    OPERATIONAL_HISTORY_PATH = configured_optional_project_path(
        "RAILIFY_HISTORY_PATH", "data/demo/north-central-history.v1.json"
    )
    FORECAST_EVALUATION_PATH = configured_optional_project_path(
        "RAILIFY_FORECAST_EVALUATION_PATH",
        "data/demo/north-central-forecast-evaluation.v2.json",
    )

OPERATIONAL_HISTORY = (
    load_operational_history(OPERATIONAL_HISTORY_PATH)
    if OPERATIONAL_HISTORY_PATH is not None
    else None
)
FORECAST_DATASET = (
    load_forecast_evaluation(FORECAST_EVALUATION_PATH)
    if FORECAST_EVALUATION_PATH is not None
    else None
)
PMTILES_PATH = configured_optional_project_path(
    "RAILIFY_PMTILES_PATH", "data/local/india-rail.pmtiles"
)
TERRAIN_PACK_PATH = configured_optional_project_path(
    "RAILIFY_TERRAIN_PACK_PATH", "data/phase5/usbrl-terrain.sqlite"
)
TERRAIN_TILE_URL_OVERRIDE = os.getenv("RAILIFY_TERRAIN_TILE_URL", "").strip() or None
TERRAIN_STORE = TerrainTileStore(TERRAIN_PACK_PATH)
_PMTILES_READER_CACHE: tuple[Path, int, PmTilesReader] | None = None
_ELEVATION_PROFILE_CACHE: dict[tuple[str, str], TrainElevationProfileResponse] = {}
_RUNTIME_READY = False
_READY_ERROR: str | None = None
SWEEPER_ENABLED = (
    os.getenv("RAILIFY_SWEEPER_ENABLED", "false").strip().lower()
    in {"1", "true", "yes", "on"}
)
_SWEEPER_SERVICE: BackgroundSweeperService | None = None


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
    *,
    runtime_backend: str = "dual_corridor",
    radar_data_provenance: str | None = None,
) -> None:
    if mode != "production":
        return
    local_hosts = {"*", "localhost", "127.0.0.1", "::1", "testserver"}
    if local_hosts.intersection(allowed_hosts):
        raise RuntimeError(
            "production RAILIFY_ALLOWED_HOSTS must contain only deployed hostnames"
        )
    if runtime_backend in {"national_sqlite", "postgres"}:
        if network.dataset.synthetic:
            raise RuntimeError(
                f"production refuses synthetic datasets: {network.dataset.dataset.id}"
            )
        if radar_data_provenance is not None and radar_data_provenance != "real_timetable":
            raise RuntimeError(
                f"production refuses non-real_timetable schedules: {radar_data_provenance}"
            )
        for dataset in (history, forecast):
            if dataset is not None and dataset.dataset.synthetic:
                raise RuntimeError(
                    f"production refuses synthetic datasets: {dataset.dataset.dataset.id}"
                )
        return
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
    runtime_backend=RUNTIME_BACKEND,
    radar_data_provenance=(RADAR_ENGINE.data_provenance if RADAR_ENGINE is not None else None),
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
PROMETHEUS_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)


class _LatencyHistogram:
    """Thread-safe low-cardinality Prometheus cumulative histogram."""

    def __init__(self, buckets: tuple[float, ...] = PROMETHEUS_BUCKETS) -> None:
        self.buckets = buckets
        self.counts = [0] * (len(buckets) + 1)
        self.total_sum = 0.0
        self.total_count = 0

    def observe(self, value: float) -> None:
        v = max(0.0, value)
        self.total_sum += v
        self.total_count += 1
        for idx, bound in enumerate(self.buckets):
            if v <= bound:
                self.counts[idx] += 1
        self.counts[-1] += 1

    def render(self, name: str, help_text: str) -> list[str]:
        lines = [
            f"# HELP {name} {help_text}",
            f"# TYPE {name} histogram",
        ]
        for idx, bound in enumerate(self.buckets):
            lines.append(f'{name}_bucket{{le="{bound}"}} {self.counts[idx]}')
        lines.append(f'{name}_bucket{{le="+Inf"}} {self.counts[-1]}')
        lines.append(f"{name}_sum {self.total_sum:.6f}")
        lines.append(f"{name}_count {self.total_count}")
        return lines


request_times: OrderedDict[str, deque[float]] = OrderedDict()
METRICS_STARTED_AT = time.monotonic()
METRICS_LOCK = threading.Lock()
REQUEST_STATUS_COUNTS: Counter[int] = Counter()
REQUEST_DURATION_SECONDS = 0.0
REQUEST_OBSERVATION_COUNT = 0
RATE_LIMITED_COUNT = 0
HTTP_LATENCY_HIST = _LatencyHistogram()
RADAR_FRAME_HIST = _LatencyHistogram()
TILE_LATENCY_HIST = _LatencyHistogram()
TERRAIN_LATENCY_HIST = _LatencyHistogram()


def observe_radar_frame_build(duration_seconds: float) -> None:
    with METRICS_LOCK:
        RADAR_FRAME_HIST.observe(duration_seconds)


def observe_tile_request(duration_seconds: float) -> None:
    with METRICS_LOCK:
        TILE_LATENCY_HIST.observe(duration_seconds)


def observe_terrain_request(duration_seconds: float) -> None:
    with METRICS_LOCK:
        TERRAIN_LATENCY_HIST.observe(duration_seconds)


if RADAR_ENGINE is not None:
    RADAR_ENGINE.frame_build_observer = observe_radar_frame_build


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: Literal["railify"]
    phase: Literal["9"]


class LivenessResponse(BaseModel):
    status: Literal["ok"]
    service: Literal["railify"]
    backend: Literal["dual_corridor", "national_sqlite", "postgres"]


class ReadyzResponse(BaseModel):
    status: Literal["ready"]
    backend_mode: Literal["dual_corridor", "national_sqlite", "postgres"]
    dataset_id: str
    dataset_version: str
    station_count: int
    section_count: int
    active_trains: int
    data_provenance: DataProvenance
    analytics_enabled: bool = False
    forecasts_enabled: bool = False
    sweeper_state: SweeperState = "disabled"
    last_sweep_age_sec: float | None = None
    live_anchored_count: int = 0


class TerrainConfigResponse(BaseModel):
    tile_url: str
    bounds: tuple[float, float, float, float]
    minzoom: int
    maxzoom: int
    tile_size: int
    encoding: Literal["terrarium"]
    provenance: str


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
    bounds: list[float]
    coverage: CoverageResponse


class FacetItemResponse(BaseModel):
    code: str
    name: str


class StationFacetsResponse(BaseModel):
    states: list[FacetItemResponse]
    zones: list[FacetItemResponse]


class ViewportStationResponse(BaseModel):
    code: str
    name: str
    latitude: float
    longitude: float
    state_code: str
    zone_code: str


class ViewportSectionResponse(BaseModel):
    id: str
    from_code: str
    to_code: str
    gauge: str
    coordinates: list[tuple[float, float]]


class ViewportResponse(BaseModel):
    stations: list[ViewportStationResponse]
    sections: list[ViewportSectionResponse]
    truncated: bool


class RadarActiveResponse(BaseModel):
    reference_time_ist: str
    query_time_ist: str
    total_active_in_bbox: int = 0
    data_provenance: DataProvenance = "real_timetable"
    trains: list[CompactActiveTrainDescriptor]


class TrainRunsResponse(BaseModel):
    train_number: str
    runs: list[TrainRunInstance]


class SectionLiveStateResponse(BaseModel):
    query_time_ist: str
    sections: list[SectionLiveState]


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
    betweenness_centrality: float | None
    corridor_importance: float | None
    metrics_status: MetricsStatus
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
    live_overlay: dict[str, object] | None = None


def parse_trusted_proxies(
    raw: str,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        networks.append(ipaddress.ip_network(token, strict=False))
    return tuple(networks)


def parse_basemap_origins(raw: str) -> tuple[str, ...]:
    origins: list[str] = []
    for item in raw.split(","):
        origin = item.strip()
        if not origin or origin.lower() == "none":
            continue
        origins.append(origin)
    return tuple(dict.fromkeys(origins))


TRUSTED_PROXIES = parse_trusted_proxies(os.getenv("RAILIFY_TRUSTED_PROXIES", ""))
_terrain_origins: tuple[str, ...] = ()
if TERRAIN_TILE_URL_OVERRIDE:
    _parsed_turl = urlparse(TERRAIN_TILE_URL_OVERRIDE)
    if _parsed_turl.scheme and _parsed_turl.netloc:
        _terrain_origins = (f"{_parsed_turl.scheme}://{_parsed_turl.netloc}",)
BASEMAP_ORIGINS = tuple(
    dict.fromkeys(
        (
            *parse_basemap_origins(
                os.getenv("RAILIFY_BASEMAP_ORIGINS", "https://tiles.openfreemap.org")
            ),
            *_terrain_origins,
        )
    )
)
_ORIGIN_SUFFIX = (" " + " ".join(BASEMAP_ORIGINS)) if BASEMAP_ORIGINS else ""

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; "
        f"object-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'{_ORIGIN_SUFFIX}; "
        f"img-src 'self' data: blob:{_ORIGIN_SUFFIX}; connect-src 'self'{_ORIGIN_SUFFIX}; "
        "font-src 'self' data:; worker-src blob:"
    ),
    "Permissions-Policy": "camera=(), geolocation=(self), microphone=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
if DEPLOYMENT_MODE == "production":
    SECURITY_HEADERS["Strict-Transport-Security"] = (
        "max-age=31536000; includeSubDomains"
    )

_CACHE_LOCK = threading.Lock()
_NETWORK_CACHE: DemoNetworkResponse | None = None
_NETWORK_CACHE_BUNDLE: ImportBundle | None = None
SECTION_GRID_CELL_DEG = 0.5
_IndexedSection = tuple[SectionRecord, tuple[float, float, float, float]]
_SECTION_INDEX_CACHE: tuple[
    ImportBundle,
    list[_IndexedSection],
    dict[tuple[int, int], list[int]],
] | None = None


def _build_network_response(bundle: ImportBundle) -> DemoNetworkResponse:
    report = validate_bundle(bundle)
    return DemoNetworkResponse(
        dataset=bundle.dataset,
        stations=bundle.stations,
        sections=bundle.sections,
        validation=NetworkValidationResponse(is_valid=report.is_valid, issues=report.issues),
    )


def _ensure_network_cache() -> DemoNetworkResponse:
    global _NETWORK_CACHE, _NETWORK_CACHE_BUNDLE
    bundle = DEMO_BUNDLE
    with _CACHE_LOCK:
        if _NETWORK_CACHE is not None and _NETWORK_CACHE_BUNDLE is bundle:
            return _NETWORK_CACHE
    computed = _build_network_response(bundle)
    with _CACHE_LOCK:
        if _NETWORK_CACHE is None or _NETWORK_CACHE_BUNDLE is not bundle:
            _NETWORK_CACHE = computed
            _NETWORK_CACHE_BUNDLE = bundle
        return _NETWORK_CACHE


def _ensure_section_index() -> tuple[list[_IndexedSection], dict[tuple[int, int], list[int]]]:
    global _SECTION_INDEX_CACHE
    bundle = DEMO_BUNDLE
    with _CACHE_LOCK:
        if _SECTION_INDEX_CACHE is not None and _SECTION_INDEX_CACHE[0] is bundle:
            return _SECTION_INDEX_CACHE[1], _SECTION_INDEX_CACHE[2]
    indexed: list[_IndexedSection] = []
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, section in enumerate(bundle.sections):
        bbox = (
            SECTION_BBOX_MAP[section.id]
            if section.id in SECTION_BBOX_MAP
            else line_bbox(section.geometry.coordinates)
        )
        indexed.append((section, bbox))
        min_row = math.floor(bbox[1] / SECTION_GRID_CELL_DEG)
        max_row = math.floor(bbox[3] / SECTION_GRID_CELL_DEG)
        min_col = math.floor(bbox[0] / SECTION_GRID_CELL_DEG)
        max_col = math.floor(bbox[2] / SECTION_GRID_CELL_DEG)
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                grid[(row, col)].append(idx)
    with _CACHE_LOCK:
        if _SECTION_INDEX_CACHE is None or _SECTION_INDEX_CACHE[0] is not bundle:
            _SECTION_INDEX_CACHE = (bundle, indexed, dict(grid))
        return _SECTION_INDEX_CACHE[1], _SECTION_INDEX_CACHE[2]


def _warm_startup_caches() -> None:
    global _RUNTIME_READY, _READY_ERROR
    try:
        if RUNTIME_BACKEND == "dual_corridor":
            _ensure_network_cache()
        _ensure_section_index()
        if DEMO_GRAPH.metrics_status != "ready":
            metrics_sidecar = (
                LOADED_DEMO_GRAPH.artifact_path.parent
                / f"{DEMO_GRAPH.snapshot.manifest.dataset_id}.metrics.v1.json"
            )
            if not DEMO_GRAPH.load_precomputed_metrics(metrics_sidecar):
                DEMO_GRAPH.start_warm_metrics_background()
        _READY_ERROR = None
        _RUNTIME_READY = True
    except Exception as exc:  # pragma: no cover - defensive startup latch
        _READY_ERROR = str(exc)
        _RUNTIME_READY = False
        raise


def _start_sweeper_if_enabled() -> BackgroundSweeperService | None:
    if not SWEEPER_ENABLED or RADAR_ENGINE is None:
        return None
    db_url = (
        os.getenv("RAILIFY_SWEEPER_DB_URL")
        or os.getenv("RAILIFY_DATABASE_URL")
        or "sqlite:////tmp/railify-sweeper.db"
    )
    db_engine = create_database_engine(db_url)
    if db_url.strip().lower().startswith("sqlite"):
        SweeperLeaseRow.metadata.create_all(
            db_engine,
            tables=[
                SweeperLeaseRow.__table__,  # type: ignore[list-item]
                StationBoardSweepRow.__table__,  # type: ignore[list-item]
            ],
        )
    lease_ttl = int(os.getenv("RAILIFY_SWEEPER_LEASE_TTL_SECONDS", "120"))
    interval = float(os.getenv("RAILIFY_SWEEPER_INTERVAL_SECONDS", "300"))
    stations = [
        s.strip().upper()
        for s in os.getenv(
            "RAILIFY_SWEEPER_STATIONS", ",".join(DEFAULT_JUNCTION_HUBS)
        ).split(",")
        if s.strip()
    ]
    raw_batch_size = os.getenv("RAILIFY_SWEEPER_BATCH_SIZE", "4").strip()
    batch_size = int(raw_batch_size) if raw_batch_size and int(raw_batch_size) > 0 else None

    live_http_enabled = (
        os.getenv("RAILIFY_LIVE_JUNCTION_HTTP_ENABLED", "false").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    provider: JunctionBoardProvider
    if live_http_enabled:
        provider = HttpJunctionBoardProvider(enabled=True)
    else:
        provider = ReplayJunctionBoardProvider(source="replay_sweeper")

    sweeper = JunctionSweeper(RADAR_ENGINE, provider, db_engine=db_engine)
    lease_mgr = SweeperLeaseManager(db_engine, lease_ttl_seconds=lease_ttl)
    svc = BackgroundSweeperService(
        sweeper,
        lease_mgr,
        stations,
        interval_seconds=interval,
        stations_per_tick=batch_size,
        as_of_fn=(lambda: datetime.now(IST)) if live_http_enabled else None,
    )
    svc.start()
    return svc


def sweeper_telemetry() -> tuple[SweeperState, float | None, int]:
    if _SWEEPER_SERVICE is None:
        sweeper_state: SweeperState = "disabled"
        last_sweep_age_sec: float | None = None
        live_as_of: datetime | None = None
    else:
        sweeper_state, last_sweep_age_sec = _SWEEPER_SERVICE.telemetry()
        live_as_of = _SWEEPER_SERVICE.sweeper.last_sweep_at
    live_anchored = (
        RADAR_ENGINE.live_anchored_count(as_of=live_as_of)
        if RADAR_ENGINE is not None
        else 0
    )
    return sweeper_state, last_sweep_age_sec, live_anchored


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    global _RUNTIME_READY, _SWEEPER_SERVICE
    _warm_startup_caches()
    _SWEEPER_SERVICE = _start_sweeper_if_enabled()
    try:
        yield
    finally:
        if _SWEEPER_SERVICE is not None:
            _SWEEPER_SERVICE.stop()
            _SWEEPER_SERVICE = None
        _RUNTIME_READY = False


class _SelectiveGZipMiddleware:
    """Compress HTML, JS, CSS, JSON, and MVT tiles while skipping byte-range PMTiles & PNGs."""

    def __init__(self, app: ASGIApp, minimum_size: int = 512) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = str(scope.get("path", ""))
            if path == "/api/tiles/india-rail.pmtiles" or path.startswith("/api/terrain/"):
                await self.app(scope, receive, send)
                return
        await self.gzip(scope, receive, send)


app = FastAPI(
    title="Railify",
    version="0.1.0",
    description="Open-source, provenance-aware railway graph intelligence.",
    lifespan=lifespan,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(ALLOWED_HOSTS))
app.add_middleware(_SelectiveGZipMiddleware, minimum_size=512)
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
        HTTP_LATENCY_HIST.observe(duration_seconds)
        if limited:
            RATE_LIMITED_COUNT += 1


def render_metrics() -> str:
    with METRICS_LOCK:
        counts = sorted(REQUEST_STATUS_COUNTS.items())
        duration = REQUEST_DURATION_SECONDS
        observations = REQUEST_OBSERVATION_COUNT
        limited = RATE_LIMITED_COUNT
        http_buckets = [
            f'railify_http_request_duration_seconds_bucket{{le="{b}"}} '
            f"{HTTP_LATENCY_HIST.counts[i]}"
            for i, b in enumerate(HTTP_LATENCY_HIST.buckets)
        ]
        http_buckets.append(
            f'railify_http_request_duration_seconds_bucket{{le="+Inf"}} '
            f"{HTTP_LATENCY_HIST.counts[-1]}"
        )
        radar_lines = RADAR_FRAME_HIST.render(
            "railify_radar_frame_build_seconds",
            "Duration of cold radar frame builds in seconds.",
        )
        tile_lines = TILE_LATENCY_HIST.render(
            "railify_tile_request_duration_seconds",
            "Duration of PMTiles/MVT vector tile responses in seconds.",
        )
        terrain_lines = TERRAIN_LATENCY_HIST.render(
            "railify_terrain_request_duration_seconds",
            "Duration of Terrarium DEM terrain tile responses in seconds.",
        )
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
            "# HELP railify_http_request_duration_seconds HTTP request duration histogram.",
            "# TYPE railify_http_request_duration_seconds histogram",
            *http_buckets,
            "# HELP railify_http_request_duration_seconds_sum Total HTTP response time.",
            f"railify_http_request_duration_seconds_sum {duration:.6f}",
            "# HELP railify_http_request_duration_seconds_count Timed HTTP responses.",
            f"railify_http_request_duration_seconds_count {observations}",
            *radar_lines,
            *tile_lines,
            *terrain_lines,
            "# HELP railify_rate_limited_total Requests rejected by local rate limiting.",
            "# TYPE railify_rate_limited_total counter",
            f"railify_rate_limited_total {limited}",
        ]
    )
    return "\n".join(lines) + "\n"


def _is_trusted_proxy(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    trusted_proxies: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    return any(address in network for network in trusted_proxies)


def client_ip(
    request: Request,
    trusted_proxies: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] | None = None,
) -> str:
    """Resolve client IP, honoring X-Forwarded-For only when peer is a trusted proxy."""

    peer = request.client.host if request.client else "unknown"
    proxies = TRUSTED_PROXIES if trusted_proxies is None else trusted_proxies
    if not proxies:
        return peer
    try:
        peer_addr = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if not _is_trusted_proxy(peer_addr, proxies):
        return peer

    forwarded_for = request.headers.get("x-forwarded-for")
    if not forwarded_for:
        return peer

    parsed_hops: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for raw_hop in forwarded_for.split(","):
        hop = raw_hop.strip()
        if not hop:
            return peer
        try:
            parsed_hops.append(ipaddress.ip_address(hop))
        except ValueError:
            return peer

    for addr in reversed(parsed_hops):
        if not _is_trusted_proxy(addr, proxies):
            return str(addr)
    return peer


@app.middleware("http")
async def enforce_public_api_limits_and_log(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    """Apply a process-local public API ceiling without logging query values."""

    started = time.perf_counter()
    is_public_api_request = request.url.path.startswith("/api/")
    if is_public_api_request:
        client = client_ip(request)
        is_tile_request = request.url.path.startswith(("/api/tiles/", "/api/terrain/"))
        bucket_key = f"tile:{client}" if is_tile_request else client
        limit_max = TILE_RATE_LIMIT_MAX_REQUESTS if is_tile_request else RATE_LIMIT_MAX_REQUESTS
        now = time.monotonic()
        window = rate_limit_window(bucket_key)
        while window and window[0] <= now - RATE_LIMIT_WINDOW_SECONDS:
            window.popleft()
        if len(window) >= limit_max:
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
    if request.url.path.startswith("/assets/") and response.status_code == 200:
        response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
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


@app.get("/healthz", tags=["operations"], response_model=LivenessResponse)
def healthz() -> LivenessResponse:
    return LivenessResponse(status="ok", service="railify", backend=RUNTIME_BACKEND)


@app.get("/readyz", tags=["operations"], response_model=ReadyzResponse)
def readyz() -> Response:
    if not _RUNTIME_READY:
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "backend_mode": RUNTIME_BACKEND,
                "detail": _READY_ERROR or "runtime indices initializing",
            },
        )
    metadata = DEMO_GRAPH.metadata()
    stats = DEMO_GRAPH.snapshot.manifest.statistics
    active_count = 0
    if RADAR_ENGINE is not None:
        active_count = len(RADAR_ENGINE.runs)
    sweeper_state, last_sweep_age_sec, live_anchored = sweeper_telemetry()
    payload = ReadyzResponse(
        status="ready",
        backend_mode=RUNTIME_BACKEND,
        dataset_id=str(metadata["dataset_id"]),
        dataset_version=str(metadata["dataset_version"]),
        station_count=stats.station_count,
        section_count=len(SECTION_BBOX_MAP),
        active_trains=active_count,
        data_provenance=(
            RADAR_ENGINE.data_provenance if RADAR_ENGINE is not None else "real_timetable"
        ),
        analytics_enabled=OPERATIONAL_ANALYTICS is not None,
        forecasts_enabled=FORECAST_EVALUATION is not None,
        sweeper_state=sweeper_state,
        last_sweep_age_sec=last_sweep_age_sec,
        live_anchored_count=live_anchored,
    )
    return JSONResponse(status_code=200, content=payload.model_dump(mode="json"))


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


_INTERNAL_METRICS_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_internal_metrics_request(request: Request) -> bool:
    effective_ip = client_ip(request)
    if effective_ip == "testclient":
        return DEPLOYMENT_MODE != "production"
    try:
        addr = ipaddress.ip_address(effective_ip)
    except ValueError:
        return False
    return any(addr in net for net in (*_INTERNAL_METRICS_NETWORKS, *TRUSTED_PROXIES))


@app.get("/api/metrics", tags=["operations"], response_class=PlainTextResponse)
def metrics(request: Request) -> Response:
    if not _is_internal_metrics_request(request):
        raise HTTPException(
            status_code=403,
            detail="metrics endpoint is restricted to internal network ingress",
        )
    return PlainTextResponse(
        render_metrics(),
        media_type="text/plain; version=0.0.4",
    )


@app.get("/api/network/demo", tags=["network"], response_model=DemoNetworkResponse)
def demo_network() -> DemoNetworkResponse:
    """Return the full declared bundle (legacy compatibility; not for national-scale UI)."""
    return current_network()


@app.get("/api/network/current", tags=["network"], response_model=DemoNetworkResponse)
def current_network() -> DemoNetworkResponse:
    """Return cached full declared bundle (legacy compatibility; not for national-scale UI)."""
    return _ensure_network_cache()


def _parse_bbox_param(bbox: str) -> tuple[float, float, float, float]:
    parts = [part.strip() for part in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(
            status_code=422, detail="bbox must have four comma-separated coordinates"
        )
    try:
        min_lon, min_lat, max_lon, max_lat = (float(part) for part in parts)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="bbox coordinates must be numeric") from error
    if not all(math.isfinite(val) for val in (min_lon, min_lat, max_lon, max_lat)):
        raise HTTPException(status_code=422, detail="bbox coordinates must be finite")
    if not (-180 <= min_lon < max_lon <= 180 and -90 <= min_lat < max_lat <= 90):
        raise HTTPException(status_code=422, detail="bbox bounds are invalid or inverted")
    if (max_lon - min_lon) > 60.0 or (max_lat - min_lat) > 60.0:
        raise HTTPException(
            status_code=422, detail="bbox span cannot exceed 60 degrees in longitude or latitude"
        )
    return (min_lon, min_lat, max_lon, max_lat)


def _parse_query_time_ist(raw_t: str | None, engine: RadarEngine) -> datetime:
    if not raw_t:
        return engine.reference_time_ist
    try:
        parsed = datetime.fromisoformat(raw_t)
    except ValueError as error:
        raise HTTPException(
            status_code=422, detail="t must be a valid ISO-8601 timestamp"
        ) from error
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=IST)
    return parsed.astimezone(IST)


@app.get("/api/network/viewport", tags=["network"], response_model=ViewportResponse)
def network_viewport(
    bbox: str = Query(description="minLon,minLat,maxLon,maxLat"),
    zoom: float = Query(default=5.0, ge=0, le=20),
) -> ViewportResponse:
    min_lon, min_lat, max_lon, max_lat = _parse_bbox_param(bbox)

    in_bbox_stations = DEMO_GRAPH.stations_in_bbox(min_lon, min_lat, max_lon, max_lat)
    station_cap = 2_000 if zoom < 7.0 else 5_000
    truncated = False

    if zoom < 7.0:
        hubs = [
            station
            for station in in_bbox_stations
            if (len(DEMO_GRAPH.adjacency[station.code]) + len(DEMO_GRAPH.incoming[station.code]))
            >= 3
        ]
        selected_stations = sorted(
            hubs if hubs else in_bbox_stations,
            key=lambda station: station.code,
        )
    else:
        selected_stations = sorted(in_bbox_stations, key=lambda station: station.code)

    if len(selected_stations) > station_cap:
        truncated = True
        if zoom < 7.0:
            step = max(len(selected_stations) // station_cap, 1)
            selected_stations = selected_stations[::step][:station_cap]
        else:
            selected_stations = selected_stations[:station_cap]

    indexed_sections, section_grid = _ensure_section_index()
    query_bbox = (min_lon, min_lat, max_lon, max_lat)
    min_row = math.floor(min_lat / SECTION_GRID_CELL_DEG)
    max_row = math.floor(max_lat / SECTION_GRID_CELL_DEG)
    min_col = math.floor(min_lon / SECTION_GRID_CELL_DEG)
    max_col = math.floor(max_lon / SECTION_GRID_CELL_DEG)
    candidate_indices: set[int] = set()
    for row in range(min_row, max_row + 1):
        for col in range(min_col, max_col + 1):
            candidate_indices.update(section_grid.get((row, col), ()))

    tolerance = 0.5 * 360.0 / (256.0 * (2.0**zoom))
    section_cap = 5_000 if zoom < 7.0 else 15_000
    matching_sections: list[SectionRecord] = []
    for idx in sorted(candidate_indices):
        section, sec_bbox = indexed_sections[idx]
        if bboxes_intersect(sec_bbox, query_bbox):
            matching_sections.append(section)
    if len(matching_sections) > section_cap:
        truncated = True
        matching_sections = matching_sections[:section_cap]

    missing_coords_ids = [
        section.id for section in matching_sections if not section.geometry.coordinates
    ]
    lazy_coords_map = (
        _SECTION_COORDS_LOADER(missing_coords_ids)
        if missing_coords_ids and _SECTION_COORDS_LOADER is not None
        else {}
    )

    return ViewportResponse(
        stations=[
            ViewportStationResponse(
                code=station.code,
                name=station.name,
                latitude=station.latitude,
                longitude=station.longitude,
                state_code=station.state_code,
                zone_code=station.zone_code,
            )
            for station in selected_stations
        ],
        sections=[
            ViewportSectionResponse(
                id=section.id,
                from_code=section.from_code,
                to_code=section.to_code,
                gauge=section.gauge.value,
                coordinates=douglas_peucker(
                    section.geometry.coordinates or lazy_coords_map.get(section.id, []),
                    tolerance,
                ),
            )
            for section in matching_sections
        ],
        truncated=truncated,
    )


@app.get("/api/graph", tags=["graph"], response_model=GraphMetadataResponse)
def graph_metadata() -> GraphMetadataResponse:
    return GraphMetadataResponse.model_validate(DEMO_GRAPH.metadata())


@app.get("/api/stations/facets", tags=["stations"], response_model=StationFacetsResponse)
def station_facets() -> StationFacetsResponse:
    states = {station.state.code: station.state.name for station in DEMO_BUNDLE.stations}
    zones = {station.zone.code: station.zone.name for station in DEMO_BUNDLE.stations}
    return StationFacetsResponse(
        states=[
            FacetItemResponse(code=code, name=states[code]) for code in sorted(states)
        ],
        zones=[
            FacetItemResponse(code=code, name=zones[code]) for code in sorted(zones)
        ],
    )


@app.get("/api/stations", tags=["stations"], response_model=StationSearchResponse)
def station_search(
    q: str = Query(default="", max_length=80),
    state: str | None = Query(default=None, min_length=2, max_length=3, pattern=r"^[A-Za-z]{2,3}$"),
    zone: str | None = Query(default=None, min_length=2, max_length=6, pattern=r"^[A-Za-z]{2,6}$"),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
) -> StationSearchResponse:
    matches = DEMO_GRAPH.search_stations(
        q, limit + 1, offset, state_code=state, zone_code=zone
    )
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
def evaluate_scenario(
    request: ScenarioRequest,
    live_overlay: bool = Query(default=False, description="Apply live radar delay/ripple overlay"),
    t: str | None = Query(default=None, description="ISO-8601 query timestamp for live overlay"),
) -> ScenarioResponse:
    if SCENARIO_ENGINE is None:
        raise HTTPException(status_code=503, detail="scenario estimates require historical input")
    overlay_sections: dict[str, dict[str, float]] | None = None
    overlay_summary: dict[str, object] | None = None
    if live_overlay and RADAR_ENGINE is not None:
        query_dt = _parse_query_time_ist(t, RADAR_ENGINE)
        active = RADAR_ENGINE.active_trains(query_dt)
        ripples = compute_all_section_ripples(RADAR_ENGINE, query_dt, active_trains=active)
        live_states = RADAR_ENGINE.section_live_state(query_dt)
        overlay_sections = {}
        for st in live_states:
            delay_penalty = max(0.0, st.mean_delay_delta_min / 10.0)
            ripple_penalty = float(st.ripple_affected_count) * 0.5
            overlay_sections[st.section_id] = {
                "additional_units": round(delay_penalty + ripple_penalty, 3)
            }
        overlay_summary = {
            "enabled": True,
            "query_time_ist": query_dt.isoformat(),
            "active_sections_overlaid": len(overlay_sections),
            "ripple_sections": [
                sid for sid, rep in sorted(ripples.items()) if rep.risk_level != "none"
            ],
        }
    try:
        return ScenarioResponse.model_validate(
            SCENARIO_ENGINE.run(
                request,
                live_overlay_sections=overlay_sections,
                live_overlay_summary=overlay_summary,
            )
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.get("/api/radar/active", tags=["radar"], response_model=RadarActiveResponse)
@app.get("/api/trains/active", tags=["radar"], response_model=RadarActiveResponse)
def radar_active_trains(
    bbox: str | None = Query(default=None, description="minLon,minLat,maxLon,maxLat"),
    zoom: float | None = Query(default=None, ge=0, le=20, description="Map zoom level"),
    t: str | None = Query(default=None, description="ISO-8601 query timestamp"),
    data_provenance: Literal["all", "real_timetable"] = Query(
        default="all", description="Filter active trains by schedule provenance"
    ),
) -> RadarActiveResponse:
    if RADAR_ENGINE is None:
        raise HTTPException(status_code=503, detail="radar schedule engine is not configured")
    parsed_bbox = _parse_bbox_param(bbox) if bbox else None
    query_dt = _parse_query_time_ist(t, RADAR_ENGINE)
    trains, total_in_bbox = RADAR_ENGINE.active_trains_viewport(
        query_dt,
        bbox=parsed_bbox,
        zoom=zoom,
        data_provenance=data_provenance,
    )
    resolved_prov: DataProvenance = (
        "real_timetable" if data_provenance == "real_timetable" else RADAR_ENGINE.data_provenance
    )
    return RadarActiveResponse(
        reference_time_ist=RADAR_ENGINE.reference_time_ist.isoformat(),
        query_time_ist=query_dt.isoformat(),
        total_active_in_bbox=total_in_bbox,
        data_provenance=resolved_prov,
        trains=trains,
    )


@app.get("/api/radar/pulse", tags=["radar"], response_model=NationalPulseResponse)
def radar_national_pulse(
    at: str | None = Query(default=None, description="ISO-8601 query timestamp"),
    data_provenance: Literal["all", "real_timetable"] = Query(
        default="all", description="Filter pulse metrics by schedule provenance"
    ),
) -> NationalPulseResponse:
    if RADAR_ENGINE is None:
        raise HTTPException(status_code=503, detail="radar schedule engine is not configured")
    query_dt = _parse_query_time_ist(at, RADAR_ENGINE)
    pulse = RADAR_ENGINE.national_pulse(
        query_dt,
        section_bboxes=SECTION_BBOX_MAP,
        data_provenance=data_provenance,
    )
    sweeper_state, last_sweep_age_sec, _ = sweeper_telemetry()
    return pulse.model_copy(
        update={
            "sweeper_state": sweeper_state,
            "last_sweep_age_sec": last_sweep_age_sec,
        }
    )


def _get_pmtiles_reader() -> PmTilesReader | None:
    global _PMTILES_READER_CACHE
    path = PMTILES_PATH
    if path is None or not path.is_file():
        return None
    stat = path.stat()
    with _CACHE_LOCK:
        if (
            _PMTILES_READER_CACHE is not None
            and _PMTILES_READER_CACHE[0] == path
            and _PMTILES_READER_CACHE[1] == stat.st_mtime_ns
        ):
            return _PMTILES_READER_CACHE[2]
        reader = PmTilesReader(path)
        _PMTILES_READER_CACHE = (path, stat.st_mtime_ns, reader)
        return reader


@app.get("/api/tiles/india-rail.pmtiles", tags=["tiles"])
def get_pmtiles_archive(request: Request) -> Response:
    started = time.perf_counter()
    try:
        path = PMTILES_PATH
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail="PMTiles vector archive not built")
        stat = path.stat()
        file_size = stat.st_size
        etag = f'"{file_size}-{stat.st_mtime_ns}"'
        base_headers = {
            "Accept-Ranges": "bytes",
            "ETag": etag,
            "Cache-Control": "public, max-age=3600",
        }
        range_hdr = request.headers.get("range")
        if not range_hdr:
            return FileResponse(
                path,
                media_type="application/vnd.pmtiles",
                headers=base_headers,
            )
        if not range_hdr.startswith("bytes="):
            raise HTTPException(status_code=416, detail="invalid byte range unit")
        spec = range_hdr[6:].split(",")[0].strip()
        if "-" not in spec:
            raise HTTPException(status_code=416, detail="invalid byte range syntax")
        start_s, end_s = spec.split("-", 1)
        try:
            if start_s == "":
                suffix = int(end_s)
                if suffix <= 0:
                    raise ValueError("empty suffix")
                start = max(0, file_size - suffix)
                end = file_size - 1
            else:
                start = int(start_s)
                end = int(end_s) if end_s else file_size - 1
        except ValueError as err:
            raise HTTPException(status_code=416, detail="invalid byte range") from err
        if start < 0 or end < start or start >= file_size:
            raise HTTPException(
                status_code=416,
                detail="range not satisfiable",
                headers={"Content-Range": f"bytes */{file_size}"},
            )
        end = min(end, file_size - 1)
        length = end - start + 1
        with path.open("rb") as handle:
            handle.seek(start)
            chunk = handle.read(length)
        return Response(
            content=chunk,
            status_code=206,
            media_type="application/vnd.pmtiles",
            headers={
                **base_headers,
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(length),
            },
        )
    finally:
        observe_tile_request(time.perf_counter() - started)


@app.get("/api/tiles/{z}/{x}/{y}.mvt", tags=["tiles"])
def get_mvt_tile(
    z: int = FastAPIPath(ge=0, le=20),
    x: int = FastAPIPath(ge=0),
    y: int = FastAPIPath(ge=0),
) -> Response:
    started = time.perf_counter()
    try:
        reader = _get_pmtiles_reader()
        if reader is None:
            raise HTTPException(status_code=404, detail="PMTiles vector archive not built")
        mvt = reader.get_tile_mvt(z, x, y)
        if mvt is None:
            return Response(status_code=204, headers={"Cache-Control": "public, max-age=3600"})
        return Response(
            content=mvt,
            status_code=200,
            media_type="application/vnd.mapbox-vector-tile",
            headers={"Cache-Control": "public, max-age=3600"},
        )
    finally:
        observe_tile_request(time.perf_counter() - started)


@app.get("/api/terrain/config", tags=["terrain"], response_model=TerrainConfigResponse)
def get_terrain_config() -> TerrainConfigResponse:
    return TerrainConfigResponse(
        tile_url=TERRAIN_TILE_URL_OVERRIDE or "/api/terrain/{z}/{x}/{y}.png",
        bounds=USBRL_BBOX,
        minzoom=TERRAIN_MIN_ZOOM,
        maxzoom=TERRAIN_MAX_ZOOM,
        tile_size=TERRAIN_TILE_SIZE,
        encoding="terrarium",
        provenance=TERRAIN_PROVENANCE,
    )


@app.get("/api/terrain/{z}/{x}/{y}.png", tags=["terrain"])
def get_terrain_tile(
    request: Request,
    z: int = FastAPIPath(ge=0, le=18),
    x: int = FastAPIPath(ge=0),
    y: int = FastAPIPath(ge=0),
) -> Response:
    started = time.perf_counter()
    try:
        tile = TERRAIN_STORE.get_tile(z, x, y)
        if tile is None:
            raise HTTPException(status_code=404, detail="terrain tile outside USBRL bounds")
        png_bytes, etag = tile
        headers = {
            "ETag": etag,
            "Cache-Control": "public, max-age=86400",
        }
        if_none_match = request.headers.get("if-none-match")
        if if_none_match and if_none_match.strip() == etag:
            return Response(status_code=304, headers=headers)
        return Response(
            content=png_bytes,
            status_code=200,
            media_type="image/png",
            headers=headers,
        )
    finally:
        observe_terrain_request(time.perf_counter() - started)


@app.get("/api/trains/{number}/runs", tags=["radar"], response_model=TrainRunsResponse)
def radar_train_runs(
    number: str = FastAPIPath(pattern=r"^\d{5}$"),
) -> TrainRunsResponse:
    if RADAR_ENGINE is None:
        raise HTTPException(status_code=503, detail="radar schedule engine is not configured")
    if number not in RADAR_ENGINE.templates:
        raise HTTPException(status_code=404, detail="train number not found in radar schedules")
    return TrainRunsResponse(train_number=number, runs=RADAR_ENGINE.train_runs(number))


@app.get(
    "/api/trains/{number}/runs/{start_date}/position",
    tags=["radar"],
    response_model=TrainPositionDetail,
)
def radar_train_position(
    number: str = FastAPIPath(pattern=r"^\d{5}$"),
    start_date: str = FastAPIPath(pattern=r"^\d{4}-\d{2}-\d{2}$"),
    t: str | None = Query(default=None, description="ISO-8601 query timestamp"),
) -> TrainPositionDetail:
    if RADAR_ENGINE is None:
        raise HTTPException(status_code=503, detail="radar schedule engine is not configured")
    query_dt = _parse_query_time_ist(t, RADAR_ENGINE)
    detail = RADAR_ENGINE.train_position(number, start_date, query_dt)
    if detail is None:
        raise HTTPException(
            status_code=404, detail="train run is not active or does not exist at query time"
        )
    return detail


@app.get(
    "/api/trains/{number}/runs/{start_date}/elevation",
    tags=["terrain", "radar"],
    response_model=TrainElevationProfileResponse,
)
def radar_train_elevation_profile(
    number: str = FastAPIPath(pattern=r"^\d{5}$"),
    start_date: str = FastAPIPath(pattern=r"^\d{4}-\d{2}-\d{2}$"),
) -> TrainElevationProfileResponse:
    if RADAR_ENGINE is None:
        raise HTTPException(status_code=503, detail="radar schedule engine is not configured")
    template = RADAR_ENGINE.templates.get(number)
    if template is None:
        raise HTTPException(status_code=404, detail="train number not found in radar schedules")
    run_exists = any(
        r.start_date_ist == start_date for r in RADAR_ENGINE.runs.get(number, ())
    )
    if not run_exists:
        raise HTTPException(status_code=404, detail="train run not found")
    if not template.corridor_3d_ready:
        raise HTTPException(
            status_code=404,
            detail="elevation profile is only available on corridor_3d_ready runs",
        )
    cache_key = (number, start_date)
    with _CACHE_LOCK:
        cached = _ELEVATION_PROFILE_CACHE.get(cache_key)
        if cached is not None:
            return cached
    legs_map = RADAR_ENGINE.get_train_legs(number)
    ordered_legs = [legs_map[k] for k in sorted(legs_map)]
    if not ordered_legs:
        raise HTTPException(status_code=404, detail="no route legs found for train")
    profile = build_train_elevation_profile(
        number,
        start_date,
        ordered_legs,
        corridor_3d_ready=template.corridor_3d_ready,
    )
    with _CACHE_LOCK:
        _ELEVATION_PROFILE_CACHE[cache_key] = profile
    return profile


@app.get("/api/sections/live-state", tags=["radar"], response_model=SectionLiveStateResponse)
def radar_section_live_state(
    bbox: str | None = Query(default=None, description="minLon,minLat,maxLon,maxLat"),
    t: str | None = Query(default=None, description="ISO-8601 query timestamp"),
) -> SectionLiveStateResponse:
    if RADAR_ENGINE is None:
        raise HTTPException(status_code=503, detail="radar schedule engine is not configured")
    parsed_bbox = _parse_bbox_param(bbox) if bbox else None
    query_dt = _parse_query_time_ist(t, RADAR_ENGINE)
    return SectionLiveStateResponse(
        query_time_ist=query_dt.isoformat(),
        sections=RADAR_ENGINE.section_live_state(
            query_dt, section_bboxes=SECTION_BBOX_MAP, bbox=parsed_bbox
        ),
    )


@app.get("/api/trains/nearby", tags=["radar"], response_model=NearbyTrainsResponse)
def radar_trains_nearby(
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    radius_km: float = Query(default=5.0, gt=0, le=50),
    from_min: float = Query(default=-15.0, ge=-180, le=0),
    to_min: float = Query(default=30.0, ge=0, le=240),
    at: str | None = Query(default=None, description="ISO-8601 query timestamp"),
) -> NearbyTrainsResponse:
    if RADAR_ENGINE is None or TRACKSIDE_RADAR is None:
        raise HTTPException(status_code=503, detail="trackside radar engine is not configured")
    query_dt = _parse_query_time_ist(at, RADAR_ENGINE)
    return TRACKSIDE_RADAR.query_nearby(
        lat,
        lon,
        radius_km=radius_km,
        from_min=from_min,
        to_min=to_min,
        query_ts_ist=query_dt,
    )


@app.post("/api/sightings", tags=["radar"], response_model=CrowdSightingResponse)
def post_crowd_sighting(
    payload: CrowdSightingRequest,
    request: Request,
) -> Response:
    if CROWD_SIGHTING_SERVICE is None:
        raise HTTPException(status_code=503, detail="crowd sighting service is not configured")
    ip = client_ip(request)
    try:
        result = CROWD_SIGHTING_SERVICE.submit_sighting(payload, ip)
    except SightingRateLimitError as error:
        limited = JSONResponse(
            status_code=429,
            content={"detail": str(error)},
            headers={"Retry-After": str(error.retry_after_seconds)},
        )
        apply_security_headers(limited)
        return limited
    except SightingRunNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (SightingGeofenceError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return JSONResponse(status_code=200, content=result.model_dump(mode="json"))


@app.get(
    "/api/sections/{section_id}/ripple",
    tags=["radar"],
    response_model=SectionRippleReport,
)
def section_ripple(
    section_id: str = FastAPIPath(min_length=4, max_length=64),
    t: str | None = Query(default=None, description="ISO-8601 query timestamp"),
    min_headway_min: float = Query(default=8.0, ge=1.0, le=60.0),
) -> SectionRippleReport:
    if RADAR_ENGINE is None:
        raise HTTPException(status_code=503, detail="radar schedule engine is not configured")
    if section_id not in SECTION_BBOX_MAP:
        raise HTTPException(status_code=404, detail="section not found in the declared graph")
    query_dt = _parse_query_time_ist(t, RADAR_ENGINE)
    return compute_section_ripple(
        section_id,
        RADAR_ENGINE,
        query_dt,
        min_headway_min=min_headway_min,
    )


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
