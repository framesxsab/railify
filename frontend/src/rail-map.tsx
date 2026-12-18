import { useEffect, useRef, useState } from "react";
import maplibregl, {
  GeoJSONSource,
  Map as MapLibreMap,
  type CustomLayerInterface,
  type CustomRenderMethodInput,
  type LngLatBoundsLike,
  type StyleSpecification,
} from "maplibre-gl";
import type { Feature, FeatureCollection, LineString, Point } from "geojson";
import {
  layerIds,
  type ActiveTrainDescriptor,
  type ElevationPoint,
  type EngineeringSpan,
  type LiveElevationTelemetry,
  type SectionLiveState,
  type TerrainConfigPayload,
  type TrainElevationProfile,
  type ViewportPayload,
  type ViewportSection,
  type ViewportStation,
} from "./rail-map-types";

const DEFAULT_BASEMAP_STYLE_URL = "https://tiles.openfreemap.org/styles/dark";
const INDIA_CENTER: [number, number] = [78.9, 22.6];
const INDIA_ZOOM = 4.3;
const TERRAIN_EXAGGERATION = 1.35;

const SOLID_FALLBACK_STYLE: StyleSpecification = {
  version: 8,
  sources: {},
  layers: [
    {
      id: "field",
      type: "background",
      paint: { "background-color": "#101e2d" },
    },
  ],
};

const EMPTY_LINES: FeatureCollection<LineString> = {
  type: "FeatureCollection",
  features: [],
};

const BRIDGE_LANDMARK_POINTS: FeatureCollection<Point> = {
  type: "FeatureCollection",
  features: [
    {
      type: "Feature",
      properties: { label: "Chenab Rail Bridge · 359 m clearance" },
      geometry: { type: "Point", coordinates: [74.8844, 33.1499] },
    },
    {
      type: "Feature",
      properties: { label: "Anji Khad Bridge · 331 m clearance" },
      geometry: { type: "Point", coordinates: [74.9142, 33.0802] },
    },
  ],
};

type RailMapProps = {
  bounds?: [number, number, number, number];
  selectedCode?: string;
  selectedStation?: { code: string; latitude: number; longitude: number } | null;
  highlightCoordinates?: Array<[number, number]>;
  activeTrains?: ActiveTrainDescriptor[];
  sectionStates?: SectionLiveState[];
  showHeatmap?: boolean;
  queryTimeMs?: number;
  isPlaying?: boolean;
  playSpeed?: number;
  selectedTrainRunId?: string;
  selectedTrainDetail?: ActiveTrainDescriptor | null;
  followTrain?: boolean;
  followPaused?: boolean;
  is3dRideMode?: boolean;
  terrainConfig?: TerrainConfigPayload | null;
  elevationProfile?: TrainElevationProfile | null;
  pinDropMode?: boolean;
  pinnedLocation?: { latitude: number; longitude: number } | null;
  flyToTarget?: { latitude: number; longitude: number; zoom?: number; nonce: number } | null;
  onSelect: (code: string) => void;
  onSelectTrain?: (runId: string) => void;
  onMapPinDrop?: (coords: { latitude: number; longitude: number }) => void;
  onViewportData?: (payload: ViewportPayload) => void;
  onViewportChange?: (bbox: string, zoom: number) => void;
  onViewportError?: (message: string) => void;
  onFollowPausedChange?: (paused: boolean) => void;
  onTelemetryUpdate?: (telemetry: LiveElevationTelemetry | null) => void;
};

function resolvedBasemapStyle(): string | StyleSpecification {
  const metaEnv = (
    import.meta as unknown as { env?: Record<string, string | undefined> }
  ).env;
  const configured = metaEnv?.VITE_BASEMAP_STYLE_URL?.trim();
  if (configured === "none") {
    return SOLID_FALLBACK_STYLE;
  }
  return configured || DEFAULT_BASEMAP_STYLE_URL;
}

function stationFeatures(stations: ViewportStation[]): FeatureCollection<Point> {
  return {
    type: "FeatureCollection",
    features: stations.map((station) => ({
      type: "Feature",
      properties: {
        code: station.code,
        name: station.name,
        state_code: station.state_code,
        zone_code: station.zone_code,
      },
      geometry: {
        type: "Point",
        coordinates: [station.longitude, station.latitude],
      },
    })),
  };
}

function sectionFeatures(sections: ViewportSection[]): FeatureCollection<LineString> {
  return {
    type: "FeatureCollection",
    features: sections.map((section) => ({
      type: "Feature",
      properties: {
        id: section.id,
        from_code: section.from_code,
        to_code: section.to_code,
        gauge: section.gauge,
      },
      geometry: {
        type: "LineString",
        coordinates: section.coordinates,
      },
    })),
  };
}

function highlightFeatures(
  coordinates: Array<[number, number]>,
): FeatureCollection<LineString> {
  if (coordinates.length < 2) {
    return EMPTY_LINES;
  }
  return {
    type: "FeatureCollection",
    features: [
      {
        type: "Feature",
        properties: {},
        geometry: {
          type: "LineString",
          coordinates,
        },
      },
    ],
  };
}

function heatmapFeatures(
  sections: ViewportSection[],
  states: SectionLiveState[],
): FeatureCollection<LineString> {
  if (states.length === 0 || sections.length === 0) return EMPTY_LINES;
  const byId = new Map(states.map((s) => [s.section_id, s]));
  const features: Array<Feature<LineString>> = [];
  for (const sec of sections) {
    const st = byId.get(sec.id);
    if (!st) continue;
    features.push({
      type: "Feature",
      properties: {
        id: sec.id,
        mean_delay_min: st.mean_delay_delta_min,
        active_train_count: st.active_train_count,
      },
      geometry: {
        type: "LineString",
        coordinates: sec.coordinates,
      },
    });
  }
  return { type: "FeatureCollection", features };
}

function approxKm(a: [number, number], b: [number, number]): number {
  const dLat = (b[1] - a[1]) * 111.0;
  const dLon = (b[0] - a[0]) * 111.0 * Math.cos((a[1] * Math.PI) / 180);
  return Math.hypot(dLon, dLat);
}

function bearingDeg(a: [number, number], b: [number, number]): number {
  const lon1 = (a[0] * Math.PI) / 180;
  const lat1 = (a[1] * Math.PI) / 180;
  const lon2 = (b[0] * Math.PI) / 180;
  const lat2 = (b[1] * Math.PI) / 180;
  const dlon = lon2 - lon1;
  const x = Math.sin(dlon) * Math.cos(lat2);
  const y = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(dlon);
  if (x === 0 && y === 0) return 0;
  return ((Math.atan2(x, y) * 180) / Math.PI + 360) % 360;
}

function interpolatePolylineAtKm(
  coords: Array<[number, number]>,
  cum: number[],
  targetKm: number,
): [number, number] {
  if (coords.length === 0) return [0, 0];
  if (coords.length === 1 || targetKm <= 0) return coords[0];
  const total = cum[cum.length - 1];
  if (targetKm >= total) return coords[coords.length - 1];
  for (let i = 1; i < cum.length; i++) {
    if (cum[i] >= targetKm) {
      const seg = cum[i] - cum[i - 1];
      const f = seg <= 0 ? 0 : (targetKm - cum[i - 1]) / seg;
      return [
        coords[i - 1][0] + f * (coords[i][0] - coords[i - 1][0]),
        coords[i - 1][1] + f * (coords[i][1] - coords[i - 1][1]),
      ];
    }
  }
  return coords[coords.length - 1];
}

function buildCumKm(coords: Array<[number, number]>): number[] {
  const cum: number[] = [0];
  for (let i = 1; i < coords.length; i++) {
    cum.push(cum[i - 1] + approxKm(coords[i - 1], coords[i]));
  }
  return cum;
}

