import { useEffect, useRef } from "react";
import maplibregl, { GeoJSONSource, Map as MapLibreMap } from "maplibre-gl";
import type { FeatureCollection, LineString, Point } from "geojson";
import type { Network, NetworkStation } from "./railify-app";

type RailMapProps = {
  network: Network | null;
  stations: NetworkStation[];
  selectedCode: string | undefined;
  onSelect: (code: string) => void;
};

function applyStationSelection(map: MapLibreMap, selectedCode: string | undefined) {
  if (!map.getLayer("stations-hit")) return;
  const selected = selectedCode ?? "";
  map.setPaintProperty("stations-hit", "circle-radius", [
    "case",
    ["==", ["get", "code"], selected],
    7,
    5,
  ]);
  map.setPaintProperty("stations-hit", "circle-color", [
    "case",
    ["==", ["get", "code"], selected],
    "#f4b84b",
    "#64d6ff",
  ]);
}

function stationFeatures(stations: NetworkStation[]): FeatureCollection<Point> {
  return {
    type: "FeatureCollection",
    features: stations.map((station) => ({
      type: "Feature",
      properties: { code: station.code, name: station.name },
      geometry: { type: "Point", coordinates: [station.longitude, station.latitude] },
    })),
  };
}

function routeFeatures(network: Network): FeatureCollection<LineString> {
  const stations = new Map(network.stations.map((station) => [station.code, station]));
  return {
    type: "FeatureCollection",
    features: network.sections.flatMap((section) => {
      const start = stations.get(section.from_code);
      const end = stations.get(section.to_code);
      if (!start || !end) return [];
      return [
        {
          type: "Feature",
          properties: { id: section.id },
          geometry: {
            type: "LineString",
            coordinates: [
              [start.longitude, start.latitude],
              [end.longitude, end.latitude],
            ],
          },
        },
      ];
    }),
  };
}

export function RailMap({ network, stations, selectedCode, onSelect }: RailMapProps) {
  const mapNode = useRef<HTMLDivElement>(null);
  const map = useRef<MapLibreMap | null>(null);
  const selectStation = useRef(onSelect);
  const selectedStation = useRef(selectedCode);
  const visibleStations = useRef(stations);

  useEffect(() => {
    selectStation.current = onSelect;
    selectedStation.current = selectedCode;
    visibleStations.current = stations;
  }, [onSelect, selectedCode, stations]);

  useEffect(() => {
    if (!mapNode.current || map.current || !network) return;
    const initialStation = network.stations[0];
    if (!initialStation) return;
    const nextMap = new maplibregl.Map({
      container: mapNode.current,
      center: [initialStation.longitude, initialStation.latitude],
      zoom: 13.7,
      minZoom: 11,
      maxZoom: 17,
      attributionControl: false,
      style: {
        version: 8,
        sources: {},
        layers: [{ id: "field", type: "background", paint: { "background-color": "#101e2d" } }],
      },
    });
    nextMap.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    nextMap.on("load", () => {
      nextMap.addSource("declared-links", { type: "geojson", data: routeFeatures(network) });
      nextMap.addLayer({
        id: "declared-links-line",
        type: "line",
        source: "declared-links",
        paint: { "line-color": "#f4b84b", "line-width": 2.5, "line-dasharray": [2, 1] },
      });
      nextMap.addSource("stations", { type: "geojson", data: stationFeatures(visibleStations.current) });
      nextMap.addLayer({
        id: "stations-hit",
        type: "circle",
        source: "stations",
        paint: {
          "circle-radius": [
            "case",
            ["==", ["get", "code"], selectedStation.current ?? ""],
            7,
            5,
          ],
          "circle-color": [
            "case",
            ["==", ["get", "code"], selectedStation.current ?? ""],
            "#f4b84b",
            "#64d6ff",
          ],
          "circle-stroke-color": "#eaf5ff",
          "circle-stroke-width": 1.5,
        },
      });
      nextMap.on("click", "stations-hit", (event) => {
        const code = event.features?.[0]?.properties?.code;
        if (typeof code === "string") selectStation.current(code);
      });
      nextMap.on("mouseenter", "stations-hit", () => {
        nextMap.getCanvas().style.cursor = "pointer";
      });
      nextMap.on("mouseleave", "stations-hit", () => {
        nextMap.getCanvas().style.cursor = "";
      });
      applyStationSelection(nextMap, selectedStation.current);
    });
    map.current = nextMap;
    return () => {
      nextMap.remove();
      map.current = null;
    };
  }, [network]);

  useEffect(() => {
    const source = map.current?.getSource("stations") as GeoJSONSource | undefined;
    source?.setData(stationFeatures(stations));
  }, [stations]);

  useEffect(() => {
    const current = map.current;
    if (current) applyStationSelection(current, selectedCode);
  }, [selectedCode]);

  return (
    <div
      className="rail-map"
      ref={mapNode}
      role="region"
      aria-label="Interactive declared railway corridor map"
    />
  );
}
