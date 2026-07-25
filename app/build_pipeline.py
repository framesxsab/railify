"""Safe execution of declared, reproducible graph-build inputs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.data_contracts import load_bundle, validate_bundle
from app.graph_snapshots import (
    GraphBuildError,
    GraphSnapshot,
    build_graph_snapshot,
    checksum,
    write_graph_snapshot,
)


class GraphBuildDeclaration(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    input_path: str = Field(min_length=1)
    expected_input_checksum: str = Field(pattern=r"^[a-f0-9]{64}$")
    output_path: str = Field(min_length=1)
    coverage_label: str = Field(min_length=1)
    coverage_note: str = Field(min_length=1)
    use_scope: Literal["demo", "pilot", "operational"] = "demo"
    approval_reference: str | None = None

    @model_validator(mode="after")
    def operational_scope_requires_approval(self) -> GraphBuildDeclaration:
        if self.use_scope == "operational" and not self.approval_reference:
            raise ValueError("operational graph declarations require approval_reference")
        return self


class DeclaredGraphBuildResult(BaseModel):
    declaration_id: str
    input_path: str
    output_path: str
    input_checksum: str
    graph_checksum: str
    station_count: int
    directed_edge_count: int


def load_graph_build_declaration(path: Path) -> GraphBuildDeclaration:
    return GraphBuildDeclaration.model_validate(json.loads(path.read_text(encoding="utf-8")))


def project_path(project_root: Path, declared_path: str) -> Path:
    root = project_root.resolve()
    candidate = (root / declared_path).resolve()
    if not candidate.is_relative_to(root):
        raise GraphBuildError("declared build path must stay inside the project root")
    return candidate


def build_declared_graph_snapshot(
    project_root: Path,
    declaration_path: Path,
    *,
    output_path: Path | None = None,
) -> DeclaredGraphBuildResult:
    declaration = load_graph_build_declaration(declaration_path)
    input_path = project_path(project_root, declaration.input_path)
    bundle = load_bundle(input_path)
    actual_input_checksum = checksum(bundle.model_dump(mode="json"))
    if actual_input_checksum != declaration.expected_input_checksum:
        raise GraphBuildError(
            "declared input checksum does not match the canonical source bundle"
        )

    destination = output_path or project_path(project_root, declaration.output_path)
    snapshot: GraphSnapshot = write_graph_snapshot(bundle, destination)
    statistics = snapshot.manifest.statistics
    return DeclaredGraphBuildResult(
        declaration_id=declaration.id,
        input_path=str(input_path),
        output_path=str(destination),
        input_checksum=actual_input_checksum,
        graph_checksum=snapshot.manifest.graph_checksum,
        station_count=statistics.station_count,
        directed_edge_count=statistics.directed_edge_count,
    )


def prepare_graph_release(
    project_root: Path,
    *,
    declaration_id: str,
    input_path: str,
    output_path: str,
    declaration_path: str,
    coverage_label: str,
    coverage_note: str,
    use_scope: Literal["demo", "pilot", "operational"],
    approval_reference: str | None = None,
    overwrite: bool = False,
) -> DeclaredGraphBuildResult:
    source = project_path(project_root, input_path)
    destination = project_path(project_root, output_path)
    manifest = project_path(project_root, declaration_path)
    if len({source, destination, manifest}) != 3:
        raise GraphBuildError("input, output, and declaration paths must be distinct")
    if not overwrite and (destination.exists() or manifest.exists()):
        raise GraphBuildError("output or declaration already exists; use --force to replace")

    bundle = load_bundle(source)
    if use_scope == "operational" and bundle.dataset.synthetic:
        raise GraphBuildError("operational graph releases cannot use a synthetic dataset")
    report = validate_bundle(bundle)
    if use_scope == "operational" and report.issues:
        issue_codes = ", ".join(issue.code for issue in report.issues)
        raise GraphBuildError(
            f"operational graph releases require zero validation issues: {issue_codes}"
        )
    snapshot = build_graph_snapshot(bundle)
    declaration = GraphBuildDeclaration(
        id=declaration_id,
        input_path=input_path,
        expected_input_checksum=snapshot.manifest.input_checksum,
        output_path=output_path,
        coverage_label=coverage_label,
        coverage_note=coverage_note,
        use_scope=use_scope,
        approval_reference=approval_reference,
    )

    write_graph_snapshot(bundle, destination)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(declaration.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return DeclaredGraphBuildResult(
        declaration_id=declaration.id,
        input_path=str(source),
        output_path=str(destination),
        input_checksum=snapshot.manifest.input_checksum,
        graph_checksum=snapshot.manifest.graph_checksum,
        station_count=snapshot.manifest.statistics.station_count,
        directed_edge_count=snapshot.manifest.statistics.directed_edge_count,
    )