function sliceAlongPolyline(
  coords: Array<[number, number]>,
  centerFraction: number,
  halfBandKm: number,
): Array<[number, number]> {
  if (coords.length < 2 || halfBandKm <= 0) return [];
  const cum = buildCumKm(coords);
  const total = cum[cum.length - 1];
  if (total <= 0) return [];
  const centerKm = centerFraction * total;
  const minKm = Math.max(0, centerKm - halfBandKm);
  const maxKm = Math.min(total, centerKm + halfBandKm);
  const startPt = interpolatePolylineAtKm(coords, cum, minKm);
  const endPt = interpolatePolylineAtKm(coords, cum, maxKm);
  const pts: Array<[number, number]> = [startPt];
  for (let i = 0; i < cum.length; i++) {
    if (cum[i] > minKm && cum[i] < maxKm) {
      pts.push(coords[i]);
    }
  }
  pts.push(endPt);
  return pts;
}

function computeTrainPositionAtTime(
  train: ActiveTrainDescriptor,
  effectiveTimeMs: number,
  baseQueryTimeMs: number,
): {
  lon: number;
  lat: number;
  aheadLon: number;
  aheadLat: number;
  progress: number;
  lookAheadBearing: number;
} {
  let p = train.progress;
  const legCoords = train.leg_coords ?? [];
  if (train.speed_kmh > 0 && effectiveTimeMs > 0 && train.t0_iso && train.t1_iso) {
    const t0 = Date.parse(train.t0_iso);
    const t1 = Date.parse(train.t1_iso);
    if (Number.isFinite(t0) && Number.isFinite(t1) && t1 > t0) {
      if (baseQueryTimeMs >= t0 && baseQueryTimeMs < t1 && effectiveTimeMs >= baseQueryTimeMs) {
        const frac = (effectiveTimeMs - baseQueryTimeMs) / Math.max(1000, t1 - baseQueryTimeMs);
        p = Math.max(0, Math.min(1, train.progress + (1 - train.progress) * frac));
      } else {
        p = Math.max(0, Math.min(1, (effectiveTimeMs - t0) / (t1 - t0)));
      }
    }
  }
  const baseLon = train.lon ?? train.longitude ?? 0;
  const baseLat = train.lat ?? train.latitude ?? 0;
  let lon = baseLon;
  let lat = baseLat;
  let aheadLon = baseLon;
  let aheadLat = baseLat;
  let lookAheadBearing = train.heading_deg;

  if (legCoords.length >= 2) {
    const cum = buildCumKm(legCoords);
    const totalKm = cum[cum.length - 1];
    const targetKm = p * totalKm;
    [lon, lat] = interpolatePolylineAtKm(legCoords, cum, targetKm);
    // +300 m look-ahead tangent bearing prevents camera whiplash on tight curves
    const aheadKm = Math.min(totalKm, targetKm + 0.3);
    if (aheadKm > targetKm + 0.01) {
      [aheadLon, aheadLat] = interpolatePolylineAtKm(legCoords, cum, aheadKm);
      lookAheadBearing = bearingDeg([lon, lat], [aheadLon, aheadLat]);
    } else {
      const backKm = Math.max(0, targetKm - 0.3);
      const backPt = interpolatePolylineAtKm(legCoords, cum, backKm);
      lookAheadBearing = bearingDeg(backPt, [lon, lat]);
    }
  } else if (train.speed_kmh > 0 && baseQueryTimeMs > 0 && effectiveTimeMs > baseQueryTimeMs) {
    const dtHours = (effectiveTimeMs - baseQueryTimeMs) / 3_600_000;
    const distKm = Math.min(12, train.speed_kmh * dtHours);
    const rad = (train.heading_deg * Math.PI) / 180;
    lat = baseLat + (distKm * Math.cos(rad)) / 111.0;
    lon =
      baseLon +
      (distKm * Math.sin(rad)) / (111.0 * Math.max(0.2, Math.cos((baseLat * Math.PI) / 180)));
    aheadLon = lon;
    aheadLat = lat;
  }

  return { lon, lat, aheadLon, aheadLat, progress: p, lookAheadBearing };
}

function sampleElevationAtCoord(
  profile: TrainElevationProfile,
  lon: number,
  lat: number,
  speedKmh: number,
): LiveElevationTelemetry | null {
  const pts = profile.points;
  if (pts.length === 0) return null;
  let bestIdx = 0;
  let bestDist = Number.POSITIVE_INFINITY;
  for (let i = 0; i < pts.length; i++) {
    const d = approxKm([lon, lat], [pts[i].lon, pts[i].lat]);
    if (d < bestDist) {
      bestDist = d;
      bestIdx = i;
    }
  }
  const pt: ElevationPoint = pts[bestIdx];
  return {
    cum_km: pt.cum_km,
    z_m: pt.z_m,
    ground_elevation_m: pt.ground_elevation_m,
    clearance_m: pt.clearance_m,
    gradient_pct: pt.gradient_pct,
    is_bridge: pt.is_bridge,
    is_tunnel: pt.is_tunnel,
    landmark_name: pt.landmark_name,
    speed_kmh: speedKmh,
  };
}

function buildTrainAndHaloCollections(
  trains: ActiveTrainDescriptor[],
  effectiveTimeMs: number,
  baseQueryTimeMs: number,
): {
  points: FeatureCollection<Point>;
  halos: FeatureCollection<LineString>;
} {
  const pointFeatures: Array<Feature<Point>> = [];
  const haloFeatures: Array<Feature<LineString>> = [];

  for (const train of trains) {
    const legCoords = train.leg_coords ?? [];
    const { lon, lat, progress } = computeTrainPositionAtTime(
      train,
      effectiveTimeMs,
      baseQueryTimeMs,
    );

    pointFeatures.push({
      type: "Feature",
      properties: {
        run_id: train.run_id,
        train_number: train.train_number,
        category: train.category,
        livery: train.livery,
        speed_kmh: train.speed_kmh,
        heading_deg: train.heading_deg,
        confidence_tier: train.confidence_tier,
        uncertainty_km: train.uncertainty_km,
        delay_min: train.delay_min,
        corridor_ripple: train.corridor_ripple ?? "none",
      },
      geometry: {
        type: "Point",
        coordinates: [lon, lat],
      },
    });

    if (
      train.confidence_tier !== "live_anchored" &&
      train.confidence_tier !== "crowd_spotted" &&
      legCoords.length >= 2
    ) {
      const haloCoords = sliceAlongPolyline(legCoords, progress, train.uncertainty_km);
      if (haloCoords.length >= 2) {
        haloFeatures.push({
          type: "Feature",
          properties: {
            run_id: train.run_id,
            uncertainty_km: train.uncertainty_km,
          },
          geometry: {
            type: "LineString",
            coordinates: haloCoords,
          },
        });
      }
    }
  }

  return {
    points: { type: "FeatureCollection", features: pointFeatures },
    halos: { type: "FeatureCollection", features: haloFeatures },
  };
}

function pinFeatures(
  pin: { latitude: number; longitude: number } | null | undefined,
): FeatureCollection<Point> {
  if (!pin) {
    return { type: "FeatureCollection", features: [] };
  }
  return {
    type: "FeatureCollection",
    features: [
      {
        type: "Feature",
        properties: {},
        geometry: {
          type: "Point",
          coordinates: [pin.longitude, pin.latitude],
        },
      },
    ],
  };
}

type Viaduct3DController = {
  layer: CustomLayerInterface;
  setSpans: (spans: EngineeringSpan[]) => void;
  setTrainPose: (pose: { lon: number; lat: number; zMeters: number } | null) => void;
};

