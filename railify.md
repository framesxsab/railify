# Indian Railways Graph Intelligence Platform

## Executive summary

This is a strong final-year project idea because it sits at the intersection of graph engineering, geospatial systems, data pipelines, machine learning, and public-utility product design. The problem is genuinely large: Indian Railways reported 69,439 route kilometres across all gauges, 7,469 railway stations, 7,293 million passenger originations in 2024–25, and daily operation of 13,940 passenger trains plus 11,631 goods trains. Its punctuality index for mail and express trains improved to 77.12% in 2024–25, but that still leaves a large and visible delay-management challenge at network scale. citeturn3view4turn4view4turn29view0turn29view4

The best version of your project is **not** “just a map” and **not** “just a delay predictor”. It should be a **graph intelligence platform** with three layers working together: a nationwide infrastructure graph, a live operational graph, and a forecasting and planning layer. Indian Railways already operates several digital systems that prove the need is real: NTES provides live status and schedules, Rail Drishti exposes public operational dashboards, RTIS captures real-time movement timings, RBS computes shortest railway distances, and DCPT on FOIS/SFOORTI visualises section-wise line-capacity utilisation on a GIS map. Your project can unify these ideas into an open-source developer-friendly system with a modern interface and a credible research backbone. citeturn23search3turn15view1turn17search1turn24view0turn19view0

The most important design decision is to treat the railway as a **multi-layer graph**, not a single flat node-edge diagram. The research direction is already moving this way. A 2025 nationwide Indian Railways preprint models delay prediction on 4,735 stations and 9,336 direct station-to-station edges, while a 2023 heterogeneous GNN paper shows that modelling trains and stations as different entity types can capture delay propagation more effectively than using only one node type. That gives you a very strong academic justification for building a station graph first and then extending it into a heterogeneous operational graph later. citeturn11view0turn34view0

## Why this project matters

Static railway maps are useful for orientation, but they do not answer the questions that matter most to passengers, planners, and operations teams: *what is the fastest practical path right now; where is the network congested; which station is acting as a bottleneck; what happens if a train, block, or new station is added; and where should capacity be expanded next*. Indian Railways’ own product stack already reflects that these are distinct but connected needs: NTES handles live train information, Rail Drishti aggregates public dashboard views, RBS calculates shortest railway distances, and DCPT estimates section-wise line-capacity utilisation and displays freight terminal layers on GIS. citeturn23search3turn15view1turn24view0turn19view0

There is also a policy and scalability angle. The National Rail Plan for India 2030 aims to create a “future ready” railway system by 2030 and explicitly focuses on operational capacity and commercial strategies, including raising rail’s freight modal share to 45%. That means a project that helps reveal bottlenecks, simulate new links, identify over-utilised sections, and quantify route alternatives is aligned with a real national planning agenda rather than being an isolated academic toy. citeturn30search2turn30search4

For hiring value, this project is unusually rich. Done properly, it demonstrates system design, data engineering, graph modelling, front-end visualisation, API design, MLOps, documentation, benchmarking, and open-source governance in one portfolio piece. It is much more compelling than a narrow CRUD app because it solves a hard public-infrastructure problem with measurable outputs and a demo that non-technical reviewers can immediately understand. The credibility comes from grounding the work in actual Indian Railways systems and official data surfaces rather than inventing a fictional dataset. citeturn15view1turn16view0turn24view0turn19view0

## Data sources and licensing reality

The project lives or dies on data strategy. The right approach is to start with openly reusable static geography and public query surfaces, then design a clean abstraction layer so that approved operational feeds can be plugged in later without redesigning the whole platform.

