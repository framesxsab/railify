from fastapi.testclient import TestClient

from app.data_contracts import Provenance
from app.graph_intelligence import GraphIntelligence
from app.graph_snapshots import (
    GraphBuildManifest,
    GraphEdge,
    GraphNode,
    GraphSnapshot,
    GraphStatistics,
    graph_checksum,
)
from app.main import app

client = TestClient(app)


def graph_for_edges(edges: list[tuple[str, str, float]]) -> GraphIntelligence:
    provenance = Provenance(
        source_name="test graph",
        source_url="https://example.test/graph",
        license="test",
        retrieved_at="2026-07-25T00:00:00Z",
        confidence="synthetic test graph",
    )
    codes = sorted({code for edge in edges for code in edge[:2]})
    nodes = [
        GraphNode(
            code=code,
            name=f"Station {code}",
            latitude=0.0,
            longitude=float(index),
            state_code="TS",
            zone_code="TZ",
            provenance=provenance,
        )
        for index, code in enumerate(codes)
    ]
    graph_edges = [
        GraphEdge(
            id=f"edge:{from_code}-{to_code}",
            source_section_id=f"section:{from_code}-{to_code}",
            from_code=from_code,
            to_code=to_code,
            distance_km=distance_km,
            gauge="test",
            provenance=provenance,
        )
        for from_code, to_code, distance_km in edges
    ]
    snapshot = GraphSnapshot(
        manifest=GraphBuildManifest(
            dataset_id="test-graph",
            dataset_version="1.0.0",
            input_checksum="0" * 64,
            graph_checksum=graph_checksum(nodes, graph_edges),
            statistics=GraphStatistics(
                station_count=len(nodes),
                directed_edge_count=len(graph_edges),
                weak_component_count=1,
                component_sizes=[len(nodes)],
            ),
            provenance=provenance,
        ),
        nodes=nodes,
        edges=graph_edges,
    )
    return GraphIntelligence(snapshot)


def test_station_search_and_profile_preserve_provenance() -> None:
    search = client.get("/api/stations", params={"q": "delhi"})
    assert search.status_code == 200
    assert search.json()["items"][0]["code"] == "NDLS"

    profile = client.get("/api/stations/NDLS")
    assert profile.status_code == 200
    assert profile.json()["station"]["provenance"]["license"] == "ODbL-1.0"
    assert profile.json()["metrics"]["limitation"].startswith("Metrics describe")


def test_nearby_and_graph_metadata_are_bounded() -> None:
    nearby = client.get(
        "/api/stations/nearby",
        params={"latitude": 28.6419, "longitude": 77.2217, "radius_km": 2},
    )
    assert nearby.status_code == 200
    assert [item["station"]["code"] for item in nearby.json()["items"]] == ["NDLS", "CSB"]

    metadata = client.get("/api/graph")
    assert metadata.status_code == 200
    assert (
        metadata.json()["coverage"]["label"]
        == "Phase 2 dual corridor (NDLS-CNB-PRYJ & SVDK-SINA)"
    )


def test_station_and_nearby_results_have_bounded_offset_pagination() -> None:
    station_page = client.get("/api/stations", params={"q": "", "limit": 1, "offset": 1})
    assert station_page.status_code == 200
    assert station_page.json()["items"][0]["code"] == "ANT"

    station_page = client.get("/api/stations", params={"q": "delhi", "limit": 1, "offset": 0})
    assert station_page.status_code == 200
    assert station_page.json()["items"][0]["code"] == "NDLS"
    assert station_page.json()["next_offset"] is None

    station_page_i = client.get("/api/stations", params={"q": "i", "limit": 1, "offset": 0})
    assert station_page_i.status_code == 200
    assert station_page_i.json()["next_offset"] == 1

    second_station_page = client.get(
        "/api/stations", params={"q": "i", "limit": 1, "offset": 1}
    )
    assert second_station_page.status_code == 200
    assert (
        second_station_page.json()["items"][0]["code"]
        != station_page_i.json()["items"][0]["code"]
    )

    nearby_page = client.get(
        "/api/stations/nearby",
        params={"latitude": 28.6419, "longitude": 77.2217, "radius_km": 2, "limit": 1, "offset": 1},
    )
    assert nearby_page.status_code == 200
    assert nearby_page.json()["items"][0]["station"]["code"] == "CSB"
    assert nearby_page.json()["offset"] == 1
    assert nearby_page.json()["next_offset"] is None