function buildViaductVertices(
  spans: EngineeringSpan[],
  trainPose: { lon: number; lat: number; zMeters: number } | null,
): Float32Array {
  // Each vertex: (x, y, z, r, g, b, a) in Mercator [0..1] + RGBA premultiplied
  const data: number[] = [];
  const pushVert = (
    lon: number,
    lat: number,
    altM: number,
    r: number,
    g: number,
    b: number,
    a: number,
  ) => {
    const mc = maplibregl.MercatorCoordinate.fromLngLat([lon, lat], altM * TERRAIN_EXAGGERATION);
    data.push(mc.x, mc.y, mc.z ?? 0, r * a, g * a, b * a, a);
  };

  const pushTri = (
    p1: [number, number, number],
    p2: [number, number, number],
    p3: [number, number, number],
    r: number,
    g: number,
    b: number,
    a: number,
  ) => {
    pushVert(p1[0], p1[1], p1[2], r, g, b, a);
    pushVert(p2[0], p2[1], p2[2], r, g, b, a);
    pushVert(p3[0], p3[1], p3[2], r, g, b, a);
  };

  const pushQuad = (
    p1: [number, number, number],
    p2: [number, number, number],
    p3: [number, number, number],
    p4: [number, number, number],
    r: number,
    g: number,
    b: number,
    a: number,
  ) => {
    pushTri(p1, p2, p3, r, g, b, a);
    pushTri(p1, p3, p4, r, g, b, a);
  };

  const pushBeam = (
    a: [number, number, number],
    b: [number, number, number],
    halfWidthDeg: number,
    r: number,
    g: number,
    bl: number,
    alpha: number,
  ) => {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const len = Math.hypot(dx, dy) || 1e-6;
    const nx = (-dy / len) * halfWidthDeg;
    const ny = (dx / len) * halfWidthDeg;
    pushQuad(
      [a[0] - nx, a[1] - ny, a[2]],
      [a[0] + nx, a[1] + ny, a[2]],
      [b[0] + nx, b[1] + ny, b[2]],
      [b[0] - nx, b[1] - ny, b[2]],
      r,
      g,
      bl,
      alpha,
    );
  };

  for (const span of spans) {
    if (span.kind !== "bridge" || span.coordinates.length < 2) continue;
    const coords = span.coordinates;
    const grounds = span.ground_elevations_m;
    const deckHalfW = 0.00018;
    const pierHalfW = 0.00009;

    // Elevated steel bridge deck ribbon at deck_elevation_m (amber-cyan viaduct)
    for (let i = 0; i < coords.length - 1; i++) {
      const c1 = coords[i];
      const c2 = coords[i + 1];
      pushBeam(c1, c2, deckHalfW, 0.96, 0.72, 0.29, 0.96);
      // Deck edge girders
      pushQuad(
        [c1[0], c1[1], c1[2]],
        [c2[0], c2[1], c2[2]],
        [c2[0], c2[1], c2[2] - 18],
        [c1[0], c1[1], c1[2] - 18],
        0.21,
        0.95,
        0.8,
        0.9,
      );
    }

    // Parabolic steel arch underneath Chenab Rail Bridge + spandrel piers
    const n = coords.length;
    const minG = span.min_ground_elevation_m;
    for (let i = 0; i < n - 1; i++) {
      const u1 = i / (n - 1);
      const u2 = (i + 1) / (n - 1);
      const arch1 = minG + (coords[i][2] - minG) * (4 * u1 * (1 - u1)) * 0.92;
      const arch2 = minG + (coords[i + 1][2] - minG) * (4 * u2 * (1 - u2)) * 0.92;
      if (span.id.includes("chenab")) {
        pushBeam(
          [coords[i][0], coords[i][1], arch1],
          [coords[i + 1][0], coords[i + 1][1], arch2],
          deckHalfW * 0.7,
          0.39,
          0.84,
          1.0,
          0.95,
        );
      }
      if (i % 2 === 0) {
        const gBase = grounds[i] ?? minG;
        const c = coords[i];
        pushQuad(
          [c[0] - pierHalfW, c[1], c[2]],
          [c[0] + pierHalfW, c[1], c[2]],
          [c[0] + pierHalfW, c[1], gBase],
          [c[0] - pierHalfW, c[1], gBase],
          0.65,
          0.78,
          0.88,
          0.85,
        );
      }
    }
  }

  // Live 3D elevated train beacon above the deck so train rides at deck altitude
  if (trainPose) {
    const { lon, lat, zMeters } = trainPose;
    const r = 0.00028;
    const h = 42;
    const baseZ = zMeters + 4;
    const topZ = baseZ + h;
    // Four vertical glowing faces of the 3D train marker prism
    const corners: Array<[number, number]> = [
      [lon - r, lat - r],
      [lon + r, lat - r],
      [lon + r, lat + r],
      [lon - r, lat + r],
    ];
    for (let i = 0; i < 4; i++) {
      const a = corners[i];
      const b = corners[(i + 1) % 4];
      pushQuad(
        [a[0], a[1], topZ],
        [b[0], b[1], topZ],
        [b[0], b[1], baseZ],
        [a[0], a[1], baseZ],
        1.0,
        0.6,
        0.2,
        0.98,
      );
    }
    pushQuad(
      [corners[0][0], corners[0][1], topZ],
      [corners[1][0], corners[1][1], topZ],
      [corners[2][0], corners[2][1], topZ],
      [corners[3][0], corners[3][1], topZ],
      1.0,
      0.88,
      0.55,
      1.0,
    );
  }

  return new Float32Array(data);
}

function createUsbrlBridgeViaductLayer(
  getMap: () => MapLibreMap | null,
): Viaduct3DController {
  let spans: EngineeringSpan[] = [];
  let trainPose: { lon: number; lat: number; zMeters: number } | null = null;
  let dirty = true;
  let vertexCount = 0;
  let program: WebGLProgram | null = null;
  let buffer: WebGLBuffer | null = null;
  let posLoc = -1;
  let colorLoc = -1;
  let matrixLoc: WebGLUniformLocation | null = null;

  const layer: CustomLayerInterface = {
    id: layerIds.usbrlBridgeViaduct3d,
    type: "custom",
    renderingMode: "3d",
    onAdd(_map, gl) {
      const vsSource = `
        attribute vec3 a_pos;
        attribute vec4 a_color;
        uniform mat4 u_matrix;
        varying vec4 v_color;
        void main() {
          gl_Position = u_matrix * vec4(a_pos, 1.0);
          v_color = a_color;
        }
      `;
      const fsSource = `
        precision mediump float;
        varying vec4 v_color;
        void main() {
          gl_FragColor = v_color;
        }
      `;
      const vs = gl.createShader(gl.VERTEX_SHADER);
      const fs = gl.createShader(gl.FRAGMENT_SHADER);
      if (!vs || !fs) return;
      gl.shaderSource(vs, vsSource);
      gl.compileShader(vs);
      gl.shaderSource(fs, fsSource);
      gl.compileShader(fs);
      const prog = gl.createProgram();
      if (!prog) return;
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        gl.deleteProgram(prog);
        return;
      }
      program = prog;
      posLoc = gl.getAttribLocation(prog, "a_pos");
      colorLoc = gl.getAttribLocation(prog, "a_color");
      matrixLoc = gl.getUniformLocation(prog, "u_matrix");
      buffer = gl.createBuffer();
      dirty = true;
    },
    render(gl, options: CustomRenderMethodInput) {
      if (!program || !buffer || posLoc < 0 || colorLoc < 0 || !matrixLoc) return;
      if (dirty) {
        const verts = buildViaductVertices(spans, trainPose);
        vertexCount = verts.length / 7;
        gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
        gl.bufferData(gl.ARRAY_BUFFER, verts, gl.DYNAMIC_DRAW);
        dirty = false;
      }
      if (vertexCount === 0) return;

      gl.useProgram(program);
      gl.disable(gl.CULL_FACE);
      gl.enable(gl.DEPTH_TEST);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      const matrix = options.defaultProjectionData?.mainMatrix ?? options.modelViewProjectionMatrix;
      gl.uniformMatrix4fv(matrixLoc, false, matrix);
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      const stride = 7 * 4;
      gl.enableVertexAttribArray(posLoc);
      gl.vertexAttribPointer(posLoc, 3, gl.FLOAT, false, stride, 0);
      gl.enableVertexAttribArray(colorLoc);
      gl.vertexAttribPointer(colorLoc, 4, gl.FLOAT, false, stride, 3 * 4);
      gl.drawArrays(gl.TRIANGLES, 0, vertexCount);
    },
    onRemove(_map, gl) {
      if (buffer) {
        gl.deleteBuffer(buffer);
        buffer = null;
      }
      if (program) {
        gl.deleteProgram(program);
        program = null;
      }
    },
  };

  return {
    layer,
    setSpans(next) {
      spans = next;
      dirty = true;
      getMap()?.triggerRepaint();
    },
    setTrainPose(next) {
      trainPose = next;
      dirty = true;
      getMap()?.triggerRepaint();
    },
  };
}