| Source class | What it gives you | Project use |
|---|---|---|
| **Indian Railways Year Book and Annual Report** | Official network scale, station counts, train counts, passenger volumes, punctuality and safety indicators | Baseline facts, KPI benchmarking, documentation and validation citeturn3view4turn4view4turn29view0turn29view4 |
| **RBS** | Station master data by zone/division and shortest railway distance and route combinations between stations | Station registry, routing validation, fare-distance and corridor sanity checks citeturn24view0turn25view0 |
| **PRS and NTES public enquiry surfaces** | Reserved train schedules, train-between-stations queries, station-name/code lookup, live status and exception information | Timetable layer and public-facing query layer for trains and stations citeturn23search1turn23search2turn23search3turn23search4 |
| **RTIS plus COA linkage** | Real-time acquisition of arrival, departure and run-through timings from locomotives, linked into control systems and passenger information | Live event ingestion and higher-quality delay labels citeturn17search1turn17search6turn16view2 |
| **Rail Drishti** | Public dashboard with trains-on-run, station information, passenger earnings, freight metrics and grievance views | Aggregated visual analytics and product inspiration for public dashboards citeturn15view1 |
| **FOIS, SFOORTI and DCPT** | GIS-based line-capacity utilisation, freight terminal layers, section congestion, section statistics, infrastructure-planning use cases | Planning dashboard, freight-density overlay, bottleneck heatmaps, digital twin features citeturn19view0 |
| **OpenStreetMap, Geofabrik and OpenRailwayMap** | Daily downloadable India extracts, railway tags, station tags and detailed railway infrastructure representations under ODbL/related attribution rules | Open base map, track geometry, station geocoding and open-source bootstrap dataset citeturn22search0turn22search2turn12search8turn12search16turn21search8turn21search12 |

A crucial practical point is that **public availability is not the same as unrestricted API reuse**. CRIS lists Pravah as the API platform for Indian Railways, but its terms say the platform is for the user’s own organisation or entity, does not grant proprietary rights over APIs, and forbids sublicensing to third parties. For an open-source public project, that means your safest plan is: keep the **code open**, keep the **open geography open**, and treat any official operational API integrations as **connector modules** that require separate approval and cannot simply be mirrored into a public repo or public dataset. citeturn7view1turn7view2

There is also an important modelling insight hidden in the data. Officially, Indian Railways reports 7,469 stations, but the 2025 nationwide Indian Railway Network delay-prediction dataset covers 4,735 stations because it focuses on long-distance operational data rather than every station in the full network. In other words, your project should keep **two source-of-truth station universes**: a full master station graph for mapping and planning, and a modelling subset for delay prediction whenever the live data covers only part of the network. citeturn4view4turn11view0

## Recommended system architecture

### Graph model

The most robust design is a **national supergraph** with multiple materialised views, not separate isolated state graphs. Indian Railways’ own data systems already organise core operational data by zones and divisions, and RBS/DCPT expose exactly those filters. A statewise view is still useful for users and presentation, but the underlying graph should remain national because railway routes and operational bottlenecks do not respect state boundaries. citeturn25view0turn19view0

Use a layered schema:

**Physical layer.** Nodes are stations, junctions, terminals, sidings, yards, depots, and optionally platforms. Edges are track sections with attributes such as gauge, line type, electrification, permissible direction, inter-station distance, and source provenance from OSM or official master data. OpenRailwayMap and OSM give you the open start here, while RBS gives you an official distance and route-combination reference for validation. citeturn12search8turn12search16turn24view0

**Schedule layer.** Trips, stop-times, route variants, days of run, halts, and reserved/unreserved service types should be normalised into a GTFS-like schema even if you are not yet publishing real GTFS feeds. GTFS is the dominant open standard for schedules and stop-level transit data, and OpenTripPlanner is built precisely to turn GTFS plus OSM into journey-planning and network-analysis services. citeturn20search0turn20search8turn27search0turn27search15

**Operations layer.** This is where every actual arrival, departure, cancellation, delay minute, exception, and train event is stored as time-stamped facts. Start with public NTES-style live status when possible, and design the schema so RTIS-derived event streams can be ingested later. RTIS exists specifically to capture real-time train movement timings and integrate them with COA and passenger information. citeturn23search3turn17search1turn17search6

**Capacity layer.** This is where your project becomes genuinely strategic. DCPT already colours sections green under 100% utilisation, orange between 100% and 130%, and red above 130%. It also includes terminal layers such as ports, coal mines, cement plants, oil refineries and other freight-generating nodes. That should become your congestion and infrastructure-planning overlay. citeturn19view0

**Learning layer.** For ML, do not immediately train on the whole messy graph. Build feature snapshots per station, per section, and per hour. The Indian RSTGCN paper specifically argues that average hourly arrival delay at stations is a useful operational target, and adds features such as average and total arrival and departure delays plus hourly headway. The heterogeneous GNN paper shows a further upgrade path in which stations, trains and their interactions are represented as different node and edge types. citeturn11view0turn34view0

