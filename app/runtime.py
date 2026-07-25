"""Runtime loading for Railify's declared, reproducible demo graph."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.build_pipeline import load_graph_build_declaration, project_path
from app.data_contracts import load_bundle
from app.graph_intelligence import GraphIntelligence
from app.graph_snapshots import GraphBuildError, build_graph_snapshot, checksum


@dataclass(frozen=True)
class LoadedDeclaredGraph:
    """A graph query service and the way its declared snapshot was obtained."""

    intelligence: GraphIntelligence
    source: Literal["materialized_snapshot", "in_memory_rebuild"]
    artifact_path: Path


def load_declared_graph(
    project_root: Path,
    declaration_path: Path,
    *,
    artifact_path: Path | None = None,
) -> LoadedDeclaredGraph:
    """Load a verified artifact, or deterministically rebuild it in memory.

    The ignored materialised snapshot is an optimisation for image builds, not a
    hidden prerequisite for a clean source checkout. Both paths verify the
    declaration's canonical input checksum before serving data.
    """

    declaration = load_graph_build_declaration(declaration_path)
    input_path = project_path(project_root, declaration.input_path)
    bundle = load_bundle(input_path)
    input_checksum = checksum(bundle.model_dump(mode="json"))
    if input_checksum != declaration.expected_input_checksum:
        raise GraphBuildError("declared input checksum does not match the canonical source bundle")

    destination = artifact_path or project_path(project_root, declaration.output_path)
    if destination.is_file():
        intelligence = GraphIntelligence.from_path(
            destination, declaration.coverage_label, declaration.coverage_note
        )
        if intelligence.snapshot.manifest.input_checksum != input_checksum:
            raise GraphBuildError(
                "materialized graph snapshot input checksum does not match the declared source "
                "bundle"
            )
        return LoadedDeclaredGraph(
            intelligence=intelligence,
            source="materialized_snapshot",
            artifact_path=destination,
        )

    return LoadedDeclaredGraph(
        intelligence=GraphIntelligence(
            build_graph_snapshot(bundle), declaration.coverage_label, declaration.coverage_note
        ),
        source="in_memory_rebuild",
        artifact_path=destination,
    )