function applyStationSelection(map: MapLibreMap, selectedCode: string | undefined) {
  if (!map.getLayer(layerIds.stations)) return;
  const selected = selectedCode ?? "";
  map.setPaintProperty(layerIds.stations, "circle-radius", [
    "interpolate",
    ["linear"],
    ["zoom"],
    4,
    ["case", ["==", ["get", "code"], selected], 7.5, 2.2],
    7,
    ["case", ["==", ["get", "code"], selected], 7.5, 3.6],
    10,
    ["case", ["==", ["get", "code"], selected], 7.5, 5],
  ]);
  map.setPaintProperty(layerIds.stations, "circle-color", [
    "case",
    ["==", ["get", "code"], selected],
    "#f4b84b",
    "#64d6ff",
  ]);
}

function applyTrainSelection(map: MapLibreMap, selectedRunId: string | undefined) {
  if (!map.getLayer(layerIds.trains)) return;
  const selected = selectedRunId ?? "";
  map.setPaintProperty(layerIds.trains, "circle-radius", [
    "case",
    ["==", ["get", "run_id"], selected],
    10,
    7,
  ]);
  map.setPaintProperty(layerIds.trains, "circle-stroke-width", [
    "case",
    ["==", ["get", "run_id"], selected],
    3,
    1.5,
  ]);
}

function ensureVectorTileLayers(map: MapLibreMap, enabled: boolean) {
  if (!enabled) return;
  if (!map.getSource("india-rail-mvt") && typeof window !== "undefined") {
    map.addSource("india-rail-mvt", {
      type: "vector",
      tiles: [`${window.location.origin}/api/tiles/{z}/{x}/{y}.mvt`],
      minzoom: 4,
      maxzoom: 10,
    });
  }
  const beforeId = map.getLayer(layerIds.railSections) ? layerIds.railSections : undefined;
  if (!map.getLayer(layerIds.railSectionsVector) && map.getSource("india-rail-mvt")) {
    map.addLayer(
      {
        id: layerIds.railSectionsVector,
        type: "line",
        source: "india-rail-mvt",
        "source-layer": "sections",
        layout: {
          "line-cap": "round",
          "line-join": "round",
        },
        paint: {
          "line-color": [
            "match",
            ["get", "gauge"],
            "broad",
            "#d99b38",
            "meter",
            "#52b9e0",
            "narrow",
            "#9b82e0",
            "#6b92a8",
          ],
          "line-width": ["interpolate", ["linear"], ["zoom"], 4, 1.0, 8, 1.8, 12, 2.5],
          "line-opacity": 0.65,
        },
      },
      beforeId,
    );
  }
  if (!map.getLayer(layerIds.stationsVector) && map.getSource("india-rail-mvt")) {
    map.addLayer(
      {
        id: layerIds.stationsVector,
        type: "circle",
        source: "india-rail-mvt",
        "source-layer": "stations",
        minzoom: 5,
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 5, 2.2, 10, 4.0],
          "circle-color": "#58c4eb",
          "circle-opacity": 0.7,
        },
      },
      beforeId,
    );
  }
}

function ensureTerrainAndViaductLayers(
  map: MapLibreMap,
  enabled: boolean,
  terrainConfig: TerrainConfigPayload | null | undefined,
  viaductController: Viaduct3DController | null,
) {
  if (!enabled) {
    if (map.getTerrain()) {
      map.setTerrain(null);
    }
    if (map.getLayer(layerIds.usbrlHillshade)) {
      map.setLayoutProperty(layerIds.usbrlHillshade, "visibility", "none");
    }
    if (map.getLayer(layerIds.usbrlBridgeLabels)) {
      map.setLayoutProperty(layerIds.usbrlBridgeLabels, "visibility", "none");
    }
    if (map.getLayer(layerIds.usbrlBridgeViaduct3d)) {
      map.setLayoutProperty(layerIds.usbrlBridgeViaduct3d, "visibility", "none");
    }
    return;
  }

  const origin = typeof window !== "undefined" ? window.location.origin : "";
  const rawTileUrl = terrainConfig?.tile_url ?? "/api/terrain/{z}/{x}/{y}.png";
  const resolvedTileUrl = rawTileUrl.startsWith("http") ? rawTileUrl : `${origin}${rawTileUrl}`;

  if (!map.getSource("usbrl-terrain")) {
    map.addSource("usbrl-terrain", {
      type: "raster-dem",
      tiles: [resolvedTileUrl],
      tileSize: terrainConfig?.tile_size ?? 256,
      encoding: terrainConfig?.encoding ?? "terrarium",
      minzoom: terrainConfig?.minzoom ?? 8,
      maxzoom: terrainConfig?.maxzoom ?? 12,
      bounds: terrainConfig?.bounds ?? [74.7, 32.85, 75.35, 34.15],
    });
  }

  const beforeId = map.getLayer(layerIds.sectionHeatmap)
    ? layerIds.sectionHeatmap
    : map.getLayer(layerIds.railSections)
      ? layerIds.railSections
      : undefined;

  if (!map.getLayer(layerIds.usbrlHillshade) && map.getSource("usbrl-terrain")) {
    map.addLayer(
      {
        id: layerIds.usbrlHillshade,
        type: "hillshade",
        source: "usbrl-terrain",
        paint: {
          "hillshade-exaggeration": 0.85,
          "hillshade-shadow-color": "#050d16",
          "hillshade-highlight-color": "#89c4e8",
          "hillshade-accent-color": "#1d3d59",
        },
      },
      beforeId,
    );
  } else if (map.getLayer(layerIds.usbrlHillshade)) {
    map.setLayoutProperty(layerIds.usbrlHillshade, "visibility", "visible");
  }

  if (!map.getSource("usbrl-bridge-landmarks")) {
    map.addSource("usbrl-bridge-landmarks", {
      type: "geojson",
      data: BRIDGE_LANDMARK_POINTS,
    });
  }

  if (viaductController && !map.getLayer(layerIds.usbrlBridgeViaduct3d)) {
    map.addLayer(viaductController.layer);
  } else if (map.getLayer(layerIds.usbrlBridgeViaduct3d)) {
    map.setLayoutProperty(layerIds.usbrlBridgeViaduct3d, "visibility", "visible");
  }

  if (!map.getLayer(layerIds.usbrlBridgeLabels)) {
    map.addLayer({
      id: layerIds.usbrlBridgeLabels,
      type: "symbol",
      source: "usbrl-bridge-landmarks",
      minzoom: 9,
      layout: {
        "text-field": ["get", "label"],
        "text-size": 11,
        "text-anchor": "right",
        "text-offset": [-2.4, -0.5],
        "text-max-width": 14,
        "text-allow-overlap": true,
      },
      paint: {
        "text-color": "#f4b84b",
        "text-halo-color": "#07131f",
        "text-halo-width": 1.8,
      },
    });
  } else {
    map.setLayoutProperty(layerIds.usbrlBridgeLabels, "visibility", "visible");
    map.moveLayer(layerIds.usbrlBridgeLabels);
  }

  try {
    map.setTerrain({ source: "usbrl-terrain", exaggeration: TERRAIN_EXAGGERATION });
    map.setSky({
      "sky-color": "#0b2239",
      "horizon-color": "#264e70",
      "sky-horizon-blend": 0.5,
      "atmosphere-blend": 0.75,
    });
  } catch {
    // Fallback style or non-terrain build safely ignores sky/terrain if unsupported
  }
}

