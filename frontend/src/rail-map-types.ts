export type ViewportStation = {
  code: string;
  name: string;
  latitude: number;
  longitude: number;
  state_code: string;
  zone_code: string;
};

export type ViewportSection = {
  id: string;
  from_code: string;
  to_code: string;
  gauge: string;
  coordinates: Array<[number, number]>;
};

export type ViewportPayload = {
  stations: ViewportStation[];
  sections: ViewportSection[];
  truncated: boolean;
};

export type ActiveTrainDescriptor = {
  run_id: string;
  train_number: string;
  start_date_ist: string;
  name?: string;
  category: string;
  livery: string;
  leg_seq?: number;
  from_code?: string;
  to_code?: string;
  section_id: string;
  section_ids?: string[];
  progress: number;
  lat?: number;
  lon?: number;
  latitude?: number;
  longitude?: number;
  speed_kmh: number;
  heading_deg: number;
  confidence_tier: string;
  uncertainty_km: number;
  delay_min: number;
  position_basis?: {
    last_station: string;
    event_age_min: number;
    delay_min: number;
    source: string;
    prior_tier?: string | null;
    prior_sample_count?: number | null;
    prior_p50_delay_min?: number | null;
    prior_p90_delay_min?: number | null;
  };
  leg_coords?: Array<[number, number]>;
  t0_iso?: string;
  t1_iso?: string;
  corridor_3d_ready: boolean;
  corridor_ripple?: "none" | "low" | "moderate" | "high";
};

export type SectionLiveState = {
  section_id: string;
  window_start: string;
  active_train_count: number;
  mean_delay_delta_min: number;
  p90_delay_min: number;
  congestion_level: "low" | "moderate" | "high";
  updated_at: string;
  ripple_risk?: "none" | "low" | "moderate" | "high";
  ripple_affected_count?: number;
};

export type NationalBottleneck = {
  section_id: string;
  label: string;
  active_train_count: number;
  mean_delay_min: number;
  ripple_risk: "none" | "low" | "moderate" | "high";
  ripple_affected_count: number;
  center_lat: number;
  center_lon: number;
  bbox: [number, number, number, number];
};

export type NationalPulsePayload = {
  query_time_ist: string;
  active_trains: number;
  on_time_pct: number;
  mean_delay_min: number;
  data_provenance: "real_timetable" | "synthetic_scale_fixture" | "mixed";
  top_bottlenecks: NationalBottleneck[];
  sweeper_state?: "disabled" | "healthy" | "degraded_circuit_open";
  last_sweep_age_sec?: number | null;
  live_anchored_count?: number;
};

export type TerrainConfigPayload = {
  tile_url: string;
  bounds: [number, number, number, number];
  minzoom: number;
  maxzoom: number;
  tile_size: number;
  encoding: "terrarium";
  provenance: string;
};

export type ElevationPoint = {
  cum_km: number;
  lon: number;
  lat: number;
  z_m: number;
  ground_elevation_m: number;
  clearance_m: number;
  gradient_pct: number;
  is_bridge: boolean;
  is_tunnel: boolean;
  landmark_name: string | null;
};

export type EngineeringSpan = {
  id: string;
  landmark_name: string;
  kind: "bridge" | "tunnel";
  start_cum_km: number;
  end_cum_km: number;
  deck_elevation_m: number;
  min_ground_elevation_m: number;
  max_clearance_m: number;
  coordinates: Array<[number, number, number]>;
  ground_elevations_m: number[];
};

export type TrainElevationProfile = {
  train_number: string;
  start_date_ist: string;
  corridor_3d_ready: boolean;
  total_km: number;
  min_elevation_m: number;
  max_elevation_m: number;
  elevation_provenance: string;
  points: ElevationPoint[];
  engineering_spans: EngineeringSpan[];
};

export type LiveElevationTelemetry = {
  cum_km: number;
  z_m: number;
  ground_elevation_m: number;
  clearance_m: number;
  gradient_pct: number;
  is_bridge: boolean;
  is_tunnel: boolean;
  landmark_name: string | null;
  speed_kmh: number;
};

export const layerIds = {
  usbrlHillshade: "usbrl-hillshade",
  usbrlBridgeViaduct3d: "usbrl-bridge-viaduct-3d",
  usbrlBridgeLabels: "usbrl-bridge-labels",
  sectionHeatmap: "section-heatmap",
  railSections: "rail-sections",
  railSectionsVector: "rail-sections-mvt",
  uncertaintyBands: "uncertainty-bands",
  routeHighlight: "route-highlight",
  stations: "stations-hit",
  stationsVector: "stations-mvt",
  stationLabels: "station-labels",
  trains: "trains",
  radarPin: "radar-pin",
} as const;
