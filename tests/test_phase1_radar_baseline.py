import ipaddress
import math
import random
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

import app.main as main_module
from app.data_contracts import (
    DataClassification,
    Dataset,
    DatasetVersion,
    Direction,
    Gauge,
    Geometry,
    ImportBundle,
    Provenance,
    Section,
    State,
    Station,
    Zone,
    validate_bundle,
)
from app.geometry import douglas_peucker
from app.graph_intelligence import GraphIntelligence, RouteNotFoundError, _haversine_km
from app.graph_snapshots import (
    GraphBuildManifest,
    GraphEdge,
    GraphNode,
    GraphSnapshot,
    GraphStatistics,
    build_graph_snapshot,
    graph_checksum,
)
from app.osm_import import (
    RailwayCollector,
    TrackEdge,
    TurnPolicy,
    collapse_parallel_corridors,
    compress_station_graph,
    compress_station_graph_chain_walk,
    deflection_deg,
)
from app.scenarios import NewTrainAction, ScenarioEngine, ScenarioRequest


def _test_provenance() -> Provenance:
    return Provenance(
        source_name="phase1 test",
        source_url="https://example.test/data",
        license="CC0-1.0",
        retrieved_at="2026-07-25T00:00:00Z",
        confidence="synthetic test",
    )


def _synthetic_bundle(station_count: int) -> ImportBundle:
    prov = _test_provenance()
    stations: list[Station] = []
    for idx in range(station_count):
        code = f"S{idx:05d}"
        lon = 70.0 + (idx % 100) * 0.1
        lat = 10.0 + (idx // 100) * 0.1
        stations.append(
            Station(
                id=f"station:{code}",
                code=code,
                name=f"Station {idx}",
                state=State(code="DL", name="Delhi"),
                zone=Zone(code="NR", name="Northern Railway"),
                latitude=lat,
                longitude=lon,
                provenance=prov,
            )
        )
    sections = [
        Section(
            id=f"section:{stations[i].code}-{stations[i + 1].code}",
            from_code=stations[i].code,
            to_code=stations[i + 1].code,
            gauge=Gauge.BROAD,
            direction=Direction.BIDIRECTIONAL,
            distance_km=10.0,
            geometry=Geometry(
                coordinates=[
                    (stations[i].longitude, stations[i].latitude),
                    (stations[i + 1].longitude, stations[i + 1].latitude),
                ]
            ),
            provenance=prov,
        )
        for i in range(station_count - 1)
    ]
    return ImportBundle(
        dataset=DatasetVersion(
            dataset=Dataset(id="synthetic-scale-test", name="Synthetic scale test"),
            version="1.0.0",
            classification=DataClassification.OPEN,
            synthetic=True,
            provenance=prov,
        ),
        stations=stations,
        sections=sections,
    )


def test_validate_bundle_20k_stations_fast_and_detects_duplicates() -> None:
    bundle = _synthetic_bundle(20_000)
    started = time.perf_counter()
    report = validate_bundle(bundle)
    elapsed = time.perf_counter() - started

    assert report.is_valid
    assert elapsed < 1.0

    dup_bundle = bundle.model_copy(
        update={
            "stations": [bundle.stations[0], bundle.stations[0], *bundle.stations[1:5]],
            "sections": [bundle.sections[0], bundle.sections[0]],
        }
    )
    dup_report = validate_bundle(dup_bundle)
    assert not dup_report.is_valid
    codes = [(issue.code, issue.record_id) for issue in dup_report.issues]
    assert ("duplicate_station_code", "station:S00000") in codes
    assert ("duplicate_section_id", "section:S00000-S00001") in codes


def test_nearby_spatial_grid_matches_brute_force_on_2k_stations() -> None:
    rng = random.Random(42)
    prov = _test_provenance()
    nodes = [
        GraphNode(
            code=f"N{idx:04d}",
            name=f"Random {idx}",
            latitude=rng.uniform(8.0, 34.0),
            longitude=rng.uniform(68.0, 96.0),
            state_code="TS",
            zone_code="TZ",
            provenance=prov,
        )
        for idx in range(2_000)
    ]
    edges = [
        GraphEdge(
            id=f"edge:{nodes[0].code}-{nodes[1].code}",
            source_section_id=f"section:{nodes[0].code}-{nodes[1].code}",
            from_code=nodes[0].code,
            to_code=nodes[1].code,
            distance_km=5.0,
            gauge="broad",
            provenance=prov,
        )
    ]
    snapshot = GraphSnapshot(
        manifest=GraphBuildManifest(
            dataset_id="random-2k",
            dataset_version="1.0.0",
            input_checksum="0" * 64,
            graph_checksum=graph_checksum(nodes, edges),
            statistics=GraphStatistics(
                station_count=len(nodes),
                directed_edge_count=len(edges),
                weak_component_count=1999,
                component_sizes=[2] + [1] * 1998,
                largest_component_size=2,
                isolated_station_count=1998,
            ),
            provenance=prov,
        ),
        nodes=nodes,
        edges=edges,
    )
    gi = GraphIntelligence(snapshot)

    for lat, lon, radius in [(28.6, 77.2, 50.0), (19.0, 72.8, 120.0), (12.9, 77.6, 25.0)]:
        indexed = gi.nearby_stations(lat, lon, radius, limit=50, offset=0)
        brute = sorted(
            (
                (node, _haversine_km(lat, lon, node.latitude, node.longitude))
                for node in nodes
                if _haversine_km(lat, lon, node.latitude, node.longitude) <= radius
            ),
            key=lambda item: (item[1], item[0].code),
        )[:50]
        assert [(s.code, d) for s, d in indexed] == [(s.code, d) for s, d in brute]


def test_disconnected_components_and_non_blocking_large_metrics(tmp_path: Path) -> None:
    bundle = _synthetic_bundle(2_005)
    # Remove edge between 0 and 1 so S00000 is isolated in component 0 while others connect
    split_bundle = bundle.model_copy(update={"sections": bundle.sections[1:]})
    snapshot = build_graph_snapshot(split_bundle)
    gi = GraphIntelligence(snapshot)

    assert gi.component_of("S00000") != gi.component_of("S00001")
    with pytest.raises(RouteNotFoundError, match="different network components"):
        gi.routes("S00000", "S00001", alternatives=1)

    # Large graph (> 2000 nodes) does not block on metrics_for()
    started = time.perf_counter()
    metrics = gi.metrics_for("S00001")
    elapsed = time.perf_counter() - started
    assert elapsed < 0.25
    assert metrics["metrics_status"] in {"computing", "ready"}
    if metrics["metrics_status"] == "computing":
        assert metrics["betweenness_centrality"] is None
        assert metrics["corridor_importance"] is None

    # Precomputed sidecar loading
    sidecar = tmp_path / "metrics.json"
    import json

    sidecar.write_text(
        json.dumps(
            {
                "graph_checksum": snapshot.manifest.graph_checksum,
                "approximate": True,
                "betweenness": {node.code: 0.01 for node in snapshot.nodes},
            }
        ),
        encoding="utf-8",
    )
    gi2 = GraphIntelligence(snapshot)
    assert gi2.load_precomputed_metrics(sidecar)
    loaded_metrics = gi2.metrics_for("S00001")
    assert loaded_metrics["metrics_status"] == "ready"
    assert loaded_metrics["betweenness_centrality"] == 0.01
    assert "approximate: 256-pivot sampled betweenness" in str(loaded_metrics["formula"])


def test_station_facets_viewport_bounds_and_permissions_headers() -> None:
    with TestClient(main_module.app) as client:
        facets = client.get("/api/stations/facets")
        assert facets.status_code == 200
        assert facets.json()["states"] == [
            {"code": "DL", "name": "Delhi"},
            {"code": "JK", "name": "Jammu & Kashmir"},
            {"code": "UP", "name": "Uttar Pradesh"},
        ]
        assert facets.json()["zones"] == [
            {"code": "NCR", "name": "North Central"},
            {"code": "NR", "name": "Northern"},
        ]

        all_stations = client.get("/api/stations")
        assert all_stations.status_code == 200
        assert len(all_stations.json()["items"]) == 18

        filtered = client.get("/api/stations", params={"state": "DL", "zone": "NR"})
        assert filtered.status_code == 200
        assert len(filtered.json()["items"]) == 2

        graph_meta = client.get("/api/graph")
        assert graph_meta.status_code == 200
        assert len(graph_meta.json()["bounds"]) == 4

        vp = client.get(
            "/api/network/viewport",
            params={"bbox": "77.0,28.5,77.5,28.8", "zoom": 10},
        )
        assert vp.status_code == 200
        assert {s["code"] for s in vp.json()["stations"]} == {"CSB", "GZB", "NDLS"}
        assert len(vp.json()["sections"]) >= 1
        assert vp.json()["truncated"] is False

        bad_vp = client.get(
            "/api/network/viewport",
            params={"bbox": "60.0,10.0,130.0,30.0", "zoom": 5},
        )
        assert bad_vp.status_code == 422

        assert "geolocation=(self)" in vp.headers["permissions-policy"]
        assert "https://tiles.openfreemap.org" in vp.headers["content-security-policy"]


def test_client_ip_trusted_proxy_resolution() -> None:
    proxies = (ipaddress.ip_network("10.0.0.0/8"),)

    def make_req(peer: str, xff: str | None = None) -> Request:
        headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/health",
            "headers": headers,
            "client": (peer, 12345),
        }
        return Request(scope)

    # Untrusted peer spoofing XFF is ignored
    assert main_module.client_ip(make_req("198.51.100.7", "203.0.113.9"), proxies) == "198.51.100.7"
    # Trusted proxy chain resolves right-to-left skipping trusted proxies
    assert (
        main_module.client_ip(make_req("10.0.0.2", "192.0.2.5, 203.0.113.8, 10.0.0.1"), proxies)
        == "203.0.113.8"
    )
    # Invalid XFF falls back to peer
    assert main_module.client_ip(make_req("10.0.0.2", "not-an-ip"), proxies) == "10.0.0.2"