def test_route_is_deterministic_and_invalid_station_is_structured_404() -> None:
    route = client.get("/api/routes", params={"from_code": "NDLS", "to_code": "CSB"})
    assert route.status_code == 200
    assert route.json()["routes"] == [
        {
            "stations": ["NDLS", "CSB"],
            "steps": [
                {
                    "from_code": "NDLS",
                    "to_code": "CSB",
                    "section_id": "section:NDLS-CSB",
                    "distance_km": 1.168,
                    "provenance": {
                        "source_name": "OpenStreetMap India PBF (chain_walk + TurnPolicy)",
                        "source_url": "https://download.geofabrik.de/asia/india.html",
                        "license": "ODbL-1.0",
                        "retrieved_at": "2026-07-01T00:00:00Z",
                        "confidence": (
                            "Curved OSM physical railway geometry extracted via edge-based "
                            "chain walk"
                        ),
                    },
                }
            ],
            "distance_km": 1.168,
            "explanation": (
                "Minimum total declared section distance; ties use stable edge identifiers."
            ),
        }
    ]
    missing = client.get("/api/routes", params={"from_code": "ZZ", "to_code": "CSB"})
    assert missing.status_code == 404
    assert missing.json()["detail"] == "origin or destination station is not in this graph snapshot"


def test_route_queries_defer_betweenness_until_metrics_are_requested() -> None:
    graph = graph_for_edges([("A", "B", 1.0), ("B", "C", 1.0)])

    assert graph._betweenness is None
    assert graph.routes("A", "C", alternatives=1)[0].distance_km == 2.0
    assert graph._betweenness is None

    graph.metrics_for("B")
    assert graph._betweenness is not None


def test_routes_return_three_ordered_loopless_branch_alternatives() -> None:
    graph = graph_for_edges(
        [
            ("A", "X", 1.0),
            ("X", "D", 1.0),
            ("A", "Y", 1.5),
            ("Y", "D", 1.5),
            ("A", "Z", 2.0),
            ("Z", "D", 2.0),
        ]
    )

    routes = graph.routes("A", "D", alternatives=3)

    assert [(route.stations, route.distance_km) for route in routes] == [
        (["A", "X", "D"], 2.0),
        (["A", "Y", "D"], 3.0),
        (["A", "Z", "D"], 4.0),
    ]
    assert all(len(route.stations) == len(set(route.stations)) for route in routes)


def test_weighted_betweenness_and_corridor_importance_are_deterministic() -> None:
    graph = graph_for_edges(
        [
            ("A", "B", 1.0),
            ("B", "C", 1.0),
            ("D", "B", 1.0),
        ]
    )

    metrics = graph.metrics_for("B")

    assert metrics["degree_centrality"] == 0.5
    assert metrics["betweenness_centrality"] == 0.333333
    assert metrics["corridor_importance"] == 0.416667
    assert "weighted directed betweenness" in metrics["formula"]
    assert metrics == graph.metrics_for("B")


def test_station_queries_support_deterministic_offsets() -> None:
    graph = graph_for_edges(
        [
            ("A", "B", 1.0),
            ("B", "C", 1.0),
            ("C", "D", 1.0),
        ]
    )

    assert [
        station.code for station in graph.search_stations("station", limit=2, offset=1)
    ] == ["B", "C"]
    assert [
        station.code for station, _ in graph.nearby_stations(0, 1, 20_000, 2, offset=1)
    ] == ["A", "C"]