### Storage and services

A good engineering split is to keep **geometries and historical event tables** in a geospatial relational store or lakehouse, and keep a **property graph store** for graph algorithms, traversals, neighbourhood search, influence metrics, and interactive exploration. Neo4j’s graph tooling explicitly supports path finding, centrality, community detection, node embeddings and graph ML, while NetworkX remains an excellent open Python workbench for prototyping shortest paths and experimental algorithms before productionising them. citeturn32search8turn32search14turn32search5turn32search0turn13search5turn13search9

For front-end visualisation, you need **two different canvases** rather than one overloaded view. Use a geospatial map for route layers, corridors, heatmaps, station density and section utilisation; kepler.gl is well-suited to large geospatial datasets and can render millions of points and trips. Then use a graph-specific renderer for relational exploration such as “show me all alternative corridors from this junction” or “show me the stations whose delays most strongly affect this zone”; Sigma.js is explicitly built to render and interact with large graphs in the browser using WebGL, and Graphistry is useful if you later need GPU-accelerated visual analysis on very large subgraphs. citeturn13search3turn13search11turn26search13turn14search0turn14search3

For traveller-facing journey planning, OpenTripPlanner is the cleanest open-source benchmark. It already combines OSM and GTFS-class data to serve itinerary planning and transport network analysis. Even if you do not deploy OTP in the first version, designing your schedule layer so that it can be exported into GTFS-compatible tables is a smart architecture decision because it future-proofs the system for route planning, accessibility features, and third-party interoperability. citeturn27search0turn27search15turn20search0turn20search11

## Analytics and machine learning plan

Your analytics should start with **useful deterministic metrics**, then graduate to forecasting.

The first analytics pack should answer five simple questions. Which stations are structurally critical? Which sections are over-utilised? Which corridors absorb the most trains? What are sensible alternatives when one path is delayed? Which stations are dense because of topology versus dense because of traffic? Betweenness centrality is directly suited to identifying bridge-like nodes in a graph, and shortest-path algorithms support routing and alternative-route discovery. Neo4j and NetworkX both expose these families of algorithms cleanly. citeturn32search0turn32search5turn13search5turn13search9

For a **station density score**, do not rely on a single number like “number of trains stopping here”. A better composite score is:

`density_score = weighted(train_count, unique_routes, delay_minutes, betweenness, nearby_section_utilisation, platform/terminal role)`

This is especially powerful because it separates very different station types: a terminal with huge passenger footprint, a junction with outsized network influence, and a freight-heavy node with low passenger visibility but high corridor impact. The need for this distinction is consistent with both graph centrality logic and DCPT’s capacity-oriented section analysis. citeturn32search0turn19view0

For delay prediction, the best phased approach is:

**Baseline stage.** Historical median delay by station and hour, rolling averages, route-level lag features, and simple gradient-boosted models. This gives you a baseline that is easy to explain and hard to beat by accident.  
**Graph stage.** Move to a station-wise spatio-temporal graph model in the style of RSTGCN, because that formulation is already tailored to Indian Railways and uses hourly headway and aggregated delay features.  
**Advanced stage.** Extend to a heterogeneous graph where stations, trains, and perhaps sections are distinct node types, following the logic of the heterogeneous GNN work, especially if you gain access to better event streams and train-level interactions. citeturn11view0turn34view0

There is another strong idea from Indian Railways’ own planning stack that you should re-use: **capacity simulation**. DCPT’s methodology explains that line capacity is estimated through SATSaNG by plotting passenger services and then fitting freight paths into the residual capacity of the section using operational constraints such as headway, acceleration/deceleration time loss, detention and block operating time. That means your project can evolve beyond passive prediction into a lightweight “what-if” simulator: *what happens to corridor utilisation if I add one more train here; if a port doubles capacity in five years; if a new halt is introduced; or if a maintenance block is lengthened*. That would make the project interesting not only to software teams but also to transport-planning and operations teams. citeturn19view0

## Delivery roadmap and SDLC

A clean SDLC is part of what will make this feel like a serious engineering project rather than a hackathon demo.