def test_douglas_peucker_simplification() -> None:
    line = [(0.0, 0.0), (1.0, 0.0), (2.0, 0.0), (2.0, 2.0), (4.0, 2.0)]
    simplified = douglas_peucker(line, 0.1)
    assert simplified == [(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (4.0, 2.0)]


def test_scenario_engine_reuses_baseline_topology_for_new_train() -> None:
    engine = ScenarioEngine(
        [{"section_id": "section:AA-BB", "observed_units": 4.0, "capacity_units": 10.0}],
        [("AA", "BB", 12.0), ("BB", "AA", 12.0)],
    )
    result = engine.run(
        ScenarioRequest(
            name="Add train",
            actions=[
                NewTrainAction(
                    kind="new_train",
                    section_id="section:AA-BB",
                    additional_units=2.0,
                )
            ],
        )
    )
    assert result["baseline"]["max_utilisation"] == 0.4
    assert result["estimate"]["max_utilisation"] == 0.6
    assert result["deltas"]["reachable_pair_count"] == 0


def test_osm_hooks_deflection_chain_walk_bypass_and_reversal() -> None:
    assert deflection_deg((0.0, 0.0), (1.0, 0.0), (2.0, 0.0)) == pytest.approx(0.0, abs=1e-6)
    assert deflection_deg((0.0, 0.0), (0.0, 1.0), (1.0, 1.0)) == pytest.approx(90.0, abs=0.5)
    assert deflection_deg((0.0, 0.0), (1.0, 0.0), (0.0, 0.0)) == pytest.approx(180.0, abs=1e-6)

    # Bypass chord AA->4->5->CC around junction BB:
    # Voronoi gives node 5 to BB (1.5km vs AA's 3.0km), so Voronoi only emits AA-BB & BB-CC.
    # Chain-walk follows branch AA->4->5->CC directly to CC, preserving the AA-CC bypass.
    collector = RailwayCollector(known_codes={"AA", "BB", "CC"})
    coords = {
        1: (77.00, 28.00),  # AA
        4: (77.015, 28.00),  # junction before BB
        2: (77.03, 28.005),  # BB
        5: (77.045, 28.00),  # junction after BB
        3: (77.08, 28.00),  # CC
    }
    collector.coordinates = coords
    collector.adjacency = {nid: {} for nid in coords}

    def add_undir(u: int, v: int, dist: float) -> None:
        collector.adjacency[u][v] = TrackEdge(dist, Gauge.BROAD)
        collector.adjacency[v][u] = TrackEdge(dist, Gauge.BROAD)

    add_undir(1, 4, 1.5)
    add_undir(4, 2, 1.5)
    add_undir(2, 5, 1.5)
    add_undir(4, 5, 1.5)
    add_undir(5, 3, 4.0)

    roots = {"AA": 1, "BB": 2, "CC": 3}
    voronoi = compress_station_graph(collector, roots)
    chain = compress_station_graph_chain_walk(
        collector, roots, turn_policy=TurnPolicy(max_deflection_deg=60.0)
    )
    assert ("AA", "CC") not in voronoi
    assert ("AA", "CC") in chain
    assert math.isclose(chain[("AA", "CC")][0], 7.0)

    # Acute ~160 deg switchback at intermediate node 12: 11 (AA) -> 12 -> 13 (BB)
    rev_collector = RailwayCollector(known_codes={"AA", "BB"})
    rev_collector.coordinates = {
        11: (77.00, 28.00),
        12: (77.10, 28.00),
        13: (77.01, 28.015),  # heading almost straight back toward 11 (~170 deg deflection)
    }
    rev_collector.adjacency = {11: {}, 12: {}, 13: {}}
    rev_collector.adjacency[11][12] = TrackEdge(10.0, Gauge.BROAD)
    rev_collector.adjacency[12][11] = TrackEdge(10.0, Gauge.BROAD)
    rev_collector.adjacency[12][13] = TrackEdge(9.0, Gauge.BROAD)
    rev_collector.adjacency[13][12] = TrackEdge(9.0, Gauge.BROAD)

    pruned = compress_station_graph_chain_walk(
        rev_collector,
        {"AA": 11, "BB": 13},
        turn_policy=TurnPolicy(max_deflection_deg=45.0),
    )
    assert ("AA", "BB") not in pruned

    # When node 12 is designated as a reversal station root, AA->REV and REV->BB connect
    rev_collector.coordinates[12] = (77.10, 28.00)
    allowed = compress_station_graph_chain_walk(
        rev_collector,
        {"AA": 11, "REV": 12, "BB": 13},
        turn_policy=TurnPolicy(max_deflection_deg=45.0, reversal_stations=frozenset({"REV"})),
    )
    assert ("AA", "REV") in allowed
    assert ("BB", "REV") in allowed

    # Parallel corridor collapse deduplicates same station pairs
    prov = _test_provenance()
    s1 = Section(
        id="section:AA-BB",
        from_code="AA",
        to_code="BB",
        gauge=Gauge.BROAD,
        direction=Direction.BIDIRECTIONAL,
        distance_km=12.0,
        geometry=Geometry(coordinates=[(77.0, 28.0), (77.1, 28.0)]),
        provenance=prov,
    )
    s2 = s1.model_copy(update={"distance_km": 10.0})
    deduped, count = collapse_parallel_corridors([s1, s2])
    assert count == 1
    assert len(deduped) == 1
    assert deduped[0].distance_km == 10.0
