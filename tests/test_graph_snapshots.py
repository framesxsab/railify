import json
from pathlib import Path

import pytest

from app.data_contracts import Geometry, Station, load_bundle
from app.graph_snapshots import (
    GraphBuildError,
    build_graph_snapshot,
    load_graph_snapshot,
    write_graph_snapshot,
)

DEMO_PATH = Path("data/demo/north-central-demo.v1.json")


def test_snapshot_is_reproducible_and_materializes_bidirectional_edges() -> None:
    bundle = load_bundle(DEMO_PATH)

    first = build_graph_snapshot(bundle)
    second = build_graph_snapshot(bundle)

    assert first == second
    assert first.manifest.statistics.station_count == 2
    assert first.manifest.statistics.directed_edge_count == 2
    assert first.manifest.statistics.component_sizes == [2]
    assert [(edge.from_code, edge.to_code) for edge in first.edges] == [
        ("NDLS", "CSB"),
        ("CSB", "NDLS"),
    ]
    assert first.nodes[0].provenance.source_url
    assert first.edges[0].provenance.license == "ODbL-1.0"


def test_snapshot_rejects_bad_geometry_and_allows_disconnected_topology() -> None:
    bundle = load_bundle(DEMO_PATH)
    bad_geometry = Geometry(coordinates=[(0.0, 0.0), *bundle.sections[0].geometry.coordinates[1:]])
    bad_section = bundle.sections[0].model_copy(update={"geometry": bad_geometry})

    with pytest.raises(GraphBuildError, match="does not begin near"):
        build_graph_snapshot(bundle.model_copy(update={"sections": [bad_section]}))

    disconnected_station = Station.model_validate(
        {
            **bundle.stations[0].model_dump(mode="json"),
            "id": "station:TEST",
            "code": "TEST",
            "name": "Test Junction",
            "latitude": 25.0,
            "longitude": 80.0,
        }
    )
    disconnected_bundle = bundle.model_copy(
        update={"stations": [*bundle.stations, disconnected_station]}
    )

    snapshot = build_graph_snapshot(disconnected_bundle)
    assert snapshot.manifest.statistics.weak_component_count == 2
    assert snapshot.manifest.statistics.component_sizes == [2, 1]
    assert snapshot.manifest.statistics.largest_component_size == 2
    assert snapshot.manifest.statistics.isolated_station_count == 1
    assert snapshot.manifest.statistics.component_policy == "multi_component_allowed"


def test_snapshot_file_checksum_detects_artifact_changes(tmp_path: Path) -> None:
    destination = tmp_path / "snapshot.json"
    write_graph_snapshot(load_bundle(DEMO_PATH), destination)

    assert load_graph_snapshot(destination).manifest.dataset_id == "railify-new-delhi-demo"

    payload = json.loads(destination.read_text(encoding="utf-8"))
    payload["edges"][0]["distance_km"] = 999
    destination.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(GraphBuildError, match="checksum"):
        load_graph_snapshot(destination)