| Phase | What you build | Why it matters |
|---|---|---|
| **Discovery** | Data inventory, licences, provenance registry, station master reconciliation, architecture decision records | Prevents later collapse from bad data, schema drift or licence mistakes |
| **Foundations** | National station and section graph, map UI, shortest-route queries, station pages, route explorer, state and zone filters | Gives a working public demo very early |
| **Operational MVP** | Live train overlay, delay ribbons, section heatmaps, top bottlenecks, station density score, route alternatives | Makes the project visibly useful to travellers and planners |
| **Forecasting** | Baselines, RSTGCN-style station delay model, evaluation dashboards, model cards, feature store | Adds research depth and hiring value |
| **Planning tools** | New-train and new-link simulation, maintenance-block scenarios, corridor stress-testing, expansion ranking | Turns the project from dashboard into decision support |
| **Open-source maturity** | Documentation, reproducible pipelines, tests, sample data, Docker, CI, contributor guide, roadmap | Makes the project credible and reusable by others |

The MVP should be consciously narrower than the final vision. A very strong first public release would include: a nationwide graph of stations and direct links, route search between any two stations, live train status overlays where public data allows it, station profile pages, a corridor congestion heatmap, and a “why is this station important?” explanation based on graph metrics and traffic. All of that is already justified by official systems and public standards: RBS for shortest-distance logic, NTES and PRS for public train and station surfaces, Rail Drishti for dashboard inspiration, and OSM/GTFS-compatible modelling for maps and itinerary preparation. citeturn24view0turn23search2turn23search3turn15view1turn20search0turn27search0

The main risks are manageable if you design for them early. The biggest are data access, data quality, and licence boundaries. DCPT itself states that the quality of estimated capacities depends on the quality of data entered into SATSaNG and that its beta release needs verification. Pravah’s terms also make clear that official APIs cannot simply be treated as a public open-data firehose. So your architecture should keep provenance tags on every dataset, allow multiple confidence levels, and make clear to users whether a view is based on official validated data, public query surfaces, or inferred open data. citeturn19view0turn7view1

## Codex spec draft

The following draft is the kind of spec file I would put into a repo as `specs/indian-rail-graph-platform.yaml`. It is written to be implementable, portfolio-friendly and extensible.

