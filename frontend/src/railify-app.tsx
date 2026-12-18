import { FormEvent, lazy, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import type {
  ActiveTrainDescriptor,
  LiveElevationTelemetry,
  NationalBottleneck,
  NationalPulsePayload,
  SectionLiveState,
  TerrainConfigPayload,
  TrainElevationProfile,
  ViewportPayload,
  ViewportSection,
  ViewportStation,
} from "./rail-map-types";

const RailMap = lazy(() =>
  import("./rail-map").then((module) => ({ default: module.RailMap })),
);

type Provenance = {
  source_name: string;
  source_url: string;
  license: string;
  retrieved_at: string;
  confidence: string;
};

export type Station = {
  code: string;
  name: string;
  latitude: number;
  longitude: number;
  state_code: string;
  zone_code: string;
  provenance: Provenance;
};

type FacetItem = { code: string; name: string };
type StationFacets = { states: FacetItem[]; zones: FacetItem[] };

type GraphMetadata = {
  dataset_id: string;
  dataset_version: string;
  graph_checksum: string;
  bounds: [number, number, number, number];
  statistics: {
    station_count: number;
    directed_edge_count: number;
    weak_component_count?: number;
  };
  provenance: Provenance;
  coverage: { label: string; limitation: string };
};

type StationProfile = {
  station: Station;
  connections: { incoming: string[]; outgoing: string[] };
  metrics: {
    in_degree: number;
    out_degree: number;
    degree_centrality: number;
    betweenness_centrality: number | null;
    corridor_importance: number | null;
    metrics_status: "pending" | "computing" | "ready";
    formula: string;
    limitation: string;
  };
};

type Route = {
  stations: string[];
  distance_km: number;
  explanation: string;
  steps: Array<{
    from_code: string;
    to_code: string;
    distance_km: number;
    section_id: string;
    provenance: Provenance;
  }>;
};

type OperationalSummary = {
  dataset_version: string;
  coverage: { label: string; limitation: string };
  methodology: { section_utilisation: string; station_density: string; uncertainty: string };
  section_utilisation: Array<{ section_id: string; utilisation: number }>;
  station_density: Array<{ station_code: string; density_score: number; mean_delay_minutes: number }>;
  bottlenecks: Array<{ kind: string; id: string; score: number; reason: string }>;
};

type ConnectorStatus = { state: string; detail: string; retention_minutes: number };
type ReadyzPayload = {
  analytics_enabled?: boolean;
  forecasts_enabled?: boolean;
};
type ForecastEvaluation = {
  release_status: string;
  candidate: string;
  metric_gate_passed: boolean;
  reason: string;
  limitation: string;
  metrics: {
    historical_median_mae: number;
    rolling_mean_mae: number;
    gradient_boosting_mae: number;
    holdout_count: number;
  };
  by_horizon: Array<{
    horizon_minutes: number;
    historical_median_mae: number;
    rolling_mean_mae: number;
    gradient_boosting_mae: number;
  }>;
  calibration: Array<{
    lower_bound_minutes: number;
    upper_bound_minutes: number;
    count: number;
    mean_prediction_minutes: number;
    mean_actual_minutes: number;
    mae: number;
  }>;
  registry: {
    version: string;
    active_model_id: string | null;
  };
};

type ScenarioResult = {
  name: string;
  baseline: { max_utilisation: number };
  estimate: { max_utilisation: number; bottleneck_section_id: string };
  deltas: { max_utilisation: number };
  limitation: string;
};

type StationPage = {
  items: Station[];
  offset: number;
  limit: number;
  next_offset: number | null;
};

type RadarActivePayload = {
  reference_time_ist: string;
  query_time_ist: string;
  total_active_in_bbox?: number;
  data_provenance?: string;
  trains: ActiveTrainDescriptor[];
};

type UpcomingStopETA = {
  seq: number;
  station_code: string;
  is_halt: boolean;
  scheduled_arr_iso: string | null;
  estimated_arr_iso: string | null;
  estimated_dep_iso: string | null;
  projected_delay_min: number;
};

type TrainPositionDetail = {
  position: ActiveTrainDescriptor;
  upcoming_stops: UpcomingStopETA[];
};

type SectionLiveStatePayload = {
  query_time_ist: string;
  sections: SectionLiveState[];
};

type NearbyTrainItem = {
  run_id: string;
  train_number: string;
  start_date_ist: string;
  train_name: string;
  category: string;
  livery: string;
  section_id: string;
  direction_label: string;
  heading_deg: number;
  track_distance_m: number;
  delta_min: number;
  crossing_probability: number;
  confidence_tier: string;
  uncertainty_km: number;
  delay_min: number;
};

type NearbyTrainsPayload = {
  query_time_ist: string;
  latitude: number;
  longitude: number;
  radius_km: number;
  from_min: number;
  to_min: number;
  nearest_section_id: string | null;
  nearest_track_distance_m: number | null;
  just_passed: NearbyTrainItem[];
  approaching: NearbyTrainItem[];
};

type CrowdSightingResponse = {
  sighting_id: string;
  status: "accepted" | "quarantined";
  accepted: boolean;
  quarantine_reason: string | null;
  run_id: string;
  distance_to_track_m: number;
  spatial_diff_km: number | null;
  temporal_diff_min: number | null;
  corroborating_devices: number;
  corroborated: boolean;
  effective_confidence_tier: string | null;
  effective_uncertainty_km: number | null;
  ttl_minutes: number;
  message: string;
};

type RippleAffectedTrain = {
  run_id: string;
  train_number: string;
  name: string;
  direction: string;
  current_section_id: string;
  headway_gap_min: number;
  projected_ripple_delay_min: number;
  reason: string;
};

type SectionRippleReport = {
  section_id: string;
  query_time_ist: string;
  risk_level: "none" | "low" | "moderate" | "high";
  trigger_trains: string[];
  affected_trains: RippleAffectedTrain[];
  max_projected_ripple_min: number;
  downstream_sections: string[];
  summary: string;
};

const LIVERY_LABELS: Record<string, string> = {
  saffron_white: "Vande Bharat",
  amrit_orange_grey: "Amrit Bharat",
  crimson_rajdhani: "Rajdhani LHB",
  shatabdi_blue_silver: "Shatabdi / Jan Shatabdi",
  duronto_vinyl: "Duronto Vinyl",
  garib_rath_green: "Garib Rath",
  utkrisht_blue: "Superfast LHB",
  express_icf: "Express ICF",
  memu_silver_blue: "MEMU / Passenger",
  vistadome_green: "Vistadome",
  heritage_hill: "Heritage Hill",
};

function formatDeltaMin(deltaMin: number): string {
  const abs = Math.abs(Math.round(deltaMin));
  if (deltaMin < 0) return `${abs}m ago`;
  if (abs === 0) return "Passing now";
  return `in ${abs}m`;
}

class HttpStatusError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path);
  if (!response.ok) {
    const payload = (await response.json().catch(() => null)) as { detail?: string } | null;
    throw new HttpStatusError(
      response.status,
      payload?.detail ?? `Request failed (${response.status})`,
    );
  }
  return (await response.json()) as T;
}

async function getOptionalJson<T>(path: string): Promise<T | null> {
  try {
    return await getJson<T>(path);
  } catch (err) {
    if (err instanceof HttpStatusError && err.status === 503) {
      return null;
    }
    throw err;
  }
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = (await response.json().catch(() => null)) as { detail?: string } | null;
    throw new HttpStatusError(
      response.status,
      payload?.detail ?? `Request failed (${response.status})`,
    );
  }
  return (await response.json()) as T;
}

function sourceUrl(provenance: Provenance): string {
  try {
    return new URL(provenance.source_url).hostname;
  } catch {
    return provenance.source_url;
  }
}

