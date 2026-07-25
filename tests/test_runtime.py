from pathlib import Path

import pytest

from app.build_pipeline import build_declared_graph_snapshot
from app.graph_snapshots import GraphBuildError, canonical_json, load_graph_snapshot
from app.runtime import load_declared_graph

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DECLARATION_PATH = PROJECT_ROOT / "data" / "manifests" / "north-central-demo.graph.v1.json"


def test_runtime_rebuilds_declared_graph_when_artifact_is_absent(tmp_path: Path) -> None:
    loaded = load_declared_graph(
        PROJECT_ROOT,
        DECLARATION_PATH,
        artifact_path=tmp_path / "missing.graph.json",
    )

    assert loaded.source == "in_memory_rebuild"
    assert loaded.intelligence.metadata()["coverage"]["label"] == "bounded demo corridor"


def test_runtime_rejects_materialized_snapshot_with_stale_input_checksum(tmp_path: Path) -> None:
    artifact_path = tmp_path / "snapshot.graph.json"
    build_declared_graph_snapshot(PROJECT_ROOT, DECLARATION_PATH, output_path=artifact_path)
    snapshot = load_graph_snapshot(artifact_path)
    snapshot.manifest.input_checksum = "0" * 64
    artifact_path.write_text(canonical_json(snapshot.model_dump(mode="json")), encoding="utf-8")

    with pytest.raises(GraphBuildError, match="input checksum"):
        load_declared_graph(PROJECT_ROOT, DECLARATION_PATH, artifact_path=artifact_path)
