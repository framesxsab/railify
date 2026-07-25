import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.build_pipeline import (
    GraphBuildDeclaration,
    build_declared_graph_snapshot,
    prepare_graph_release,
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


def write_bundle(tmp_path: Path, *, synthetic: bool) -> str:
    payload = json.loads(
        (PROJECT_ROOT / "data" / "demo" / "north-central-demo.v1.json").read_text(
            encoding="utf-8"
        )
    )
    payload["dataset"]["synthetic"] = synthetic
    source = tmp_path / "data" / "approved-network.json"
    source.parent.mkdir()
    source.write_text(json.dumps(payload), encoding="utf-8")
    return "data/approved-network.json"


def test_prepare_graph_release_writes_reproducible_pilot_artifacts(
    tmp_path: Path,
) -> None:
    source = write_bundle(tmp_path, synthetic=True)

    result = prepare_graph_release(
        tmp_path,
        declaration_id="approved-network-v1",
        input_path=source,
        output_path="data/builds/approved-network.graph.json",
        declaration_path="data/manifests/approved-network.json",
        coverage_label="review fixture",
        coverage_note="Bounded test coverage.",
        use_scope="pilot",
    )

    declaration = GraphBuildDeclaration.model_validate_json(
        (tmp_path / "data" / "manifests" / "approved-network.json").read_text(
            encoding="utf-8"
        )
    )
    snapshot = load_graph_snapshot(
        tmp_path / "data" / "builds" / "approved-network.graph.json"
    )
    assert declaration.expected_input_checksum == result.input_checksum
    assert snapshot.manifest.graph_checksum == result.graph_checksum
    with pytest.raises(GraphBuildError, match="already exists"):
        prepare_graph_release(
            tmp_path,
            declaration_id="approved-network-v1",
            input_path=source,
            output_path="data/builds/approved-network.graph.json",
            declaration_path="data/manifests/approved-network.json",
            coverage_label="review fixture",
            coverage_note="Bounded test coverage.",
            use_scope="pilot",
        )


def test_prepare_graph_release_rejects_synthetic_operational_input(
    tmp_path: Path,
) -> None:
    source = write_bundle(tmp_path, synthetic=True)

    with pytest.raises(GraphBuildError, match="cannot use a synthetic dataset"):
        prepare_graph_release(
            tmp_path,
            declaration_id="approved-network-v1",
            input_path=source,
            output_path="data/builds/approved-network.graph.json",
            declaration_path="data/manifests/approved-network.json",
            coverage_label="operational network",
            coverage_note="Approved operational coverage.",
            use_scope="operational",
            approval_reference="IR-DATA-APPROVAL-1",
        )


def test_prepare_graph_release_requires_operational_approval(
    tmp_path: Path,
) -> None:
    source = write_bundle(tmp_path, synthetic=False)

    with pytest.raises(ValidationError, match="approval_reference"):
        prepare_graph_release(
            tmp_path,
            declaration_id="approved-network-v1",
            input_path=source,
            output_path="data/builds/approved-network.graph.json",
            declaration_path="data/manifests/approved-network.json",
            coverage_label="operational network",
            coverage_note="Approved operational coverage.",
            use_scope="operational",
        )


def test_prepare_graph_release_rejects_operational_validation_warnings(
    tmp_path: Path,
) -> None:
    source = write_bundle(tmp_path, synthetic=False)
    source_path = tmp_path / source
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    payload["sections"][0]["gauge"] = "unknown"
    source_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(GraphBuildError, match="unknown_section_gauge"):
        prepare_graph_release(
            tmp_path,
            declaration_id="approved-network-v1",
            input_path=source,
            output_path="data/builds/approved-network.graph.json",
            declaration_path="data/manifests/approved-network.json",
            coverage_label="operational network",
            coverage_note="Approved operational coverage.",
            use_scope="operational",
            approval_reference="IR-DATA-APPROVAL-1",
        )