function formatIstClock(epochMs: number): string {
  if (!epochMs) return "Loading IST clock…";
  const istMs = epochMs + 5.5 * 3600_000;
  const d = new Date(istMs);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} IST`;
}

function formatIsoTimeOnly(iso: string | null): string {
  if (!iso) return "—";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return iso;
  const d = new Date(ms + 5.5 * 3600_000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}

function formatOffsetLabel(offsetMin: number): string {
  if (offsetMin === 0) return "LIVE";
  const sign = offsetMin > 0 ? "+" : "-";
  const abs = Math.abs(offsetMin);
  const h = Math.floor(abs / 60);
  const m = abs % 60;
  return `${sign}${h}h ${String(m).padStart(2, "0")}m`;
}

function ProvenanceDetails({ provenance }: { provenance: Provenance }) {
  return (
    <dl className="provenance-list">
      <div>
        <dt>Source</dt>
        <dd>
          <a href={provenance.source_url}>{provenance.source_name}</a>
        </dd>
      </div>
      <div>
        <dt>Licence</dt>
        <dd>{provenance.license}</dd>
      </div>
      <div>
        <dt>Retrieved</dt>
        <dd>
          <time dateTime={provenance.retrieved_at}>{provenance.retrieved_at}</time>
        </dd>
      </div>
      <div>
        <dt>Confidence</dt>
        <dd>{provenance.confidence}</dd>
      </div>
    </dl>
  );
}

function buildHighlightCoordinates(
  route: Route | undefined,
  viewportSections: Map<string, ViewportSection>,
  knownStations: Map<string, { longitude: number; latitude: number }>,
): Array<[number, number]> {
  if (!route) return [];
  if (route.steps.length === 0) return [];
  const joined: Array<[number, number]> = [];
  for (const step of route.steps) {
    const section = viewportSections.get(step.section_id);
    let coords: Array<[number, number]> = [];
    if (section && section.coordinates.length >= 2) {
      coords =
        section.from_code === step.from_code
          ? section.coordinates
          : [...section.coordinates].reverse();
    } else {
      const fromStation = knownStations.get(step.from_code);
      const toStation = knownStations.get(step.to_code);
      if (fromStation && toStation) {
        coords = [
          [fromStation.longitude, fromStation.latitude],
          [toStation.longitude, toStation.latitude],
        ];
      }
    }
    for (const pt of coords) {
      const prev = joined[joined.length - 1];
      if (!prev || prev[0] !== pt[0] || prev[1] !== pt[1]) {
        joined.push(pt);
      }
    }
  }
  return joined;
}

function ElevationProfileSvg({
  profile,
  telemetry,
}: {
  profile: TrainElevationProfile;
  telemetry: LiveElevationTelemetry | null;
}) {
  const width = 320;
  const height = 84;
  const padX = 8;
  const padY = 10;
  const pts = profile.points;
  if (pts.length < 2) return null;

  const totalKm = Math.max(1, profile.total_km);
  const minE = Math.min(250, profile.min_elevation_m);
  const maxE = Math.max(minE + 100, profile.max_elevation_m);
  const xFor = (km: number) => padX + (km / totalKm) * (width - 2 * padX);
  const yFor = (z: number) =>
    height - padY - ((z - minE) / (maxE - minE)) * (height - 2 * padY);

  const groundPath = pts
    .map((pt, i) => `${i === 0 ? "M" : "L"}${xFor(pt.cum_km).toFixed(1)},${yFor(pt.ground_elevation_m).toFixed(1)}`)
    .join(" ");
  const deckPath = pts
    .map((pt, i) => `${i === 0 ? "M" : "L"}${xFor(pt.cum_km).toFixed(1)},${yFor(pt.z_m).toFixed(1)}`)
    .join(" ");

  const dotX = telemetry ? xFor(telemetry.cum_km) : xFor(pts[0].cum_km);
  const dotY = telemetry ? yFor(telemetry.z_m) : yFor(pts[0].z_m);

  return (
    <svg
      className="elevation-svg"
      data-testid="elevation-profile-svg"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="USBRL track and terrain elevation profile"
    >
      <path d={groundPath} fill="none" stroke="#8b7355" strokeWidth="1.5" strokeDasharray="3 2" />
      <path d={deckPath} fill="none" stroke="#36f1cd" strokeWidth="2" />
      {profile.engineering_spans.map((span) => {
        const cx = xFor(0.5 * (span.start_cum_km + span.end_cum_km));
        const cy = yFor(span.deck_elevation_m);
        return (
          <g key={span.id}>
            <line
              x1={xFor(span.start_cum_km)}
              x2={xFor(span.end_cum_km)}
              y1={cy}
              y2={cy}
              stroke={span.kind === "bridge" ? "#f4b84b" : "#a78bfa"}
              strokeWidth="3.5"
            />
            <circle cx={cx} cy={cy} r="2.5" fill={span.kind === "bridge" ? "#f4b84b" : "#a78bfa"} />
          </g>
        );
      })}
      <circle
        data-testid="elevation-live-dot"
        cx={dotX}
        cy={dotY}
        r="4.5"
        fill="#ff9933"
        stroke="#ffffff"
        strokeWidth="1.5"
      />
    </svg>
  );
}

export function App() {
  const [metadata, setMetadata] = useState<GraphMetadata | null>(null);
  const [facets, setFacets] = useState<StationFacets>({ states: [], zones: [] });
  const [analytics, setAnalytics] = useState<OperationalSummary | null>(null);
  const [connector, setConnector] = useState<ConnectorStatus | null>(null);
  const [forecast, setForecast] = useState<ForecastEvaluation | null>(null);

  const [scenarioKind, setScenarioKind] = useState<"new_train" | "maintenance_block">("new_train");
  const [scenarioSectionId, setScenarioSectionId] = useState("");
  const [scenarioAmount, setScenarioAmount] = useState("1");
  const [scenarioResult, setScenarioResult] = useState<ScenarioResult | null>(null);
  const [isScenarioLoading, setIsScenarioLoading] = useState(false);

  const [profile, setProfile] = useState<StationProfile | null>(null);
  const [fromCode, setFromCode] = useState("");
  const [toCode, setToCode] = useState("");
  const [fromOptions, setFromOptions] = useState<Station[]>([]);
  const [toOptions, setToOptions] = useState<Station[]>([]);
  const [routes, setRoutes] = useState<Route[]>([]);

  const [search, setSearch] = useState("");
  const [stateFilter, setStateFilter] = useState("all");
  const [zoneFilter, setZoneFilter] = useState("all");
  const [stationOffset, setStationOffset] = useState(0);
  const [stationPage, setStationPage] = useState<StationPage>({
    items: [],
    offset: 0,
    limit: 50,
    next_offset: null,
  });

  const [viewportInfo, setViewportInfo] = useState<{
    stationCount: number;
    truncated: boolean;
  }>({ stationCount: 0, truncated: false });
  const [viewportSections, setViewportSections] = useState<Map<string, ViewportSection>>(
    () => new Map(),
  );
  const [knownStations, setKnownStations] = useState<
    Map<string, { longitude: number; latitude: number }>
  >(() => new Map());

  // Phase 2 Radar & Time-Scrub state
  const [referenceTimeMs, setReferenceTimeMs] = useState<number>(0);
  const [scrubOffsetMin, setScrubOffsetMin] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [playSpeed, setPlaySpeed] = useState<number>(30);
  const [showHeatmap, setShowHeatmap] = useState<boolean>(false);
  const [activeTrains, setActiveTrains] = useState<ActiveTrainDescriptor[]>([]);
  const [totalActiveInBbox, setTotalActiveInBbox] = useState<number>(0);
  const [nationalPulse, setNationalPulse] = useState<NationalPulsePayload | null>(null);
  const [viewportBbox, setViewportBbox] = useState<string | null>(null);
  const [viewportZoom, setViewportZoom] = useState<number>(5.0);
  const [sectionStates, setSectionStates] = useState<SectionLiveState[]>([]);
  const [selectedTrainRunId, setSelectedTrainRunId] = useState<string | undefined>(undefined);
  const [trainDetail, setTrainDetail] = useState<TrainPositionDetail | null>(null);

  // Phase 5 3D Terrain, Camera-Follow, Provenance & Elevation Telemetry state
  const [provenanceFilter, setProvenanceFilter] = useState<"all" | "real_timetable">("all");
  const [terrainConfig, setTerrainConfig] = useState<TerrainConfigPayload | null>(null);
  const [elevationProfile, setElevationProfile] = useState<TrainElevationProfile | null>(null);
  const [followTrain, setFollowTrain] = useState<boolean>(false);
  const [followPaused, setFollowPaused] = useState<boolean>(false);
  const [liveTelemetry, setLiveTelemetry] = useState<LiveElevationTelemetry | null>(null);

  // Phase 3 Trackside Radar, Pin-Drop, Crowd Sighting & Ripple state
  const [showTracksideDrawer, setShowTracksideDrawer] = useState<boolean>(false);
  const [pinDropMode, setPinDropMode] = useState<boolean>(false);
  const [pinnedLocation, setPinnedLocation] = useState<{
    latitude: number;
    longitude: number;
    label: string;
  } | null>(null);
  const [flyToTarget, setFlyToTarget] = useState<{
    latitude: number;
    longitude: number;
    zoom?: number;
    nonce: number;
  } | null>(null);
  const [tracksideRadiusKm, setTracksideRadiusKm] = useState<number>(5);
  const [nearbyTrains, setNearbyTrains] = useState<NearbyTrainsPayload | null>(null);
  const [isNearbyLoading, setIsNearbyLoading] = useState<boolean>(false);
  const [sightingFeedback, setSightingFeedback] = useState<
    Record<string, { status: string; message: string }>
  >({});
  const [submittingSightingRunId, setSubmittingSightingRunId] = useState<string | null>(null);
  const [radarRefreshNonce, setRadarRefreshNonce] = useState<number>(0);
  const [rippleReport, setRippleReport] = useState<SectionRippleReport | null>(null);
  const [deviceId] = useState<string>(() => {
    try {
      const existing = window.sessionStorage.getItem("railify_device_id");
      if (existing) return existing;
      const generated = `web-${Math.random().toString(36).slice(2, 12)}`;
      window.sessionStorage.setItem("railify_device_id", generated);
      return generated;
    } catch {
      return "web-spotter-1";
    }
  });

  const [message, setMessage] = useState("Loading the declared graph snapshot…");
  const [isInitialLoading, setIsInitialLoading] = useState(true);
  const [isProfileLoading, setIsProfileLoading] = useState(false);
  const [isRouteLoading, setIsRouteLoading] = useState(false);
  const [error, setError] = useState("");

  const queryTimeMs = useMemo(
    () => (referenceTimeMs ? referenceTimeMs + scrubOffsetMin * 60_000 : 0),
    [referenceTimeMs, scrubOffsetMin],
  );

  const recordStations = useCallback(
    (items: Array<Pick<ViewportStation, "code" | "longitude" | "latitude">>) => {
      if (items.length === 0) return;
      setKnownStations((prev) => {
        const next = new Map(prev);
        for (const item of items) {
          next.set(item.code, { longitude: item.longitude, latitude: item.latitude });
        }
        return next;
      });
    },
    [],
  );

  const loadProfile = useCallback(
    async (code: string) => {
      setIsProfileLoading(true);
      try {
        const nextProfile = await getJson<StationProfile>(
          `/api/stations/${encodeURIComponent(code)}`,
        );
        setProfile(nextProfile);
        recordStations([nextProfile.station]);
        setMessage(`Station selected: ${nextProfile.station.name}.`);
        setError("");
      } catch (requestError) {
        setError(
          requestError instanceof Error ? requestError.message : "Could not load station profile.",
        );
      } finally {
        setIsProfileLoading(false);
      }
    },
    [recordStations],
  );

  useEffect(() => {
    let isCurrent = true;
    void Promise.all([
      getJson<GraphMetadata>("/api/graph"),
      getJson<StationFacets>("/api/stations/facets"),
      getJson<ConnectorStatus>("/api/connectors/status"),
      getOptionalJson<ReadyzPayload>("/readyz"),
      getOptionalJson<RadarActivePayload>("/api/radar/active?zoom=4.3"),
      getOptionalJson<NationalPulsePayload>("/api/radar/pulse"),
      getOptionalJson<TerrainConfigPayload>("/api/terrain/config"),
    ])
      .then(
        async ([
          nextMetadata,
          nextFacets,
          nextConnector,
          nextReadyz,
          nextRadar,
          nextPulse,
          nextTerrain,
        ]) => {
          if (!isCurrent) return;
          setMetadata(nextMetadata);
          setFacets(nextFacets);
          setConnector(nextConnector);
          if (nextTerrain) {
            setTerrainConfig(nextTerrain);
          }
          if (nextPulse) {
            setNationalPulse(nextPulse);
          }
          if (nextRadar) {
            setReferenceTimeMs(Date.parse(nextRadar.reference_time_ist));
            setActiveTrains(nextRadar.trains);
            setTotalActiveInBbox(nextRadar.total_active_in_bbox ?? nextRadar.trains.length);
          }
          const [nextAnalytics, nextForecast] = await Promise.all([
            nextReadyz?.analytics_enabled !== false
              ? getOptionalJson<OperationalSummary>("/api/analytics/summary")
              : Promise.resolve(null),
            nextReadyz?.forecasts_enabled !== false
              ? getOptionalJson<ForecastEvaluation>("/api/forecasts/evaluation")
              : Promise.resolve(null),
          ]);
          if (!isCurrent) return;
          setAnalytics(nextAnalytics);
          setForecast(nextForecast);
          if (nextAnalytics && nextAnalytics.section_utilisation.length > 0) {
            setScenarioSectionId(nextAnalytics.section_utilisation[0].section_id);
          }
          setMessage("Declared graph and Phase 2 radar ready.");
        },
      )
      .catch((requestError: unknown) => {
        if (!isCurrent) return;
        setError(requestError instanceof Error ? requestError.message : "Could not load the graph.");
      })
      .finally(() => {
        if (isCurrent) setIsInitialLoading(false);
      });
    return () => {
      isCurrent = false;
    };
  }, []);

  // Fetch radar active trains, National Pulse & live section state on scrub/viewport/refresh
  useEffect(() => {
    if (!queryTimeMs) return;
    let isCurrent = true;
    const timer = window.setTimeout(() => {
      const iso = new Date(queryTimeMs).toISOString();
      const radarParams = new URLSearchParams({
        t: iso,
        zoom: viewportZoom.toFixed(2),
        data_provenance: provenanceFilter,
      });
      if (viewportBbox) {
        radarParams.set("bbox", viewportBbox);
      }
      const stateParams = new URLSearchParams({ t: iso });
      if (viewportBbox) {
        stateParams.set("bbox", viewportBbox);
      }
      void Promise.all([
        getOptionalJson<RadarActivePayload>(`/api/radar/active?${radarParams.toString()}`),
        getOptionalJson<SectionLiveStatePayload>(
          `/api/sections/live-state?${stateParams.toString()}`,
        ),
        getOptionalJson<NationalPulsePayload>(
          `/api/radar/pulse?at=${encodeURIComponent(iso)}&data_provenance=${encodeURIComponent(provenanceFilter)}`,
        ),
      ])
        .then(([radarPayload, statePayload, pulsePayload]) => {
          if (!isCurrent) return;
          if (radarPayload) {
            setActiveTrains(radarPayload.trains);
            setTotalActiveInBbox(radarPayload.total_active_in_bbox ?? radarPayload.trains.length);
          }
          if (statePayload) setSectionStates(statePayload.sections);
          if (pulsePayload) setNationalPulse(pulsePayload);
        })
        .catch(() => undefined);
    }, 120);
    return () => {
      isCurrent = false;
      window.clearTimeout(timer);
    };
  }, [queryTimeMs, showHeatmap, radarRefreshNonce, viewportBbox, viewportZoom, provenanceFilter]);

  // Query bidirectional Trackside Radar whenever pinned location, radius, or scrub time changes
  useEffect(() => {
    if (!pinnedLocation || !queryTimeMs) return;
    let isCurrent = true;
    const timer = window.setTimeout(() => {
      setIsNearbyLoading(true);
      const iso = new Date(queryTimeMs).toISOString();
      const params = new URLSearchParams({
        lat: pinnedLocation.latitude.toFixed(6),
        lon: pinnedLocation.longitude.toFixed(6),
        radius_km: String(tracksideRadiusKm),
        from_min: "-15",
        to_min: "30",
        at: iso,
      });
      void getOptionalJson<NearbyTrainsPayload>(`/api/trains/nearby?${params.toString()}`)
        .then((payload) => {
          if (isCurrent && payload) setNearbyTrains(payload);
        })
        .catch((requestError: unknown) => {
          if (!isCurrent) return;
          setError(
            requestError instanceof Error
              ? requestError.message
              : "Could not load trackside radar.",
          );
        })
        .finally(() => {
          if (isCurrent) setIsNearbyLoading(false);
        });
    }, 30);
    return () => {
      isCurrent = false;
      window.clearTimeout(timer);
    };
  }, [pinnedLocation, tracksideRadiusKm, queryTimeMs, radarRefreshNonce]);

  // Load ripple detail for selected train's section if ripple risk is present
  useEffect(() => {
    if (!trainDetail || !queryTimeMs) return;
    const secState = sectionStates.find((s) => s.section_id === trainDetail.position.section_id);
    if (!secState || !secState.ripple_risk || secState.ripple_risk === "none") return;
    let isCurrent = true;
    const iso = new Date(queryTimeMs).toISOString();
    void getOptionalJson<SectionRippleReport>(
      `/api/sections/${encodeURIComponent(secState.section_id)}/ripple?t=${encodeURIComponent(iso)}`,
    )
      .then((rep) => {
        if (isCurrent && rep) setRippleReport(rep);
      })
      .catch(() => undefined);
    return () => {
      isCurrent = false;
    };
  }, [trainDetail, sectionStates, queryTimeMs]);

  // Advance scrub offset periodically while playing
  useEffect(() => {
    if (!isPlaying) return;
    const interval = window.setInterval(() => {
      setScrubOffsetMin((prev) => {
        const step = Math.max(1, Math.round(playSpeed / 30));
        const next = prev + step;
        if (next > 240) {
          setIsPlaying(false);
          return 240;
        }
        return next;
      });
    }, 2000);
    return () => window.clearInterval(interval);
  }, [isPlaying, playSpeed]);

  // Load Train Inspector detail when a train is selected
  useEffect(() => {
    if (!selectedTrainRunId || !queryTimeMs) {
      return;
    }
    const [trainNumber, startDate] = selectedTrainRunId.split(":");
    if (!trainNumber || !startDate) return;
    let isCurrent = true;
    const iso = new Date(queryTimeMs).toISOString();
    void getOptionalJson<TrainPositionDetail>(
      `/api/trains/${encodeURIComponent(trainNumber)}/runs/${encodeURIComponent(startDate)}/position?t=${encodeURIComponent(iso)}`,
    )
      .then((detail) => {
        if (isCurrent && detail) setTrainDetail(detail);
      })
      .catch(() => undefined);
    return () => {
      isCurrent = false;
    };
  }, [selectedTrainRunId, queryTimeMs, radarRefreshNonce]);

  // Load USBRL elevation & engineering bridge/tunnel profile for corridor_3d_ready trains
  useEffect(() => {
    if (!selectedTrainRunId) {
      return;
    }
    const [trainNumber, startDate] = selectedTrainRunId.split(":");
    const activeMatch = activeTrains.find((t) => t.run_id === selectedTrainRunId);
    const is3dCandidate =
      trainDetail?.position.corridor_3d_ready ||
      activeMatch?.corridor_3d_ready ||
      trainNumber === "26401" ||
      trainNumber === "14612";
    if (!trainNumber || !startDate || !is3dCandidate) {
      return;
    }
    if (
      elevationProfile &&
      elevationProfile.train_number === trainNumber &&
      elevationProfile.start_date_ist === startDate
    ) {
      return;
    }
    let isCurrent = true;
    void getOptionalJson<TrainElevationProfile>(
      `/api/trains/${encodeURIComponent(trainNumber)}/runs/${encodeURIComponent(startDate)}/elevation`,
    )
      .then((profile) => {
        if (isCurrent) setElevationProfile(profile);
      })
      .catch(() => {
        if (isCurrent) setElevationProfile(null);
      });
    return () => {
      isCurrent = false;
    };
  }, [selectedTrainRunId, trainDetail, activeTrains, elevationProfile]);

  const activeElevationProfile = useMemo(() => {
    if (!selectedTrainRunId || !elevationProfile) return null;
    const [trainNumber, startDate] = selectedTrainRunId.split(":");
    if (
      elevationProfile.train_number !== trainNumber ||
      elevationProfile.start_date_ist !== startDate
    ) {
      return null;
    }
    return elevationProfile;
  }, [selectedTrainRunId, elevationProfile]);

  const is3dRideMode = useMemo(() => {
    if (!followTrain || !selectedTrainRunId) return false;
    const activeMatch = activeTrains.find((t) => t.run_id === selectedTrainRunId);
    return Boolean(
      trainDetail?.position.corridor_3d_ready ||
        activeMatch?.corridor_3d_ready ||
        selectedTrainRunId.startsWith("26401:") ||
        selectedTrainRunId.startsWith("14612:"),
    );
  }, [followTrain, selectedTrainRunId, trainDetail, activeTrains]);

  const launchChenabBridge3dRide = useCallback(() => {
    const preferred =
      activeTrains.find((t) => t.corridor_3d_ready && t.train_number === "26401") ??
      activeTrains.find((t) => t.corridor_3d_ready);
    const targetRunId = preferred?.run_id ?? "26401:2026-07-02";
    setShowTracksideDrawer(false);
    setPinDropMode(false);
    setRippleReport(null);
    setTrainDetail((prev) => (prev?.position.run_id === targetRunId ? prev : null));
    setSelectedTrainRunId(targetRunId);
    setScrubOffsetMin(-16);
    setPlaySpeed(30);
    setIsPlaying(true);
    setFollowPaused(false);
    setFollowTrain(true);
    setFlyToTarget({ latitude: 33.1499, longitude: 74.8844, zoom: 13.6, nonce: Date.now() });
    setMessage("Launched Chenab Bridge 3D Engineering Ride (Train 26401).");
  }, [activeTrains]);

  useEffect(() => {
    let isCurrent = true;
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams();
      if (search.trim()) params.set("q", search.trim());
      if (stateFilter !== "all") params.set("state", stateFilter);
      if (zoneFilter !== "all") params.set("zone", zoneFilter);
      params.set("limit", "50");
      params.set("offset", String(stationOffset));
      void getJson<StationPage>(`/api/stations?${params.toString()}`)
        .then((page) => {
          if (!isCurrent) return;
          setStationPage(page);
          recordStations(page.items);
        })
        .catch((requestError: unknown) => {
          if (!isCurrent) return;
          setError(
            requestError instanceof Error ? requestError.message : "Could not search stations.",
          );
        });
    }, 150);
    return () => {
      isCurrent = false;
      window.clearTimeout(timer);
    };
  }, [search, stateFilter, zoneFilter, stationOffset, recordStations]);

  useEffect(() => {
    const query = fromCode.trim();
    if (!query) return;
    let isCurrent = true;
    const timer = window.setTimeout(() => {
      void getJson<StationPage>(`/api/stations?q=${encodeURIComponent(query)}&limit=20`)
        .then((page) => {
          if (!isCurrent) return;
          setFromOptions(page.items);
          recordStations(page.items);
        })
        .catch(() => undefined);
    }, 150);
    return () => {
      isCurrent = false;
      window.clearTimeout(timer);
    };
  }, [fromCode, recordStations]);

  useEffect(() => {
    const query = toCode.trim();
    if (!query) return;
    let isCurrent = true;
    const timer = window.setTimeout(() => {
      void getJson<StationPage>(`/api/stations?q=${encodeURIComponent(query)}&limit=20`)
        .then((page) => {
          if (!isCurrent) return;
          setToOptions(page.items);
          recordStations(page.items);
        })
        .catch(() => undefined);
    }, 150);
    return () => {
      isCurrent = false;
      window.clearTimeout(timer);
    };
  }, [toCode, recordStations]);

  const handleViewportData = useCallback(
    (payload: ViewportPayload) => {
      setViewportInfo({
        stationCount: payload.stations.length,
        truncated: payload.truncated,
      });
      setViewportSections(new Map(payload.sections.map((sec) => [sec.id, sec])));
      recordStations(payload.stations);
    },
    [recordStations],
  );

  const highlightCoordinates = useMemo(
    () => buildHighlightCoordinates(routes[0], viewportSections, knownStations),
    [routes, viewportSections, knownStations],
  );

  const topUtilisations = useMemo(
    () =>
      [...(analytics?.section_utilisation ?? [])]
        .sort((a, b) => b.utilisation - a.utilisation)
        .slice(0, 5),
    [analytics],
  );

  const topBottlenecks = useMemo(
    () =>
      [...(analytics?.bottlenecks ?? [])]
        .sort((a, b) => b.score - a.score)
        .slice(0, 5),
    [analytics],
  );

  const topStationDelays = useMemo(
    () =>
      [...(analytics?.station_density ?? [])]
        .sort((a, b) => b.density_score - a.density_score)
        .slice(0, 5),
    [analytics],
  );

  const submitRoute = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const origin = fromCode.trim().toUpperCase();
    const destination = toCode.trim().toUpperCase();
    if (!origin || !destination) return;
    setError("");
    setIsRouteLoading(true);
    setMessage("Calculating the minimum declared-distance route…");
    try {
      const response = await getJson<{ routes: Route[] }>(
        `/api/routes?from_code=${encodeURIComponent(origin)}&to_code=${encodeURIComponent(destination)}&alternatives=3`,
      );
      setRoutes(response.routes);
      setMessage(
        response.routes.length > 1
          ? `${response.routes.length} declared route options ready.`
          : "One declared route is available in this bounded graph.",
      );
    } catch (requestError) {
      setRoutes([]);
      setError(requestError instanceof Error ? requestError.message : "Could not compare routes.");
    } finally {
      setIsRouteLoading(false);
    }
  };

  const submitScenario = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!scenarioSectionId) return;
    const value = Number(scenarioAmount);
    setIsScenarioLoading(true);
    setError("");
    try {
      const action =
        scenarioKind === "new_train"
          ? { kind: scenarioKind, section_id: scenarioSectionId, additional_units: value }
          : {
              kind: scenarioKind,
              section_id: scenarioSectionId,
              capacity_reduction_fraction: value,
            };
      setScenarioResult(
        await postJson<ScenarioResult>("/api/scenarios/evaluate", {
          name:
            scenarioKind === "new_train"
              ? "Additional train estimate"
              : "Maintenance block estimate",
          actions: [action],
        }),
      );
      setMessage("Scenario estimate ready.");
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : "Could not evaluate scenario.",
      );
    } finally {
      setIsScenarioLoading(false);
    }
  };

  const canCompareRoutes =
    !isInitialLoading && !isRouteLoading && fromCode.trim().length >= 2 && toCode.trim().length >= 2;

  const rippleSections = useMemo(() => {
    const rank: Record<string, number> = { high: 3, moderate: 2, low: 1 };
    return sectionStates
      .filter((sec) => sec.ripple_risk && sec.ripple_risk !== "none")
      .sort((a, b) => {
        const diff = (rank[b.ripple_risk ?? ""] ?? 0) - (rank[a.ripple_risk ?? ""] ?? 0);
        if (diff !== 0) return diff;
        return (b.ripple_affected_count ?? 0) - (a.ripple_affected_count ?? 0);
      })
      .slice(0, 6);
  }, [sectionStates]);

  const selectTracksidePoint = useCallback(
    (latitude: number, longitude: number, label: string, zoom?: number) => {
      setShowTracksideDrawer(true);
      setPinDropMode(false);
      setPinnedLocation({ latitude, longitude, label });
      setFlyToTarget({ latitude, longitude, zoom: zoom ?? 9.5, nonce: Date.now() });
      setMessage(`Trackside Radar pinned to ${label}.`);
    },
    [],
  );

  const handleUseMyGps = () => {
    if (!navigator.geolocation) {
      setError("Browser geolocation is unavailable; drop a pin on any track instead.");
      return;
    }
    setMessage("Locating your GPS position for Trackside Radar…");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        selectTracksidePoint(
          pos.coords.latitude,
          pos.coords.longitude,
          "My GPS Location",
          11.0,
        );
      },
      () => {
        setError("GPS permission denied or unavailable; drop a pin or pick a corridor preset.");
      },
      { enableHighAccuracy: true, timeout: 6000 },
    );
  };

  const inspectRippleSection = async (sectionId: string) => {
    const iso = queryTimeMs ? new Date(queryTimeMs).toISOString() : "";
    const suffix = iso ? `?t=${encodeURIComponent(iso)}` : "";
    try {
      const rep = await getOptionalJson<SectionRippleReport>(
        `/api/sections/${encodeURIComponent(sectionId)}/ripple${suffix}`,
      );
      if (rep) {
        setRippleReport(rep);
        setMessage(`Ripple inspection loaded for ${sectionId}.`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load ripple report.");
    }
  };

  const submitSighting = async (item: NearbyTrainItem) => {
    if (!pinnedLocation) return;
    setSubmittingSightingRunId(item.run_id);
    setError("");
    try {
      const iso = queryTimeMs ? new Date(queryTimeMs).toISOString() : undefined;
      const resp = await postJson<CrowdSightingResponse>("/api/sightings", {
        train_number: item.train_number,
        start_date_ist: item.start_date_ist,
        latitude: pinnedLocation.latitude,
        longitude: pinnedLocation.longitude,
        device_id: deviceId,
        observed_at: iso,
      });
      setSightingFeedback((prev) => ({
        ...prev,
        [item.run_id]: { status: resp.status, message: resp.message },
      }));
      setRadarRefreshNonce((n) => n + 1);
      setMessage(resp.message);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Could not submit sighting.";
      setSightingFeedback((prev) => ({
        ...prev,
        [item.run_id]: { status: "rejected", message: msg },
      }));
    } finally {
      setSubmittingSightingRunId(null);
    }
  };

  return (
    <div className="app-shell">
      <a className="skip-link" href="#explorer">
        Skip map controls
      </a>
      <header className="topbar">
        <div>
          <h1>Railify</h1>
          <p className="product-label">Schedule-first live rail intelligence</p>
        </div>
        <p className="coverage-status">
          <strong>Coverage:</strong> {metadata?.coverage.label ?? "loading"}
        </p>
      </header>

      <main>
        <section className="intro" aria-labelledby="explorer-heading">
          <h2 id="explorer-heading">
            {metadata && metadata.statistics.station_count > 100
              ? "National radar & graph explorer"
              : "Dual-corridor radar & graph explorer"}
          </h2>
          <p>
            {metadata?.coverage.limitation ?? "Loading declared coverage and provenance."}
          </p>
        </section>

        <p className="screen-reader-status" aria-live="polite">
          {message}
        </p>
        {error && (
          <p className="error-banner" role="alert">
            <strong>Explorer request failed.</strong> {error}
          </p>
        )}

        <section
          className="explorer-grid"
          id="explorer"
          aria-label="Railify graph explorer"
          aria-busy={isInitialLoading}
        >
          <div className="map-panel" aria-busy={isInitialLoading}>
            <div className="map-panel-head">
              <div>
                <p className="panel-label">Live radar view</p>
                <h3>{metadata?.coverage.label ?? "Declared network"}</h3>
              </div>
              <div className="map-head-actions">
                <button
                  type="button"
                  className={showTracksideDrawer ? "toggle-button is-active" : "toggle-button"}
                  aria-pressed={showTracksideDrawer}
                  onClick={() => setShowTracksideDrawer((prev) => !prev)}
                >
                  Trackside Radar
                </button>
                <button
                  type="button"
                  className={pinDropMode ? "toggle-button is-active" : "toggle-button"}
                  aria-pressed={pinDropMode}
                  onClick={() => {
                    setShowTracksideDrawer(true);
                    setPinDropMode((prev) => !prev);
                  }}
                >
                  {pinDropMode ? "Click Map to Drop Pin…" : "Drop Pin on Map"}
                </button>
                <button
                  type="button"
                  className={showHeatmap ? "toggle-button is-active" : "toggle-button"}
                  aria-pressed={showHeatmap}
                  onClick={() => setShowHeatmap((prev) => !prev)}
                >
                  Corridor Heatmap: {showHeatmap ? "On" : "Off"}
                </button>
                <span className="map-scale">
                  {activeTrains.length}
                  {totalActiveInBbox > activeTrains.length ? `/${totalActiveInBbox}` : ""} trains ·{" "}
                  {viewportInfo.stationCount} in view
                  {viewportInfo.truncated ? " (capped)" : ""}
                </span>
              </div>
            </div>

            <div className="national-pulse-strip" data-testid="national-pulse-strip" aria-label="National Pulse HUD">
              <div className="pulse-metrics">
                <span className="pulse-pill">
                  <strong>{nationalPulse?.active_trains ?? activeTrains.length}</strong> active
                </span>
                <span className="pulse-pill">
                  <strong>{nationalPulse ? `${nationalPulse.on_time_pct}%` : "—"}</strong> on-time
                </span>
                <span className="pulse-pill">
                  <strong>{nationalPulse ? `+${nationalPulse.mean_delay_min}m` : "—"}</strong> mean delay
                </span>
                <span
                  className="pulse-provenance"
                  data-provenance={nationalPulse?.data_provenance ?? "loading"}
                >
                  {nationalPulse
                    ? nationalPulse.data_provenance.replace(/_/g, " ")
                    : "loading"}
                </span>
                <span
                  className="pulse-live-feed"
                  data-testid="pulse-live-feed-status"
                  data-sweeper-state={nationalPulse?.sweeper_state ?? "disabled"}
                  title={
                    nationalPulse?.last_sweep_age_sec != null
                      ? `Last junction sweep ${Math.round(nationalPulse.last_sweep_age_sec)}s ago`
                      : "Junction board sweeper telemetry"
                  }
                >
                  {nationalPulse?.sweeper_state === "healthy"
                    ? `Live Feed${
                        (nationalPulse.live_anchored_count ?? 0) > 0
                          ? ` (${nationalPulse.live_anchored_count} anchored)`
                          : ""
                      }`
                    : nationalPulse?.sweeper_state === "degraded_circuit_open"
                      ? "Live Feed: Fallback"
                      : "Feed: Schedule"}
                </span>
                <button
                  type="button"
                  className={
                    provenanceFilter === "real_timetable"
                      ? "provenance-toggle is-active"
                      : "provenance-toggle"
                  }
                  data-testid="provenance-filter-toggle"
                  aria-pressed={provenanceFilter === "real_timetable"}
                  onClick={() =>
                    setProvenanceFilter((prev) =>
                      prev === "all" ? "real_timetable" : "all",
                    )
                  }
                >
                  {provenanceFilter === "real_timetable" ? "Real Schedules Only" : "All Schedules"}
                </button>
              </div>
              <div className="pulse-chips">
                <button
                  type="button"
                  className="corridor-chip"
                  onClick={() => {
                    setFollowTrain(false);
                    setFlyToTarget({ latitude: 22.6, longitude: 78.9, zoom: 4.5, nonce: Date.now() });
                    setMessage("Zoomed to All India view.");
                  }}
                >
                  All India
                </button>
                <button
                  type="button"
                  className="corridor-chip"
                  onClick={() => {
                    setFollowTrain(false);
                    setFlyToTarget({ latitude: 26.4539, longitude: 80.3512, zoom: 7.2, nonce: Date.now() });
                    setMessage("Focused Delhi–Prayagraj Trunk.");
                  }}
                >
                  Delhi–Prayagraj Trunk
                </button>
                <button
                  type="button"
                  className="corridor-chip"
                  onClick={() => {
                    setFollowTrain(false);
                    setFlyToTarget({ latitude: 33.25, longitude: 75.0, zoom: 9.8, nonce: Date.now() });
                    setMessage("Focused Chenab Bridge / USBRL.");
                  }}
                >
                  Chenab Bridge / USBRL
                </button>
                <button
                  type="button"
                  className="chenab-3d-btn"
                  data-testid="launch-chenab-3d-btn"
                  onClick={launchChenabBridge3dRide}
                >
                  Launch Chenab Bridge 3D Ride
                </button>
                {nationalPulse
                  ? nationalPulse.top_bottlenecks.slice(0, 3).map((bn: NationalBottleneck) => (
                      <button
                        key={bn.section_id}
                        type="button"
                        className={`bottleneck-chip risk-${bn.ripple_risk}`}
                        data-testid={`bottleneck-${bn.section_id}`}
                        onClick={() => {
                          setShowHeatmap(true);
                          setFlyToTarget({
                            latitude: bn.center_lat,
                            longitude: bn.center_lon,
                            zoom: 9.8,
                            nonce: Date.now(),
                          });
                          void inspectRippleSection(bn.section_id);
                        }}
                      >
                        <strong>{bn.label}</strong>
                        <span>+{bn.mean_delay_min}m</span>
                      </button>
                    ))
                  : [0, 1, 2].map((idx) => (
                      <span
                        key={idx}
                        className="bottleneck-chip bottleneck-placeholder"
                        aria-hidden="true"
                      >
                        <strong>XXXX-XXXX</strong>
                        <span>+0.0m</span>
                      </span>
                    ))}
              </div>
            </div>
            <div className="map-canvas-wrap">
              <Suspense fallback={<div className="map-loading">Loading map renderer…</div>}>
                <RailMap
                  bounds={metadata?.bounds}
                  selectedCode={profile?.station.code}
                  selectedStation={profile?.station ?? null}
                  highlightCoordinates={highlightCoordinates}
                  activeTrains={activeTrains}
                  sectionStates={sectionStates}
                  showHeatmap={showHeatmap}
                  queryTimeMs={queryTimeMs}
                  isPlaying={isPlaying}
                  playSpeed={playSpeed}
                  selectedTrainRunId={selectedTrainRunId}
                  selectedTrainDetail={trainDetail?.position ?? null}
                  followTrain={followTrain}
                  followPaused={followPaused}
                  is3dRideMode={is3dRideMode}
                  terrainConfig={terrainConfig}
                  elevationProfile={activeElevationProfile}
                  pinDropMode={pinDropMode}
                  pinnedLocation={pinnedLocation}
                  flyToTarget={flyToTarget}
                  onSelect={loadProfile}
                  onSelectTrain={(runId) => {
                    setTrainDetail((prev) => (prev?.position.run_id === runId ? prev : null));
                    setSelectedTrainRunId(runId);
                    setFollowPaused(false);
                    setMessage(`Inspecting train run ${runId}.`);
                  }}
                  onMapPinDrop={(coords) => {
                    selectTracksidePoint(
                      coords.latitude,
                      coords.longitude,
                      `${coords.latitude.toFixed(4)}, ${coords.longitude.toFixed(4)}`,
                    );
                  }}
                  onViewportData={handleViewportData}
                  onViewportChange={(bbox, zoom) => {
                    setViewportBbox(bbox);
                    setViewportZoom(zoom);
                  }}
                  onViewportError={setError}
                  onFollowPausedChange={setFollowPaused}
                  onTelemetryUpdate={setLiveTelemetry}
                />
              </Suspense>
              {followTrain && followPaused && (
                <button
                  type="button"
                  className="relock-follow-chip"
                  data-testid="relock-follow-chip"
                  onClick={() => setFollowPaused(false)}
                >
                  Re-lock Follow
                </button>
              )}
              {isInitialLoading && (
                <div className="map-loading" role="status">
                  <strong>Loading declared graph</strong>
                  <span>Only the configured declared graph will be shown.</span>
                </div>
              )}
            </div>

            <div className="time-scrub-bar" aria-label="Radar time scrub controls">
              <div className="scrub-controls">
                <button
                  type="button"
                  className="page-button"
                  onClick={() => setIsPlaying((prev) => !prev)}
                >
                  {isPlaying ? "Pause" : "Play"}
                </button>
                <select
                  aria-label="Playback speed"
                  value={playSpeed}
                  onChange={(e) => setPlaySpeed(Number(e.target.value))}
                >
                  <option value={1}>1x</option>
                  <option value={30}>30x</option>
                  <option value={120}>120x</option>
                </select>
                <button
                  type="button"
                  className="page-button"
                  onClick={() => {
                    setIsPlaying(false);
                    setScrubOffsetMin(0);
                  }}
                >
                  Live / Now
                </button>
              </div>
              <label className="scrub-slider-label">
                <span>
                  {formatIstClock(queryTimeMs)} ({formatOffsetLabel(scrubOffsetMin)})
                </span>
                <input
                  type="range"
                  min={-720}
                  max={240}
                  step={1}
                  value={scrubOffsetMin}
                  onChange={(e) => setScrubOffsetMin(Number(e.target.value))}
                />
              </label>
            </div>

            {rippleSections.length > 0 && (
              <div className="ripple-strip" aria-label="Corridor ripple risk alerts">
                <span className="panel-label">Ripple risk:</span>
                {rippleSections.map((sec) => (
                  <button
                    key={sec.section_id}
                    type="button"
                    className={`ripple-badge risk-${sec.ripple_risk ?? "low"}`}
                    onClick={() => void inspectRippleSection(sec.section_id)}
                  >
                    <strong>{sec.section_id.replace("section:", "")}</strong>
                    <span>
                      {sec.ripple_risk}
                      {sec.ripple_affected_count
                        ? ` · ${sec.ripple_affected_count} queued`
                        : ""}
                    </span>
                  </button>
                ))}
              </div>
            )}

            {activeTrains.length > 0 && (
              <div className="active-train-strip" aria-label="Active trains">
                {activeTrains.slice(0, 12).map((train) => (
                  <button
                    key={train.run_id}
                    type="button"
                    className={
                      selectedTrainRunId === train.run_id
                        ? "train-chip is-selected"
                        : "train-chip"
                    }
                    onClick={() => setSelectedTrainRunId(train.run_id)}
                  >
                    <strong>{train.train_number}</strong>
                    <span>
                      {train.from_code && train.to_code
                        ? `${train.from_code}→${train.to_code}`
                        : train.section_id.replace("section:", "")}
                    </span>
                    <small>{train.confidence_tier.replace("_", " ")}</small>
                  </button>
                ))}
              </div>
            )}

            <div className="map-footnote">
              <span className="map-key">
                <i /> Station
              </span>
              <span className="map-key line-key">
                <i /> Curved OSM track
              </span>
              <span>Causal as-of engine · Basemap © OpenStreetMap / OpenFreeMap</span>
            </div>
          </div>

          <aside className="control-rail" aria-label="Route, radar, and station controls">
            {showTracksideDrawer && (
              <section
                className="trackside-drawer"
                data-testid="trackside-drawer"
                aria-label="Bidirectional Trackside Radar"
              >
                <div className="section-heading">
                  <p className="panel-label">Trackside Radar · Level crossing &amp; bridge view</p>
                  <h3>Just Passed &amp; Approaching Next</h3>
                </div>
                <div className="trackside-actions">
                  <button type="button" className="page-button" onClick={handleUseMyGps}>
                    Use My GPS
                  </button>
                  <button
                    type="button"
                    className={pinDropMode ? "toggle-button is-active" : "toggle-button"}
                    onClick={() => setPinDropMode((prev) => !prev)}
                  >
                    {pinDropMode ? "Click Map…" : "Drop Pin"}
                  </button>
                  <label className="radius-select">
                    Radius
                    <select
                      aria-label="Trackside radius"
                      value={tracksideRadiusKm}
                      onChange={(e) => setTracksideRadiusKm(Number(e.target.value))}
                    >
                      <option value={2}>2 km</option>
                      <option value={5}>5 km</option>
                      <option value={10}>10 km</option>
                    </select>
                  </label>
                </div>
                <div className="preset-row">
                  <button
                    type="button"
                    className="preset-button"
                    onClick={() =>
                      selectTracksidePoint(
                        26.4539,
                        80.3512,
                        "Kanpur Central (CNB)",
                        10.2,
                      )
                    }
                  >
                    Kanpur Central (CNB)
                  </button>
                  <button
                    type="button"
                    className="preset-button"
                    onClick={() =>
                      selectTracksidePoint(
                        26.023507,
                        80.679255,
                        "Fatehpur Trunk (CNB–FTP)",
                        9.8,
                      )
                    }
                  >
                    Fatehpur Trunk (CNB–FTP)
                  </button>
                  <button
                    type="button"
                    className="preset-button"
                    onClick={() =>
                      selectTracksidePoint(
                        33.19953,
                        75.039388,
                        "Chenab Bridge (REAI–SMBR)",
                        11.0,
                      )
                    }
                  >
                    Chenab Bridge (REAI–SMBR)
                  </button>
                </div>

                {pinnedLocation ? (
                  <p className="formula-note">
                    Pin: <strong>{pinnedLocation.label}</strong> (
                    {pinnedLocation.latitude.toFixed(4)}, {pinnedLocation.longitude.toFixed(4)})
                    {nearbyTrains?.nearest_section_id && (
                      <>
                        {" "}
                        · Nearest: {nearbyTrains.nearest_section_id} (
                        {nearbyTrains.nearest_track_distance_m?.toFixed(0)} m)
                      </>
                    )}
                  </p>
                ) : (
                  <p className="empty-copy">
                    Drop a pin on any track/bridge, use GPS, or pick a corridor preset above.
                  </p>
                )}

                {isNearbyLoading && (
                  <p className="loading-copy" role="status">
                    Scanning tracks within {tracksideRadiusKm} km…
                  </p>
                )}

                {nearbyTrains && !isNearbyLoading && (
                  <div className="trackside-lists">
                    <div data-testid="trackside-just-passed">
                      <p className="panel-label">
                        Just Passed ({nearbyTrains.just_passed.length})
                      </p>
                      {nearbyTrains.just_passed.length === 0 ? (
                        <p className="empty-copy">None in the last 15 min.</p>
                      ) : (
                        <ul className="nearby-list">
                          {nearbyTrains.just_passed.map((item) => {
                            const fb = sightingFeedback[item.run_id];
                            return (
                              <li key={item.run_id} className="nearby-card">
                                <div className="nearby-head">
                                  <span className={`livery-badge livery-${item.livery}`}>
                                    {LIVERY_LABELS[item.livery] ?? item.category}
                                  </span>
                                  <strong>{formatDeltaMin(item.delta_min)}</strong>
                                </div>
                                <div className="nearby-title">
                                  <strong>
                                    {item.train_number} · {item.train_name}
                                  </strong>
                                  <span>{item.direction_label}</span>
                                </div>
                                <div className="nearby-meta">
                                  <span>
                                    P={Math.round(item.crossing_probability * 100)}% ·{" "}
                                    {item.confidence_tier.replace("_", " ")} (±
                                    {item.uncertainty_km.toFixed(2)} km)
                                  </span>
                                  <button
                                    type="button"
                                    className="sighting-button"
                                    disabled={submittingSightingRunId === item.run_id}
                                    onClick={() => void submitSighting(item)}
                                  >
                                    {submittingSightingRunId === item.run_id
                                      ? "Sending…"
                                      : "I Saw This Train"}
                                  </button>
                                </div>
                                {fb && (
                                  <p className={`sighting-feedback status-${fb.status}`}>
                                    {fb.message}
                                  </p>
                                )}
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </div>

                    <div data-testid="trackside-approaching">
                      <p className="panel-label">
                        Approaching Next ({nearbyTrains.approaching.length})
                      </p>
                      {nearbyTrains.approaching.length === 0 ? (
                        <p className="empty-copy">None expected in the next 30 min.</p>
                      ) : (
                        <ul className="nearby-list">
                          {nearbyTrains.approaching.map((item) => {
                            const fb = sightingFeedback[item.run_id];
                            return (
                              <li key={item.run_id} className="nearby-card">
                                <div className="nearby-head">
                                  <span className={`livery-badge livery-${item.livery}`}>
                                    {LIVERY_LABELS[item.livery] ?? item.category}
                                  </span>
                                  <strong>{formatDeltaMin(item.delta_min)}</strong>
                                </div>
                                <div className="nearby-title">
                                  <strong>
                                    {item.train_number} · {item.train_name}
                                  </strong>
                                  <span>{item.direction_label}</span>
                                </div>
                                <div className="nearby-meta">
                                  <span>
                                    P={Math.round(item.crossing_probability * 100)}% ·{" "}
                                    {item.confidence_tier.replace("_", " ")} (±
                                    {item.uncertainty_km.toFixed(2)} km)
                                  </span>
                                  <button
                                    type="button"
                                    className="sighting-button"
                                    disabled={submittingSightingRunId === item.run_id}
                                    onClick={() => void submitSighting(item)}
                                  >
                                    {submittingSightingRunId === item.run_id
                                      ? "Sending…"
                                      : "I Saw This Train"}
                                  </button>
                                </div>
                                {fb && (
                                  <p className={`sighting-feedback status-${fb.status}`}>
                                    {fb.message}
                                  </p>
                                )}
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </div>
                  </div>
                )}
              </section>
            )}

            {rippleReport && (
              <section className="ripple-card" aria-label="Section ripple delay report">
                <div className="section-heading">
                  <p className="panel-label">Corridor Ripple Risk · {rippleReport.section_id}</p>
                  <h3>
                    Risk: {rippleReport.risk_level.toUpperCase()} (max +
                    {rippleReport.max_projected_ripple_min}m)
                  </h3>
                </div>
                <p className="formula-note">{rippleReport.summary}</p>
                {rippleReport.affected_trains.length > 0 && (
                  <ul className="upcoming-stops">
                    {rippleReport.affected_trains.map((item) => (
                      <li key={item.run_id}>
                        <strong>{item.train_number}</strong>
                        <span>{item.direction}</span>
                        <span>gap {item.headway_gap_min}m</span>
                        <small>+{item.projected_ripple_delay_min}m ripple</small>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            )}

            {trainDetail && (
              <section className="inspector-card" aria-label="Train inspector">
                <div className="section-heading">
                  <p className="panel-label">Train Inspector · Why it&apos;s here</p>
                  <div className="inspector-title-row">
                    <h3>
                      {trainDetail.position.train_number} · {trainDetail.position.name}
                    </h3>
                    <button
                      type="button"
                      className={followTrain ? "follow-toggle is-active" : "follow-toggle"}
                      data-testid="follow-train-toggle"
                      aria-pressed={followTrain}
                      onClick={() => {
                        setFollowPaused(false);
                        setFollowTrain((prev) => !prev);
                      }}
                    >
                      {followTrain
                        ? trainDetail.position.corridor_3d_ready
                          ? "Following (3D Ride)"
                          : "Following (2D Chase)"
                        : "Follow Train"}
                    </button>
                  </div>
                </div>
                <dl className="evidence-list">
                  <div>
                    <dt>Confidence</dt>
                    <dd>{trainDetail.position.confidence_tier}</dd>
                  </div>
                  <div>
                    <dt>Uncertainty</dt>
                    <dd>±{trainDetail.position.uncertainty_km.toFixed(2)} km</dd>
                  </div>
                  <div>
                    <dt>Speed / Delay</dt>
                    <dd>
                      {trainDetail.position.speed_kmh.toFixed(0)} km/h ·{" "}
                      {trainDetail.position.delay_min >= 0 ? "+" : ""}
                      {trainDetail.position.delay_min}m
                    </dd>
                  </div>
                  {trainDetail.position.position_basis && (
                    <div>
                      <dt>Basis</dt>
                      <dd>
                        {trainDetail.position.position_basis.last_station} (
                        {trainDetail.position.position_basis.event_age_min.toFixed(0)}m ago ·{" "}
                        {trainDetail.position.position_basis.source})
                      </dd>
                    </div>
                  )}
                  {trainDetail.position.position_basis?.prior_tier && (
                    <div>
                      <dt>Historical Prior</dt>
                      <dd>
                        {trainDetail.position.position_basis.prior_tier} (n=
                        {trainDetail.position.position_basis.prior_sample_count ?? 0} · p50{" "}
                        {trainDetail.position.position_basis.prior_p50_delay_min ?? 0}m / p90{" "}
                        {trainDetail.position.position_basis.prior_p90_delay_min ?? 0}m)
                      </dd>
                    </div>
                  )}
                  {(() => {
                    const secState = sectionStates.find(
                      (s) => s.section_id === trainDetail.position.section_id,
                    );
                    if (!secState || !secState.ripple_risk || secState.ripple_risk === "none") {
                      return null;
                    }
                    return (
                      <div>
                        <dt>Corridor Ripple Risk</dt>
                        <dd>
                          {secState.ripple_risk.toUpperCase()} (
                          {secState.ripple_affected_count ?? 0} queued on{" "}
                          {secState.section_id.replace("section:", "")})
                        </dd>
                      </div>
                    );
                  })()}
                </dl>
                {trainDetail.position.corridor_3d_ready && (
                  <p className="formula-note">
                    3D-ready USBRL / Chenab Bridge corridor alignment.
                  </p>
                )}
                {activeElevationProfile && (
                  <div
                    className="elevation-telemetry-strip"
                    data-testid="elevation-telemetry-strip"
                    aria-label="Live Elevation and Engineering Telemetry"
                  >
                    <ElevationProfileSvg profile={activeElevationProfile} telemetry={liveTelemetry} />
                    {liveTelemetry && (
                      <dl className="telemetry-grid">
                        <div>
                          <dt>Altitude</dt>
                          <dd>{liveTelemetry.z_m.toFixed(0)} m</dd>
                        </div>
                        <div>
                          <dt>Grade</dt>
                          <dd>
                            {liveTelemetry.gradient_pct >= 0 ? "+" : ""}
                            {liveTelemetry.gradient_pct.toFixed(2)}%
                          </dd>
                        </div>
                        <div>
                          <dt>Speed</dt>
                          <dd>{liveTelemetry.speed_kmh.toFixed(0)} km/h</dd>
                        </div>
                        <div>
                          <dt>Engineering Status</dt>
                          <dd>
                            {liveTelemetry.is_bridge && liveTelemetry.landmark_name
                              ? `${liveTelemetry.landmark_name} — ${Math.round(liveTelemetry.clearance_m)} m above river`
                              : liveTelemetry.is_tunnel && liveTelemetry.landmark_name
                                ? `Inside Tunnel (${liveTelemetry.landmark_name})`
                                : "Open Himalayan Alignment"}
                          </dd>
                        </div>
                      </dl>
                    )}
                  </div>
                )}
                {trainDetail.upcoming_stops.length > 0 && (
                  <ul className="upcoming-stops">
                    {trainDetail.upcoming_stops.slice(0, 5).map((st) => (
                      <li key={st.seq}>
                        <strong>{st.station_code}</strong>
                        <span>{st.is_halt ? "Halt" : "Pass"}</span>
                        <span>{formatIsoTimeOnly(st.estimated_arr_iso)}</span>
                        <small>+{st.projected_delay_min}m</small>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            )}

            <section
              className="route-card"
              aria-labelledby="route-title"
              aria-busy={isInitialLoading || isRouteLoading}
            >
              <div className="section-heading">
                <p className="panel-label">Route compare</p>
                <h3 id="route-title">Declared distance</h3>
              </div>
              <form onSubmit={submitRoute}>
                <label>
                  From
                  <input
                    type="text"
                    list="from-station-options"
                    placeholder="Station code (e.g. NDLS)"
                    value={fromCode}
                    disabled={isInitialLoading || isRouteLoading}
                    onChange={(event) => {
                      const val = event.target.value;
                      setFromCode(val);
                      if (!val.trim()) setFromOptions([]);
                    }}
                  />
                  <datalist id="from-station-options">
                    {fromOptions.map((station) => (
                      <option key={station.code} value={station.code}>
                        {station.name} ({station.code})
                      </option>
                    ))}
                  </datalist>
                </label>
                <label>
                  To
                  <input
                    type="text"
                    list="to-station-options"
                    placeholder="Station code (e.g. CNB)"
                    value={toCode}
                    disabled={isInitialLoading || isRouteLoading}
                    onChange={(event) => {
                      const val = event.target.value;
                      setToCode(val);
                      if (!val.trim()) setToOptions([]);
                    }}
                  />
                  <datalist id="to-station-options">
                    {toOptions.map((station) => (
                      <option key={station.code} value={station.code}>
                        {station.name} ({station.code})
                      </option>
                    ))}
                  </datalist>
                </label>
                <button className="route-button" type="submit" disabled={!canCompareRoutes}>
                  {isRouteLoading ? "Calculating route…" : "Compare routes"}
                </button>
              </form>
              {isRouteLoading && (
                <p className="loading-copy" role="status">
                  Calculating the declared-distance route.
                </p>
              )}
              {routes.length > 0 ? (
                <ol className="route-results">
                  {routes.map((route, index) => (
                    <li key={`${route.stations.join("-")}-${index}`}>
                      <span>Option {index + 1}</span>
                      <strong>{route.distance_km.toFixed(1)} km</strong>
                      <p>{route.stations.join(" → ")}</p>
                      <small>{route.explanation}</small>
                      {route.steps.length > 0 && (
                        <ul
                          className="route-step-list"
                          aria-label={`Evidence for route option ${index + 1}`}
                        >
                          {route.steps.map((step) => (
                            <li key={`${step.section_id}-${step.from_code}-${step.to_code}`}>
                              <p>
                                {step.from_code} → {step.to_code} · {step.distance_km.toFixed(1)} km
                              </p>
                              <ProvenanceDetails provenance={step.provenance} />
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="empty-copy">
                  Enter two station codes to explain the available graph path.
                </p>
              )}
            </section>

            <section className="filters" aria-labelledby="filters-title">
              <div className="section-heading">
                <p className="panel-label">Explore nodes</p>
                <h3 id="filters-title">Find a station</h3>
              </div>
              <label>
                Search station or code
                <input
                  type="search"
                  placeholder="Try Delhi or NDLS"
                  value={search}
                  disabled={isInitialLoading}
                  onChange={(event) => {
                    setSearch(event.target.value);
                    setStationOffset(0);
                  }}
                />
              </label>
              <div className="filter-row">
                <label>
                  State
                  <select
                    value={stateFilter}
                    disabled={isInitialLoading}
                    onChange={(event) => {
                      setStateFilter(event.target.value);
                      setStationOffset(0);
                    }}
                  >
                    <option value="all">All states</option>
                    {facets.states.map((state) => (
                      <option key={state.code} value={state.code}>
                        {state.code} · {state.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Zone
                  <select
                    value={zoneFilter}
                    disabled={isInitialLoading}
                    onChange={(event) => {
                      setZoneFilter(event.target.value);
                      setStationOffset(0);
                    }}
                  >
                    <option value="all">All zones</option>
                    {facets.zones.map((zone) => (
                      <option key={zone.code} value={zone.code}>
                        {zone.code} · {zone.name}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <ul className="station-list" aria-label="Filtered stations">
                {stationPage.items.map((station) => (
                  <li key={station.code}>
                    <button
                      className={
                        profile?.station.code === station.code
                          ? "station-button is-selected"
                          : "station-button"
                      }
                      type="button"
                      onClick={() => void loadProfile(station.code)}
                    >
                      <span>{station.code}</span>
                      <strong>{station.name}</strong>
                      <small>
                        {station.state_code} · {station.zone_code}
                      </small>
                    </button>
                  </li>
                ))}
              </ul>
              <div className="pagination-row">
                <button
                  type="button"
                  className="page-button"
                  disabled={stationOffset === 0}
                  onClick={() => setStationOffset((prev) => Math.max(0, prev - stationPage.limit))}
                >
                  Previous
                </button>
                <span className="map-scale">
                  {stationPage.items.length > 0
                    ? `${stationOffset + 1}–${stationOffset + stationPage.items.length}`
                    : "0 results"}
                </span>
                <button
                  type="button"
                  className="page-button"
                  disabled={stationPage.next_offset === null}
                  onClick={() => {
                    if (stationPage.next_offset !== null) {
                      setStationOffset(stationPage.next_offset);
                    }
                  }}
                >
                  Next
                </button>
              </div>
            </section>
          </aside>
        </section>

        <section className="analytics-card" aria-label="Optional operational analytics">
          <div className="section-heading">
            <p className="panel-label">Phase 5 analytics</p>
            <h3>{analytics ? "Reproducible history fixture" : "Optional history fixture"}</h3>
          </div>
          {analytics ? (
            <>
              <p className="limitation-note">{analytics.coverage.limitation}</p>
              <dl className="evidence-list">
                <div>
                  <dt>Top section utilisation</dt>
                  <dd>
                    {topUtilisations.length > 0
                      ? topUtilisations
                          .map((u) => `${u.section_id} (${(u.utilisation * 100).toFixed(0)}%)`)
                          .join(" · ")
                      : "None"}
                  </dd>
                </div>
                <div>
                  <dt>Top bottlenecks</dt>
                  <dd>
                    {topBottlenecks.length > 0
                      ? topBottlenecks.map((b) => `${b.id} (${b.score.toFixed(2)})`).join(" · ")
                      : "None"}
                  </dd>
                </div>
                <div>
                  <dt>Top delay ribbons</dt>
                  <dd>
                    {topStationDelays.length > 0
                      ? topStationDelays
                          .map(
                            (s) => `${s.station_code} (${s.mean_delay_minutes.toFixed(1)} min)`,
                          )
                          .join(" · ")
                      : "None"}
                  </dd>
                </div>
                <div>
                  <dt>History version</dt>
                  <dd>{analytics.dataset_version}</dd>
                </div>
              </dl>
              <p className="formula-note">Utilisation: {analytics.methodology.section_utilisation}.</p>
              <p className="formula-note">Density: {analytics.methodology.station_density}.</p>
              <p className="limitation-note">{analytics.methodology.uncertainty}</p>
              {connector && (
                <p className="connector-note">
                  Live connector: {connector.state}. {connector.detail} Retention policy:{" "}
                  {connector.retention_minutes} minutes.
                </p>
              )}
              {forecast && (
                <div className="connector-note forecast-evidence">
                  <p>
                    Forecast candidate: {forecast.candidate} · {forecast.release_status}.{" "}
                    {forecast.reason}
                  </p>
                  <dl className="evidence-list">
                    <div>
                      <dt>Median MAE</dt>
                      <dd>{forecast.metrics.historical_median_mae.toFixed(2)}</dd>
                    </div>
                    <div>
                      <dt>Rolling MAE</dt>
                      <dd>{forecast.metrics.rolling_mean_mae.toFixed(2)}</dd>
                    </div>
                    <div>
                      <dt>Boosting MAE</dt>
                      <dd>{forecast.metrics.gradient_boosting_mae.toFixed(2)}</dd>
                    </div>
                    <div>
                      <dt>Holdout rows</dt>
                      <dd>{forecast.metrics.holdout_count}</dd>
                    </div>
                  </dl>
                  <p>
                    Horizons:{" "}
                    {forecast.by_horizon
                      .map((item) => `${item.horizon_minutes}m MAE ${item.gradient_boosting_mae.toFixed(2)}`)
                      .join(" · ")}
                    . Calibration/error bins: {forecast.calibration.length}. Registry{" "}
                    {forecast.registry.version}; active model:{" "}
                    {forecast.registry.active_model_id ?? "none"}.
                  </p>
                  <p>{forecast.limitation}</p>
                </div>
              )}
            </>
          ) : isInitialLoading ? (
            <p className="loading-copy" role="status">
              Loading optional history.
            </p>
          ) : (
            <p className="empty-copy">
              No history fixture is configured; the static graph remains available.
            </p>
          )}
        </section>

        <section className="scenario-card" aria-labelledby="scenario-heading">
          <div className="section-heading">
            <p className="panel-label">Planning sandbox</p>
            <h3 id="scenario-heading">Compare immutable estimate</h3>
          </div>
          <form onSubmit={submitScenario}>
            <label>
              Section
              <select
                value={scenarioSectionId}
                disabled={!analytics || analytics.section_utilisation.length === 0}
                onChange={(event) => setScenarioSectionId(event.target.value)}
              >
                {analytics?.section_utilisation.map((item) => (
                  <option key={item.section_id} value={item.section_id}>
                    {item.section_id}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Scenario
              <select
                value={scenarioKind}
                onChange={(event) => {
                  const kind = event.target.value as "new_train" | "maintenance_block";
                  setScenarioKind(kind);
                  setScenarioAmount(kind === "new_train" ? "1" : "0.25");
                }}
              >
                <option value="new_train">Additional train load</option>
                <option value="maintenance_block">Maintenance capacity reduction</option>
              </select>
            </label>
            <label>
              {scenarioKind === "new_train" ? "Additional units" : "Reduction fraction"}
              <input
                type="number"
                min={scenarioKind === "new_train" ? "0.1" : "0.01"}
                max={scenarioKind === "new_train" ? "10" : "0.89"}
                step={scenarioKind === "new_train" ? "0.1" : "0.01"}
                value={scenarioAmount}
                onChange={(event) => setScenarioAmount(event.target.value)}
              />
            </label>
            <button
              className="route-button"
              type="submit"
              disabled={!analytics || !scenarioSectionId || isScenarioLoading}
            >
              {isScenarioLoading ? "Evaluating…" : "Run estimate"}
            </button>
          </form>
          {scenarioResult ? (
            <div className="scenario-result" role="status">
              <strong>{scenarioResult.name}</strong>
              <p>
                Utilisation {(scenarioResult.baseline.max_utilisation * 100).toFixed(0)}% →{" "}
                {(scenarioResult.estimate.max_utilisation * 100).toFixed(0)}%
              </p>
              <p>Bottleneck: {scenarioResult.estimate.bottleneck_section_id}</p>
              <small>{scenarioResult.limitation}</small>
            </div>
          ) : (
            <p className="empty-copy">
              {analytics
                ? "Uses configured history without changing source data."
                : "Configure history to enable scenario estimates."}
            </p>
          )}
        </section>

        <section
          className="evidence-grid"
          aria-label="Station profile and graph evidence"
          aria-busy={isInitialLoading || isProfileLoading}
        >
          <article className="profile-card" aria-busy={isProfileLoading}>
            <p className="panel-label">Station profile</p>
            {profile ? (
              <>
                <div className="station-title">
                  <h3>{profile.station.name}</h3>
                  <span>{profile.station.code}</span>
                </div>
                <dl className="metric-list">
                  <div>
                    <dt>Connections</dt>
                    <dd>{profile.metrics.in_degree + profile.metrics.out_degree}</dd>
                  </div>
                  <div>
                    <dt>Corridor importance</dt>
                    <dd>
                      {profile.metrics.corridor_importance !== null
                        ? profile.metrics.corridor_importance.toFixed(2)
                        : profile.metrics.metrics_status === "computing"
                          ? "Computing…"
                          : "Pending"}
                    </dd>
                  </div>
                  <div>
                    <dt>Location</dt>
                    <dd>
                      {profile.station.state_code} / {profile.station.zone_code}
                    </dd>
                  </div>
                </dl>
                <p className="formula-note">{profile.metrics.formula}</p>
                <p className="limitation-note">{profile.metrics.limitation}</p>
                <ProvenanceDetails provenance={profile.station.provenance} />
              </>
            ) : isProfileLoading || isInitialLoading ? (
              <p className="loading-copy" role="status">
                Loading selected station evidence.
              </p>
            ) : (
              <p className="empty-copy">Select a station to inspect its graph-only profile.</p>
            )}
          </article>

          <article className="evidence-card" aria-busy={isInitialLoading}>
            <p className="panel-label">Evidence rail</p>
            {metadata ? (
              <>
                <h3>Snapshot {metadata.dataset_version}</h3>
                <dl className="evidence-list">
                  <div>
                    <dt>Nodes</dt>
                    <dd>{metadata.statistics.station_count}</dd>
                  </div>
                  <div>
                    <dt>Directed edges</dt>
                    <dd>{metadata.statistics.directed_edge_count}</dd>
                  </div>
                  <div>
                    <dt>Source</dt>
                    <dd>
                      <a href={metadata.provenance.source_url}>
                        {sourceUrl(metadata.provenance)}
                      </a>
                    </dd>
                  </div>
                  <div>
                    <dt>Licence</dt>
                    <dd>{metadata.provenance.license}</dd>
                  </div>
                </dl>
                <p className="checksum">Checksum · {metadata.graph_checksum.slice(0, 16)}…</p>
                <p className="limitation-note">{metadata.coverage.limitation}</p>
              </>
            ) : isInitialLoading ? (
              <p className="loading-copy" role="status">
                Loading snapshot evidence.
              </p>
            ) : (
              <p className="empty-copy">Snapshot evidence could not be loaded.</p>
            )}
          </article>
        </section>
      </main>
      <footer>
        <span>Railify · schedule-first radar, trackside &amp; 3D corridor intelligence</span>
        <a href="/docs">API documentation</a>
      </footer>
    </div>
  );
}
