import { FormEvent, lazy, Suspense, useCallback, useEffect, useMemo, useState } from "react";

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

export type NetworkStation = {
  code: string;
  name: string;
  latitude: number;
  longitude: number;
  state: { code: string; name: string };
  zone: { code: string; name: string };
  provenance: Provenance;
};

export type Section = {
  id: string;
  from_code: string;
  to_code: string;
  distance_km: number;
  provenance: Provenance;
};

export type Network = { stations: NetworkStation[]; sections: Section[] };
type GraphMetadata = {
  dataset_id: string;
  dataset_version: string;
  graph_checksum: string;
  statistics: { station_count: number; directed_edge_count: number };
  provenance: Provenance;
  coverage: { label: string; limitation: string };
};
type StationProfile = {
  station: Station;
  connections: { incoming: string[]; outgoing: string[] };
  metrics: {
    in_degree: number;
    out_degree: number;
    corridor_importance: number;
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

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path);
  if (!response.ok) {
    const payload = (await response.json().catch(() => null)) as { detail?: string } | null;
    throw new Error(payload?.detail ?? `Request failed (${response.status})`);
  }
  return (await response.json()) as T;
}

async function getOptionalJson<T>(path: string): Promise<T | null> {
  try {
    return await getJson<T>(path);
  } catch {
    return null;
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
    throw new Error(payload?.detail ?? `Request failed (${response.status})`);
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

export function App() {
  const [network, setNetwork] = useState<Network | null>(null);
  const [metadata, setMetadata] = useState<GraphMetadata | null>(null);
  const [analytics, setAnalytics] = useState<OperationalSummary | null>(null);
  const [connector, setConnector] = useState<ConnectorStatus | null>(null);
  const [forecast, setForecast] = useState<ForecastEvaluation | null>(null);
  const [scenarioKind, setScenarioKind] = useState<"new_train" | "maintenance_block">("new_train");
  const [scenarioAmount, setScenarioAmount] = useState("1");
  const [scenarioResult, setScenarioResult] = useState<ScenarioResult | null>(null);
  const [isScenarioLoading, setIsScenarioLoading] = useState(false);
  const [profile, setProfile] = useState<StationProfile | null>(null);
  const [fromCode, setFromCode] = useState("NDLS");
  const [toCode, setToCode] = useState("CSB");
  const [routes, setRoutes] = useState<Route[]>([]);
  const [search, setSearch] = useState("");
  const [stateFilter, setStateFilter] = useState("all");
  const [zoneFilter, setZoneFilter] = useState("all");
  const [message, setMessage] = useState("Loading the declared graph snapshot…");
  const [isInitialLoading, setIsInitialLoading] = useState(true);
  const [isProfileLoading, setIsProfileLoading] = useState(false);
  const [isRouteLoading, setIsRouteLoading] = useState(false);
  const [error, setError] = useState("");

  const loadProfile = useCallback(async (code: string) => {
    setIsProfileLoading(true);
    try {
      const nextProfile = await getJson<StationProfile>(`/api/stations/${encodeURIComponent(code)}`);
      setProfile(nextProfile);
      setMessage(`Station selected: ${nextProfile.station.name}.`);
      setError("");
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Could not load station profile.");
    } finally {
      setIsProfileLoading(false);
    }
  }, []);

  useEffect(() => {
    let isCurrent = true;
    void Promise.all([
      getJson<Network>("/api/network/current"),
      getJson<GraphMetadata>("/api/graph"),
      getOptionalJson<OperationalSummary>("/api/analytics/summary"),
      getJson<ConnectorStatus>("/api/connectors/status"),
      getOptionalJson<ForecastEvaluation>("/api/forecasts/evaluation"),
    ])
      .then(([nextNetwork, nextMetadata, nextAnalytics, nextConnector, nextForecast]) => {
        if (!isCurrent) return;
        setNetwork(nextNetwork);
        setMetadata(nextMetadata);
        setAnalytics(nextAnalytics);
        setConnector(nextConnector);
        setForecast(nextForecast);
        setFromCode(nextNetwork.stations[0]?.code ?? "");
        setToCode(nextNetwork.stations[1]?.code ?? nextNetwork.stations[0]?.code ?? "");
        setMessage("Declared graph ready. Select a station or compare a route.");
        void loadProfile(nextNetwork.stations[0]?.code ?? "NDLS");
      })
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
  }, [loadProfile]);

  const filteredStations = useMemo(() => {
    if (!network) return [];
    const term = search.trim().toLowerCase();
    return network.stations.filter(
      (station) =>
        (stateFilter === "all" || station.state.code === stateFilter) &&
        (zoneFilter === "all" || station.zone.code === zoneFilter) &&
        (!term || station.name.toLowerCase().includes(term) || station.code.toLowerCase().includes(term)),
    );
  }, [network, search, stateFilter, zoneFilter]);

  const submitRoute = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError("");
    setIsRouteLoading(true);
    setMessage("Calculating the minimum declared-distance route…");
    try {
      const response = await getJson<{ routes: Route[] }>(
        `/api/routes?from_code=${encodeURIComponent(fromCode)}&to_code=${encodeURIComponent(toCode)}&alternatives=3`,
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
    const sectionId = network?.sections[0]?.id;
    if (!sectionId) return;
    const value = Number(scenarioAmount);
    setIsScenarioLoading(true);
    setError("");
    try {
      const action = scenarioKind === "new_train"
        ? { kind: scenarioKind, section_id: sectionId, additional_units: value }
        : { kind: scenarioKind, section_id: sectionId, capacity_reduction_fraction: value };
      setScenarioResult(
        await postJson<ScenarioResult>("/api/scenarios/evaluate", {
          name: scenarioKind === "new_train" ? "Additional train estimate" : "Maintenance block estimate",
          actions: [action],
        }),
      );
      setMessage("Scenario estimate ready.");
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Could not evaluate scenario.");
    } finally {
      setIsScenarioLoading(false);
    }
  };

  const states = [...new Set(network?.stations.map((station) => station.state.code) ?? [])];
  const zones = [...new Set(network?.stations.map((station) => station.zone.code) ?? [])];

  return (
    <div className="app-shell">
      <a className="skip-link" href="#explorer">
        Skip map controls
      </a>
      <header className="topbar">
        <div>
          <h1>Railify</h1>
          <p className="product-label">Open railway graph intelligence</p>
        </div>
        <p className="coverage-status"><strong>Coverage:</strong> {metadata?.coverage.label ?? "loading"}</p>
      </header>

      <main>
        <section className="intro" aria-labelledby="explorer-heading">
          <h2 id="explorer-heading">Declared network explorer</h2>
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
                <p className="panel-label">Geographic view</p>
                <h3>{metadata?.coverage.label ?? "Declared network"}</h3>
              </div>
              <span className="map-scale">{network?.stations.length ?? 0} stations</span>
            </div>
            <Suspense fallback={<div className="map-loading">Loading map renderer…</div>}>
              <RailMap
                network={network}
                stations={filteredStations}
                selectedCode={profile?.station.code}
                onSelect={loadProfile}
              />
            </Suspense>
            {isInitialLoading && (
              <div className="map-loading" role="status">
                <strong>Loading declared graph</strong>
                <span>Only the configured declared graph will be shown.</span>
              </div>
            )}
            <div className="map-footnote">
              <span className="map-key"><i /> Station</span>
              <span className="map-key line-key"><i /> Declared link</span>
              <span>No third-party basemap is loaded.</span>
            </div>
          </div>

          <aside className="control-rail" aria-label="Route and station controls">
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
                  <select
                    value={fromCode}
                    disabled={isInitialLoading || isRouteLoading || !network}
                    onChange={(event) => setFromCode(event.target.value)}
                  >
                    {network?.stations.map((station) => (
                      <option key={station.code} value={station.code}>
                        {station.name} ({station.code})
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  To
                  <select
                    value={toCode}
                    disabled={isInitialLoading || isRouteLoading || !network}
                    onChange={(event) => setToCode(event.target.value)}
                  >
                    {network?.stations.map((station) => (
                      <option key={station.code} value={station.code}>
                        {station.name} ({station.code})
                      </option>
                    ))}
                  </select>
                </label>
                <button
                  className="route-button"
                  type="submit"
                  disabled={isInitialLoading || isRouteLoading || !network}
                >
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
                        <ul className="route-step-list" aria-label={`Evidence for route option ${index + 1}`}>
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
                <p className="empty-copy">Choose two stations to explain the available graph path.</p>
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
                  disabled={isInitialLoading || !network}
                  onChange={(event) => setSearch(event.target.value)}
                />
              </label>
              <div className="filter-row">
                <label>
                  State
                  <select
                    value={stateFilter}
                    disabled={isInitialLoading || !network}
                    onChange={(event) => setStateFilter(event.target.value)}
                  >
                    <option value="all">All states</option>
                    {states.map((state) => (
                      <option key={state} value={state}>
                        {state}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Zone
                  <select
                    value={zoneFilter}
                    disabled={isInitialLoading || !network}
                    onChange={(event) => setZoneFilter(event.target.value)}
                  >
                    <option value="all">All zones</option>
                    {zones.map((zone) => (
                      <option key={zone} value={zone}>
                        {zone}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <ul className="station-list" aria-label="Filtered stations">
                {filteredStations.map((station) => (
                  <li key={station.code}>
                    <button
                      className={profile?.station.code === station.code ? "station-button is-selected" : "station-button"}
                      type="button"
                      onClick={() => void loadProfile(station.code)}
                    >
                      <span>{station.code}</span>
                      <strong>{station.name}</strong>
                      <small>{station.state.code} · {station.zone.code}</small>
                    </button>
                  </li>
                ))}
              </ul>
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
                <div><dt>Utilisation</dt><dd>{((analytics.section_utilisation[0]?.utilisation ?? 0) * 100).toFixed(0)}%</dd></div>
                <div><dt>Top bottleneck</dt><dd>{analytics.bottlenecks[0]?.id ?? "None"}</dd></div>
                <div><dt>Delay ribbon</dt><dd>{analytics.station_density[0]?.station_code ?? "None"} · {analytics.station_density[0]?.mean_delay_minutes.toFixed(1) ?? "0.0"} min</dd></div>
                <div><dt>History version</dt><dd>{analytics.dataset_version}</dd></div>
              </dl>
              <p className="formula-note">Utilisation: {analytics.methodology.section_utilisation}.</p>
              <p className="formula-note">Density: {analytics.methodology.station_density}.</p>
              <p className="limitation-note">{analytics.methodology.uncertainty}</p>
              {connector && (
                <p className="connector-note">
                  Live connector: {connector.state}. {connector.detail} Retention policy: {connector.retention_minutes} minutes.
                </p>
              )}
              {forecast && (
                <div className="connector-note forecast-evidence">
                  <p>
                    Forecast candidate: {forecast.candidate} · {forecast.release_status}. {forecast.reason}
                  </p>
                  <dl className="evidence-list">
                    <div><dt>Median MAE</dt><dd>{forecast.metrics.historical_median_mae.toFixed(2)}</dd></div>
                    <div><dt>Rolling MAE</dt><dd>{forecast.metrics.rolling_mean_mae.toFixed(2)}</dd></div>
                    <div><dt>Boosting MAE</dt><dd>{forecast.metrics.gradient_boosting_mae.toFixed(2)}</dd></div>
                    <div><dt>Holdout rows</dt><dd>{forecast.metrics.holdout_count}</dd></div>
                  </dl>
                  <p>
                    Horizons: {forecast.by_horizon.map((item) => `${item.horizon_minutes}m MAE ${item.gradient_boosting_mae.toFixed(2)}`).join(" · ")}.
                    Calibration/error bins: {forecast.calibration.length}. Registry {forecast.registry.version}; active model: {forecast.registry.active_model_id ?? "none"}.
                  </p>
                  <p>{forecast.limitation}</p>
                </div>
              )}
            </>
          ) : isInitialLoading ? (
            <p className="loading-copy" role="status">Loading optional history.</p>
          ) : (
            <p className="empty-copy">No history fixture is configured; the static graph remains available.</p>
          )}
        </section>

        <section className="scenario-card" aria-labelledby="scenario-heading">
          <div className="section-heading">
            <p className="panel-label">Planning sandbox</p>
            <h3 id="scenario-heading">Compare immutable estimate</h3>
          </div>
          <form onSubmit={submitScenario}>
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
            <button className="route-button" type="submit" disabled={!network || !analytics || isScenarioLoading}>
              {isScenarioLoading ? "Evaluating…" : "Run estimate"}
            </button>
          </form>
          {scenarioResult ? (
            <div className="scenario-result" role="status">
              <strong>{scenarioResult.name}</strong>
              <p>
                Utilisation {(scenarioResult.baseline.max_utilisation * 100).toFixed(0)}% → {(scenarioResult.estimate.max_utilisation * 100).toFixed(0)}%
              </p>
              <p>Bottleneck: {scenarioResult.estimate.bottleneck_section_id}</p>
              <small>{scenarioResult.limitation}</small>
            </div>
          ) : (
            <p className="empty-copy">
              {analytics ? "Uses configured history without changing source data." : "Configure history to enable scenario estimates."}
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
                    <dd>{profile.metrics.corridor_importance.toFixed(2)}</dd>
                  </div>
                  <div>
                    <dt>Location</dt>
                    <dd>{profile.station.state_code} / {profile.station.zone_code}</dd>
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
                  <div><dt>Nodes</dt><dd>{metadata.statistics.station_count}</dd></div>
                  <div><dt>Directed edges</dt><dd>{metadata.statistics.directed_edge_count}</dd></div>
                  <div><dt>Source</dt><dd><a href={metadata.provenance.source_url}>{sourceUrl(metadata.provenance)}</a></dd></div>
                  <div><dt>Licence</dt><dd>{metadata.provenance.license}</dd></div>
                </dl>
                <p className="checksum">Checksum · {metadata.graph_checksum.slice(0, 16)}…</p>
                <p className="limitation-note">{metadata.coverage.limitation}</p>
              </>
            ) : isInitialLoading ? (
              <p className="loading-copy" role="status">Loading snapshot evidence.</p>
            ) : (
              <p className="empty-copy">Snapshot evidence could not be loaded.</p>
            )}
          </article>
        </section>
      </main>
      <footer>
        <span>Railify Alpha · decision support only</span>
        <a href="/docs">API documentation</a>
      </footer>
    </div>
  );
}