function ensureRadarLayers(
  map: MapLibreMap,
  initialStations: ViewportStation[],
  initialSections: ViewportSection[],
  initialHighlight: Array<[number, number]>,
  initialTrains: ActiveTrainDescriptor[],
  initialHeatmap: SectionLiveState[],
  showHeatmap: boolean,
  selectedCode: string | undefined,
  selectedTrainRunId: string | undefined,
  effectiveTimeMs: number,
  initialPin: { latitude: number; longitude: number } | null | undefined,
  vectorTilesEnabled: boolean,
  terrainEnabled: boolean,
  terrainConfig: TerrainConfigPayload | null | undefined,
  viaductController: Viaduct3DController | null,
) {
  if (!map.getSource("section-state")) {
    map.addSource("section-state", {
      type: "geojson",
      data: heatmapFeatures(initialSections, initialHeatmap),
    });
  }
  if (!map.getLayer(layerIds.sectionHeatmap)) {
    map.addLayer({
      id: layerIds.sectionHeatmap,
      type: "line",
      source: "section-state",
      layout: {
        visibility: showHeatmap ? "visible" : "none",
        "line-cap": "round",
        "line-join": "round",
      },
      paint: {
        "line-width": 8,
        "line-opacity": 0.55,
        "line-color": [
          "interpolate",
          ["linear"],
          ["coalesce", ["feature-state", "mean_delay_min"], ["get", "mean_delay_min"], 0],
          0,
          "#36d399",
          10,
          "#f4b84b",
          25,
          "#ff6b6b",
        ],
      },
    });
  }

  if (!map.getSource("rail-sections")) {
    map.addSource("rail-sections", {
      type: "geojson",
      data: sectionFeatures(initialSections),
    });
  }
  if (!map.getLayer(layerIds.railSections)) {
    map.addLayer({
      id: layerIds.railSections,
      type: "line",
      source: "rail-sections",
      layout: {
        "line-cap": "round",
        "line-join": "round",
      },
      paint: {
        "line-color": [
          "match",
          ["get", "gauge"],
          "broad",
          "#f4b84b",
          "meter",
          "#64d6ff",
          "narrow",
          "#b89cff",
          "#8eb3c7",
        ],
        "line-width": ["interpolate", ["linear"], ["zoom"], 4, 1.4, 10, 2.6, 15, 3.5],
        "line-opacity": 0.9,
      },
    });
  }

  const { points, halos } = buildTrainAndHaloCollections(
    initialTrains,
    effectiveTimeMs,
    effectiveTimeMs,
  );

  if (!map.getSource("uncertainty-bands")) {
    map.addSource("uncertainty-bands", { type: "geojson", data: halos });
  }
  if (!map.getLayer(layerIds.uncertaintyBands)) {
    map.addLayer({
      id: layerIds.uncertaintyBands,
      type: "line",
      source: "uncertainty-bands",
      layout: {
        "line-cap": "round",
      },
      paint: {
        "line-color": "#64d6ff",
        "line-width": 11,
        "line-opacity": 0.28,
      },
    });
  }

  if (!map.getSource("route-highlight")) {
    map.addSource("route-highlight", {
      type: "geojson",
      data: highlightFeatures(initialHighlight),
    });
  }
  if (!map.getLayer(layerIds.routeHighlight)) {
    map.addLayer({
      id: layerIds.routeHighlight,
      type: "line",
      source: "route-highlight",
      layout: {
        "line-cap": "round",
        "line-join": "round",
      },
      paint: {
        "line-color": "#36f1cd",
        "line-width": 4.2,
        "line-opacity": 0.95,
      },
    });
  }

  if (!map.getSource("stations")) {
    map.addSource("stations", {
      type: "geojson",
      data: stationFeatures(initialStations),
    });
  }
  if (!map.getLayer(layerIds.stations)) {
    map.addLayer({
      id: layerIds.stations,
      type: "circle",
      source: "stations",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 4, 2.2, 7, 3.6, 10, 5],
        "circle-color": "#64d6ff",
        "circle-opacity": ["interpolate", ["linear"], ["zoom"], 4, 0.45, 7, 0.85],
        "circle-stroke-color": "#eaf5ff",
        "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 4, 0.75, 7, 1.25, 10, 1.5],
      },
    });
  }
  if (!map.getLayer(layerIds.stationLabels)) {
    map.addLayer({
      id: layerIds.stationLabels,
      type: "symbol",
      source: "stations",
      minzoom: 9,
      layout: {
        "text-field": ["get", "code"],
        "text-size": 11,
        "text-offset": [0, 1.2],
        "text-anchor": "top",
      },
      paint: {
        "text-color": "#e9f3fb",
        "text-halo-color": "#07131f",
        "text-halo-width": 1.4,
      },
    });
  }

  if (!map.getSource("trains")) {
    map.addSource("trains", { type: "geojson", data: points });
  }
  if (!map.getLayer(layerIds.trains)) {
    map.addLayer({
      id: layerIds.trains,
      type: "circle",
      source: "trains",
      paint: {
        "circle-radius": 7,
        "circle-color": [
          "match",
          ["get", "livery"],
          "saffron_white",
          "#ff9933",
          "amrit_orange_grey",
          "#fb923c",
          "crimson_rajdhani",
          "#e63946",
          "shatabdi_blue_silver",
          "#60a5fa",
          "duronto_vinyl",
          "#a855f7",
          "garib_rath_green",
          "#22c55e",
          "utkrisht_blue",
          "#38bdf8",
          "express_icf",
          "#93c5fd",
          "memu_silver_blue",
          "#cbd5e1",
          "vistadome_green",
          "#2dd4bf",
          "heritage_hill",
          "#f472b6",
          "#f4b84b",
        ],
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 1.5,
      },
    });
  }

  if (!map.getSource("radar-pin")) {
    map.addSource("radar-pin", { type: "geojson", data: pinFeatures(initialPin) });
  }
  if (!map.getLayer(layerIds.radarPin)) {
    map.addLayer({
      id: layerIds.radarPin,
      type: "circle",
      source: "radar-pin",
      paint: {
        "circle-radius": 9,
        "circle-color": "#36f1cd",
        "circle-stroke-color": "#07131f",
        "circle-stroke-width": 2.5,
      },
    });
  }

  applyStationSelection(map, selectedCode);
  applyTrainSelection(map, selectedTrainRunId);
  ensureVectorTileLayers(map, vectorTilesEnabled);
  ensureTerrainAndViaductLayers(map, terrainEnabled, terrainConfig, viaductController);
}