```yaml
project:
  name: indian-rail-graph-platform
  short_name: IRGP
  vision: >
    Build an open-source graph intelligence platform for Indian Railways that
    maps stations, track connectivity, train movement, delay propagation and
    corridor congestion for both travellers and planners.
  goals:
    - Provide a nationwide graph view of the railway network
    - Offer public-facing route exploration and station intelligence
    - Estimate and visualise delay and congestion patterns
    - Support scenario planning for new trains, stations and links
    - Keep the code open-source and data integrations provenance-aware

personas:
  - name: traveller
    needs:
      - find practical routes between stations
      - compare alternatives when delays occur
      - view station context and corridor congestion
  - name: planner
    needs:
      - identify bottlenecks and over-utilised sections
      - evaluate new routes, blocks and capacity changes
      - inspect freight and passenger interaction zones
  - name: researcher
    needs:
      - reproducible graph datasets
      - delay prediction benchmarks
      - clean APIs and documentation

scope:
  in_scope:
    - station graph
    - section graph
    - train schedule normalisation
    - live delay/event ingestion where legally permitted
    - graph analytics
    - map and graph UI
    - delay forecasting
    - scenario simulation
  out_of_scope_initially:
    - safety-critical dispatch control
    - fully automated timetable generation
    - unrestricted mirroring of restricted official APIs
    - private passenger data

data_sources:
  official_public:
    - yearbook_reports
    - rbs_routes_station_master
    - prs_reserved_schedule
    - ntes_public_queries
    - rail_drishti_public_dashboards
  official_controlled:
    - pravah_api_integrations
    - rtis_event_feeds
    - fois_sfoorti_dcpt
  open:
    - openstreetmap_india_extracts
    - openrailwaymap_layers
  research:
    - rstgcn_irn_dataset_if_released

licensing:
  code_license: Apache-2.0
  data_policy:
    - keep open data separated from restricted operational feeds
    - store provenance and licence metadata for every dataset
    - enforce OSM attribution and share-alike obligations where applicable
    - do not redistribute controlled official API payloads without approval

architecture:
  layers:
    - name: physical_graph
      entities: [station, junction, terminal, siding, section]
      relationships: [connects_to, belongs_to_zone, belongs_to_state]
    - name: schedule_graph
      entities: [trip, stop_time, service_day, route_variant]
      relationships: [halts_at, traverses, continues_as]
    - name: operations_graph
      entities: [train_event, delay_snapshot, cancellation, exception]
      relationships: [occurred_at, affects, follows, propagates_to]
    - name: capacity_graph
      entities: [section_capacity, terminal, commodity_zone, maintenance_block]
      relationships: [feeds, constrains, overloads]
    - name: learning_graph
      entities: [station_hour_snapshot, model_feature_set, forecast]
      relationships: [derived_from, predicts_for]

services:
  backend:
    - api_gateway
    - auth_service
    - station_service
    - routing_service
    - live_status_service
    - analytics_service
    - forecasting_service
    - simulation_service
  pipelines:
    - station_master_ingest
    - osm_track_ingest
    - schedule_normaliser
    - live_event_ingest
    - feature_store_builder
    - model_training_pipeline
  frontend:
    - national_map
    - graph_explorer
    - station_profile
    - route_compare
    - congestion_dashboard
    - planner_sandbox

storage:
  authoritative_geo_store: postgres_or_equivalent
  graph_store: neo4j_or_equivalent
  event_store: parquet_lake_or_equivalent
  cache: redis_or_equivalent
  search: opensearch_or_equivalent

analytics:
  metrics:
    - betweenness_centrality
    - weighted_shortest_path
    - k_alternative_paths
    - station_density_score
    - section_utilisation_score
    - delay_propagation_score
  forecasting:
    target: average_hourly_arrival_delay_per_station
    baselines:
      - historical_median
      - rolling_mean
      - gradient_boosting
    advanced_models:
      - stgcn_family
      - rstgcn_like_model
      - hetero_gnn_optional

api_examples:
  - GET /stations/{code}
  - GET /routes?from=NDLS&to=HWH
  - GET /stations/{code}/importance
  - GET /corridors/{id}/utilisation
  - GET /forecasts/stations/{code}?horizon=180
  - POST /simulate/new-train
  - POST /simulate/new-link

quality_and_governance:
  provenance_required: true
  dataset_versioning: true
  reproducible_training: true
  ci_cd: true
  documentation:
    - architecture_decisions
    - schema_docs
    - contributor_guide
    - model_cards
    - data_dictionary

release_plan:
  milestone_alpha:
    - nationwide static graph
    - route search
    - station pages
  milestone_beta:
    - live overlays
    - congestion heatmaps
    - graph analytics
  milestone_v1:
    - delay prediction
    - scenario planning
    - public docs and docker deployment

success_metrics:
  product:
    - route_query_latency_p95_under_2s
    - station_page_load_under_1s_cached
    - national_graph_build_reproducible
  ml:
    - beat_historical_baseline_on_mae
    - zone_level_error_breakdowns
    - forecast_horizon_dashboard
  open_source:
    - complete_setup_instructions
    - sample_dataset
    - first_external_contributor
```

This spec is grounded in the present Indian Railways digital landscape rather than in fantasy architecture. RBS already supports shortest-distance and route-combination logic, NTES and PRS already expose public schedule and live-information surfaces, RTIS already captures movement timings, Rail Drishti already demonstrates public dashboard demand, and DCPT/SATSaNG already formalise line-capacity and bottleneck analysis on GIS. The layered spec above simply turns those fragmented capabilities into one coherent open-source platform with clear separation between open data, public query surfaces, and restricted operational integrations. citeturn24view0turn23search2turn23search3turn17search1turn15view1turn19view0turn7view1

The most important implementation choice is to ship in this order: **open national graph first, live overlays second, forecasting third, planning sandbox fourth**. That order keeps the project demonstrable from week one, keeps you inside safer licensing boundaries, and still leaves a clear path toward a serious railway intelligence system that can impress both recruiters and domain stakeholders. The academic path is also clear: the station-wise nationwide graph from the Indian RSTGCN work gives you a realistic first prediction target, while the heterogeneous GNN literature gives you the next research step once richer live operational data becomes available. citeturn11view0turn34view0