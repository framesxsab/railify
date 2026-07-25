"""Safe execution of declared, reproducible graph-build inputs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.data_contracts import load_bundle
from app.graph_snapshots import (
    GraphBuildError,
    GraphSnapshot,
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
