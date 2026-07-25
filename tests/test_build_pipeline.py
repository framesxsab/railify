import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.build_pipeline import (
    GraphBuildDeclaration,
    build_declared_graph_snapshot,
    project_path,
)
from app.graph_snapshots import GraphBuildError, load_graph_snapshot

PROJECT_ROOT = Path(__file__).parents[1]
DECLARATION = PROJECT_ROOT / "data" / "manifests" / "north-central-demo.graph.v1.json"


def test_declared_graph_build_is_reproducible(tmp_path: Path) -> None:
    first_output = tmp_path / "first.json"
    second_output = tmp_path / "second.json"

    first = build_declared_graph_snapshot(PROJECT_ROOT, DECLARATION, output_path=first_output)
    second = build_declared_graph_snapshot(PROJECT_ROOT, DECLARATION, output_path=second_output)

    assert first.input_checksum == second.input_checksum
    assert first.graph_checksum == second.graph_checksum
    assert first.station_count == 2
    assert first.directed_edge_count == 2
    assert load_graph_snapshot(first_output).manifest.graph_checksum == first.graph_checksum


def test_declared_build_rejects_source_checksum_drift(tmp_path: Path) -> None:
    payload = json.loads(DECLARATION.read_text(encoding="utf-8"))
    payload["expected_input_checksum"] = "0" * 64
    declaration = tmp_path / "drifted-declaration.json"
    declaration.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(GraphBuildError, match="checksum"):
        build_declared_graph_snapshot(PROJECT_ROOT, declaration, output_path=tmp_path / "out.json")


def test_declared_paths_cannot_escape_the_project_root(tmp_path: Path) -> None:
    with pytest.raises(GraphBuildError, match="inside the project root"):
        project_path(tmp_path, "../outside.json")


def test_operational_graph_declaration_requires_approval_reference() -> None:
    payload = json.loads(DECLARATION.read_text(encoding="utf-8"))
    payload["use_scope"] = "operational"
    payload["approval_reference"] = None

    with pytest.raises(ValidationError, match="approval_reference"):
        GraphBuildDeclaration.model_validate(payload)