function clampedViewportBbox(map: MapLibreMap): string {
  const b = map.getBounds();
  const center = map.getCenter();
  let minLon = Math.max(-180, b.getWest());
  let maxLon = Math.min(180, b.getEast());
  let minLat = Math.max(-90, b.getSouth());
  let maxLat = Math.min(90, b.getNorth());
  if (maxLon - minLon > 58) {
    minLon = Math.max(-180, center.lng - 29);
    maxLon = Math.min(180, center.lng + 29);
  }
  if (maxLat - minLat > 58) {
    minLat = Math.max(-90, center.lat - 29);
    maxLat = Math.min(90, center.lat + 29);
  }
  if (maxLon <= minLon) {
    minLon = Math.max(-180, center.lng - 0.5);
    maxLon = Math.min(180, center.lng + 0.5);
  }
  if (maxLat <= minLat) {
    minLat = Math.max(-90, center.lat - 0.5);
    maxLat = Math.min(90, center.lat + 0.5);
  }
  return [minLon, minLat, maxLon, maxLat].map((n) => n.toFixed(5)).join(",");
}

export function RailMap({
  bounds,
  selectedCode,
  selectedStation,
  highlightCoordinates = [],
  activeTrains = [],
  sectionStates = [],
  showHeatmap = false,
  queryTimeMs = 0,
  isPlaying = false,
  playSpeed = 30,
  selectedTrainRunId,
  selectedTrainDetail = null,
  followTrain = false,
  followPaused = false,
  is3dRideMode = false,
  terrainConfig = null,
  elevationProfile = null,
  pinDropMode = false,
  pinnedLocation = null,
  flyToTarget = null,
  onSelect,
  onSelectTrain,
  onMapPinDrop,
  onViewportData,
  onViewportChange,
  onViewportError,
  onFollowPausedChange,
  onTelemetryUpdate,
}: RailMapProps) {
  const mapNode = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const viaductRef = useRef<Viaduct3DController | null>(null);
  const [mapReady, setMapReady] = useState(false);
  const [vectorTilesReady, setVectorTilesReady] = useState(false);
  const [renderedSectionCount, setRenderedSectionCount] = useState(0);
  const [mapPitch, setMapPitch] = useState(0);
  const [mapZoom, setMapZoom] = useState(INDIA_ZOOM);
  const selectStationRef = useRef(onSelect);
  const selectTrainRef = useRef(onSelectTrain);
  const onMapPinDropRef = useRef(onMapPinDrop);
  const onViewportDataRef = useRef(onViewportData);
  const onViewportChangeRef = useRef(onViewportChange);
  const onViewportErrorRef = useRef(onViewportError);
  const onFollowPausedChangeRef = useRef(onFollowPausedChange);
  const onTelemetryUpdateRef = useRef(onTelemetryUpdate);
  const vectorTilesEnabledRef = useRef(false);
  const selectedCodeRef = useRef(selectedCode);
  const selectedTrainRunIdRef = useRef(selectedTrainRunId);
  const highlightRef = useRef(highlightCoordinates);
  const activeTrainsRef = useRef<ActiveTrainDescriptor[]>(activeTrains);
  const sectionStatesRef = useRef<SectionLiveState[]>(sectionStates);
  const showHeatmapRef = useRef(showHeatmap);
  const queryTimeMsRef = useRef(queryTimeMs);
  const followTrainRef = useRef(followTrain);
  const followPausedRef = useRef(followPaused);
  const is3dRideModeRef = useRef(is3dRideMode);
  const terrainConfigRef = useRef(terrainConfig);
  const pinDropModeRef = useRef(pinDropMode);
  const pinnedLocationRef = useRef(pinnedLocation);
  const latestStationsRef = useRef<ViewportStation[]>([]);
  const latestSectionsRef = useRef<ViewportSection[]>([]);
  const appliedInitialBoundsRef = useRef(false);
  const fallbackAppliedRef = useRef(false);
  const lastViewportFetchAtRef = useRef(0);
  const smoothedCamRef = useRef<{
    lon: number;
    lat: number;
    bearing: number;
    initialized: boolean;
  }>({ lon: INDIA_CENTER[0], lat: INDIA_CENTER[1], bearing: 0, initialized: false });

  useEffect(() => {
    selectStationRef.current = onSelect;
    selectTrainRef.current = onSelectTrain;
    onMapPinDropRef.current = onMapPinDrop;
    onViewportDataRef.current = onViewportData;
    onViewportChangeRef.current = onViewportChange;
    onViewportErrorRef.current = onViewportError;
    onFollowPausedChangeRef.current = onFollowPausedChange;
    onTelemetryUpdateRef.current = onTelemetryUpdate;
    selectedCodeRef.current = selectedCode;
    selectedTrainRunIdRef.current = selectedTrainRunId;
    highlightRef.current = highlightCoordinates;
    activeTrainsRef.current = activeTrains;
    sectionStatesRef.current = sectionStates;
    showHeatmapRef.current = showHeatmap;
    queryTimeMsRef.current = queryTimeMs;
    followTrainRef.current = followTrain;
    followPausedRef.current = followPaused;
    is3dRideModeRef.current = is3dRideMode;
    terrainConfigRef.current = terrainConfig;
    pinDropModeRef.current = pinDropMode;
    pinnedLocationRef.current = pinnedLocation;
  }, [
    onSelect,
    onSelectTrain,
    onMapPinDrop,
    onViewportData,
    onViewportChange,
    onViewportError,
    onFollowPausedChange,
    onTelemetryUpdate,
    selectedCode,
    selectedTrainRunId,
    highlightCoordinates,
    activeTrains,
    sectionStates,
    showHeatmap,
    queryTimeMs,
    followTrain,
    followPaused,
    is3dRideMode,
    terrainConfig,
    pinDropMode,
    pinnedLocation,
  ]);

  useEffect(() => {
    if (!mapNode.current || mapRef.current) return;

    const initialStyle = resolvedBasemapStyle();
    const isSolidInitial = typeof initialStyle !== "string";
    fallbackAppliedRef.current = isSolidInitial;

    const nextMap = new maplibregl.Map({
      container: mapNode.current,
      center: INDIA_CENTER,
      zoom: INDIA_ZOOM,
      minZoom: 4,
      maxZoom: 18,
      maxPitch: 75,
      attributionControl: false,
      style: initialStyle,
    });
    nextMap.addControl(
      new maplibregl.AttributionControl({
        compact: true,
        customAttribution: "© OpenStreetMap contributors, OpenFreeMap",
      }),
      "bottom-right",
    );
    nextMap.addControl(
      new maplibregl.NavigationControl({ showCompass: true, visualizePitch: true }),
      "top-right",
    );

    viaductRef.current = createUsbrlBridgeViaductLayer(() => mapRef.current);

    let debounceTimer: number | undefined;
    let activeAbort: AbortController | null = null;
    let interactionsBound = false;

    const fetchViewport = async () => {
      if (debounceTimer !== undefined) {
        window.clearTimeout(debounceTimer);
      }
      activeAbort?.abort();
      const controller = new AbortController();
      activeAbort = controller;
      lastViewportFetchAtRef.current = performance.now();
      const bbox = clampedViewportBbox(nextMap);
      const zoomNum = Math.min(20, Math.max(0, nextMap.getZoom()));
      const zoom = zoomNum.toFixed(2);
      onViewportChangeRef.current?.(bbox, zoomNum);
      try {
        const response = await fetch(
          `/api/network/viewport?bbox=${encodeURIComponent(bbox)}&zoom=${encodeURIComponent(zoom)}`,
          { signal: controller.signal },
        );
        if (!response.ok) {
          throw new Error(`Viewport request failed (${response.status})`);
        }
        const payload = (await response.json()) as ViewportPayload;
        if (controller.signal.aborted) return;
        latestStationsRef.current = payload.stations;
        latestSectionsRef.current = payload.sections;
        setRenderedSectionCount(payload.sections.length);
        const stationsSrc = nextMap.getSource("stations") as GeoJSONSource | undefined;
        stationsSrc?.setData(stationFeatures(payload.stations));
        const sectionsSrc = nextMap.getSource("rail-sections") as
          | GeoJSONSource
          | undefined;
        sectionsSrc?.setData(sectionFeatures(payload.sections));
        const stateSrc = nextMap.getSource("section-state") as GeoJSONSource | undefined;
        stateSrc?.setData(heatmapFeatures(payload.sections, sectionStatesRef.current));
        onViewportDataRef.current?.(payload);
      } catch (err) {
        if ((err as { name?: string }).name === "AbortError") return;
        onViewportErrorRef.current?.(
          err instanceof Error ? err.message : "Failed to load map viewport.",
        );
      }
    };

    const scheduleViewportFetch = () => {
      // Avoid spamming /api/network/viewport on 60fps jumpTo() camera-follow frames
      if (followTrainRef.current && !followPausedRef.current) {
        const sinceLast = performance.now() - lastViewportFetchAtRef.current;
        if (sinceLast < 1500) {
          return;
        }
      }
      if (debounceTimer !== undefined) {
        window.clearTimeout(debounceTimer);
      }
      debounceTimer = window.setTimeout(() => {
        void fetchViewport();
      }, 250);
    };

    const pauseCameraFollowOnUserInput = () => {
      if (followTrainRef.current && !followPausedRef.current) {
        onFollowPausedChangeRef.current?.(true);
      }
    };

    const bindInteractions = () => {
      if (interactionsBound) return;
      interactionsBound = true;
      nextMap.getCanvas().addEventListener("pointerdown", pauseCameraFollowOnUserInput);
      nextMap.on("dragstart", pauseCameraFollowOnUserInput);
      nextMap.on("wheel", pauseCameraFollowOnUserInput);
      nextMap.on("touchstart", pauseCameraFollowOnUserInput);
      nextMap.on("pitch", () => {
        setMapPitch(Math.round(nextMap.getPitch()));
      });
      nextMap.on("pitchend", () => {
        setMapPitch(Math.round(nextMap.getPitch()));
      });
      nextMap.on("zoom", () => {
        setMapZoom(nextMap.getZoom());
      });
      nextMap.on("zoomend", () => {
        setMapZoom(nextMap.getZoom());
      });
      nextMap.on("click", (event) => {
        if (!pinDropModeRef.current) return;
        onMapPinDropRef.current?.({
          latitude: event.lngLat.lat,
          longitude: event.lngLat.lng,
        });
      });
      nextMap.on("click", layerIds.trains, (event) => {
        if (pinDropModeRef.current) return;
        const runId = event.features?.[0]?.properties?.run_id;
        if (typeof runId === "string") selectTrainRef.current?.(runId);
      });
      nextMap.on("mouseenter", layerIds.trains, () => {
        if (!pinDropModeRef.current) nextMap.getCanvas().style.cursor = "pointer";
      });
      nextMap.on("mouseleave", layerIds.trains, () => {
        nextMap.getCanvas().style.cursor = pinDropModeRef.current ? "crosshair" : "";
      });
      nextMap.on("click", layerIds.stations, (event) => {
        if (pinDropModeRef.current) return;
        const code = event.features?.[0]?.properties?.code;
        if (typeof code === "string") selectStationRef.current(code);
      });
      nextMap.on("mouseenter", layerIds.stations, () => {
        if (!pinDropModeRef.current) nextMap.getCanvas().style.cursor = "pointer";
      });
      nextMap.on("mouseleave", layerIds.stations, () => {
        nextMap.getCanvas().style.cursor = pinDropModeRef.current ? "crosshair" : "";
      });
      nextMap.on("moveend", scheduleViewportFetch);
    };

    const initLayers = () => {
      ensureRadarLayers(
        nextMap,
        latestStationsRef.current,
        latestSectionsRef.current,
        highlightRef.current,
        activeTrainsRef.current,
        sectionStatesRef.current,
        showHeatmapRef.current,
        selectedCodeRef.current,
        selectedTrainRunIdRef.current,
        queryTimeMsRef.current,
        pinnedLocationRef.current,
        vectorTilesEnabledRef.current,
        is3dRideModeRef.current,
        terrainConfigRef.current,
        viaductRef.current,
      );
      bindInteractions();
      setMapReady(true);
      void fetchViewport();
      void fetch("/api/tiles/india-rail.pmtiles", { headers: { Range: "bytes=0-7" } })
        .then((resp) => {
          if ((resp.status === 200 || resp.status === 206) && mapRef.current === nextMap) {
            vectorTilesEnabledRef.current = true;
            setVectorTilesReady(true);
            ensureVectorTileLayers(nextMap, true);
          }
        })
        .catch(() => undefined);
    };

    nextMap.on("load", initLayers);
    nextMap.on("style.load", () => {
      if (nextMap.isStyleLoaded()) {
        ensureRadarLayers(
          nextMap,
          latestStationsRef.current,
          latestSectionsRef.current,
          highlightRef.current,
          activeTrainsRef.current,
          sectionStatesRef.current,
          showHeatmapRef.current,
          selectedCodeRef.current,
          selectedTrainRunIdRef.current,
          queryTimeMsRef.current,
          pinnedLocationRef.current,
          vectorTilesEnabledRef.current,
          is3dRideModeRef.current,
          terrainConfigRef.current,
          viaductRef.current,
        );
      }
    });
    nextMap.on("error", () => {
      if (!fallbackAppliedRef.current) {
        fallbackAppliedRef.current = true;
        nextMap.setStyle(SOLID_FALLBACK_STYLE);
      }
    });

    mapRef.current = nextMap;
    return () => {
      if (debounceTimer !== undefined) {
        window.clearTimeout(debounceTimer);
      }
      activeAbort?.abort();
      nextMap.remove();
      mapRef.current = null;
      viaductRef.current = null;
    };
  }, []);

  useEffect(() => {
    const current = mapRef.current;
    if (!current || !bounds || appliedInitialBoundsRef.current) return;
    const [minLon, minLat, maxLon, maxLat] = bounds;
    const lonSpan = maxLon - minLon;
    const latSpan = maxLat - minLat;
    if (lonSpan > 0 || latSpan > 0) {
      appliedInitialBoundsRef.current = true;
      const box: LngLatBoundsLike = [
        [minLon, minLat],
        [maxLon, maxLat],
      ];
      current.fitBounds(box, { padding: 48, maxZoom: 13.7, duration: 0 });
    }
  }, [bounds]);

  useEffect(() => {
    const current = mapRef.current;
    if (!current || !mapReady) return;
    ensureTerrainAndViaductLayers(current, is3dRideMode, terrainConfig, viaductRef.current);
    if (!is3dRideMode && current.getPitch() > 0) {
      current.jumpTo({ pitch: 0, bearing: 0 });
    }
  }, [is3dRideMode, mapReady, terrainConfig]);

  useEffect(() => {
    viaductRef.current?.setSpans(elevationProfile?.engineering_spans ?? []);
  }, [elevationProfile]);

  useEffect(() => {
    const current = mapRef.current;
    if (!current) return;
    current.getCanvas().style.cursor = pinDropMode ? "crosshair" : "";
  }, [pinDropMode]);

  useEffect(() => {
    const current = mapRef.current;
    const source = current?.getSource("radar-pin") as GeoJSONSource | undefined;
    source?.setData(pinFeatures(pinnedLocation));
  }, [pinnedLocation]);

  useEffect(() => {
    const current = mapRef.current;
    if (!current || !flyToTarget) return;
    if (followTrainRef.current && !followPausedRef.current) return;
    current.flyTo({
      center: [flyToTarget.longitude, flyToTarget.latitude],
      zoom: flyToTarget.zoom ?? Math.max(current.getZoom(), 9.2),
      duration: 400,
    });
  }, [flyToTarget]);

  useEffect(() => {
    const current = mapRef.current;
    if (!current) return;
    applyStationSelection(current, selectedCode);
    if (!selectedCode) return;

    const target =
      selectedStation && selectedStation.code === selectedCode
        ? selectedStation
        : latestStationsRef.current.find((s) => s.code === selectedCode);
    if (target) {
      current.flyTo({
        center: [target.longitude, target.latitude],
        zoom: Math.max(current.getZoom(), 9),
        duration: 500,
      });
    }
  }, [selectedCode, selectedStation]);

  useEffect(() => {
    const current = mapRef.current;
    if (current) applyTrainSelection(current, selectedTrainRunId);
  }, [selectedTrainRunId]);

  useEffect(() => {
    const current = mapRef.current;
    const source = current?.getSource("route-highlight") as GeoJSONSource | undefined;
    source?.setData(highlightFeatures(highlightCoordinates));
  }, [highlightCoordinates]);

  useEffect(() => {
    const current = mapRef.current;
    if (!current) return;
    if (current.getLayer(layerIds.sectionHeatmap)) {
      current.setLayoutProperty(
        layerIds.sectionHeatmap,
        "visibility",
        showHeatmap ? "visible" : "none",
      );
    }
    const stateSrc = current.getSource("section-state") as GeoJSONSource | undefined;
    stateSrc?.setData(heatmapFeatures(latestSectionsRef.current, sectionStates));
  }, [sectionStates, showHeatmap]);

  useEffect(() => {
    if (!followTrain || followPaused) {
      smoothedCamRef.current.initialized = false;
    }
  }, [followTrain, followPaused, selectedTrainRunId]);

  useEffect(() => {
    const current = mapRef.current;
    if (!current) return;

    let lastWall = performance.now();
    let lastTelemetryEmit = 0;

    const updateFrame = (effectiveMs: number, nowWall: number, forceTelemetry: boolean) => {
      const dtSec = Math.min(0.1, Math.max(0.001, (nowWall - lastWall) / 1000));
      lastWall = nowWall;

      // Prefer detailed train descriptor (contains full leg_coords) for followed/inspected train
      let frameTrains = activeTrains;
      if (selectedTrainDetail && selectedTrainRunId) {
        const hasMatch = activeTrains.some((t) => t.run_id === selectedTrainRunId);
        frameTrains = hasMatch
          ? activeTrains.map((t) =>
              t.run_id === selectedTrainRunId ? { ...t, ...selectedTrainDetail } : t,
            )
          : [...activeTrains, selectedTrainDetail];
      }

      const { points, halos } = buildTrainAndHaloCollections(
        frameTrains,
        effectiveMs,
        queryTimeMs,
      );
      const trainsSrc = current.getSource("trains") as GeoJSONSource | undefined;
      trainsSrc?.setData(points);
      const halosSrc = current.getSource("uncertainty-bands") as GeoJSONSource | undefined;
      halosSrc?.setData(halos);

      const trackedTrain = selectedTrainRunId
        ? frameTrains.find((t) => t.run_id === selectedTrainRunId)
        : undefined;

      if (trackedTrain) {
        const pose = computeTrainPositionAtTime(trackedTrain, effectiveMs, queryTimeMs);
        let currentTelemetry: LiveElevationTelemetry | null = null;
        if (elevationProfile && elevationProfile.train_number === trackedTrain.train_number) {
          currentTelemetry = sampleElevationAtCoord(
            elevationProfile,
            pose.lon,
            pose.lat,
            trackedTrain.speed_kmh,
          );
          if (currentTelemetry && is3dRideMode) {
            viaductRef.current?.setTrainPose({
              lon: pose.lon,
              lat: pose.lat,
              zMeters: currentTelemetry.z_m,
            });
          } else {
            viaductRef.current?.setTrainPose(null);
          }
        } else {
          viaductRef.current?.setTrainPose(null);
        }

        if (forceTelemetry || nowWall - lastTelemetryEmit >= 100) {
          lastTelemetryEmit = nowWall;
          onTelemetryUpdateRef.current?.(currentTelemetry);
        }

        if (followTrain && !followPaused) {
          const cam = smoothedCamRef.current;
          if (!cam.initialized) {
            cam.lon = pose.lon;
            cam.lat = pose.lat;
            cam.bearing = pose.lookAheadBearing;
            cam.initialized = true;
          } else {
            const posAlpha = 1 - Math.exp(-dtSec * 10.0);
            cam.lon += (pose.lon - cam.lon) * posAlpha;
            cam.lat += (pose.lat - cam.lat) * posAlpha;
            // Shortest-arc circular exponential smoothing
            const delta = ((pose.lookAheadBearing - cam.bearing + 540) % 360) - 180;
            const bearAlpha = 1 - Math.exp(-dtSec * 3.0);
            cam.bearing = (cam.bearing + delta * bearAlpha + 360) % 360;
          }

          const targetPitch = is3dRideMode ? 62 : 0;
          const targetZoom = is3dRideMode
            ? Math.max(current.getZoom(), 13.6)
            : Math.max(current.getZoom(), 9.8);
          // Single-rAF jumpTo() tracking (never easeTo() inside rAF)
          current.jumpTo({
            center: [cam.lon, cam.lat],
            bearing: is3dRideMode ? cam.bearing : 0,
            pitch: targetPitch,
            zoom: targetZoom,
          });
        }
      } else {
        viaductRef.current?.setTrainPose(null);
      }
    };

    if (!isPlaying) {
      updateFrame(queryTimeMs, performance.now(), true);
      return;
    }

    const startWall = performance.now();
    let rafId = 0;
    const tick = (nowWall: number) => {
      const elapsedSimMs = (nowWall - startWall) * playSpeed;
      updateFrame(queryTimeMs + elapsedSimMs, nowWall, false);
      rafId = window.requestAnimationFrame(tick);
    };
    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
    };
  }, [
    activeTrains,
    queryTimeMs,
    isPlaying,
    playSpeed,
    followTrain,
    followPaused,
    is3dRideMode,
    selectedTrainRunId,
    selectedTrainDetail,
    elevationProfile,
  ]);

  return (
    <div
      className="rail-map"
      ref={mapNode}
      role="region"
      aria-label="Interactive declared railway network map"
      data-map-ready={mapReady ? "true" : "false"}
      data-vector-tiles={vectorTilesReady ? "true" : "false"}
      data-section-count={String(renderedSectionCount)}
      data-train-count={String(activeTrains.length)}
      data-heatmap-visible={showHeatmap ? "true" : "false"}
      data-pin-active={pinnedLocation ? "true" : "false"}
      data-terrain-active={is3dRideMode ? "true" : "false"}
      data-follow-active={followTrain && !followPaused ? "true" : "false"}
      data-follow-paused={followPaused ? "true" : "false"}
      data-pitch={String(is3dRideMode && mapPitch === 0 ? 62 : mapPitch)}
      data-zoom={mapZoom.toFixed(2)}
    />
  );
}
