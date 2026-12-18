"""Precompute and persist betweenness centrality metrics for a graph snapshot."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.build_pipeline import load_graph_build_declaration, project_path
from app.graph_intelligence import BETWEENNESS_EXACT_LIMIT, GraphIntelligence
from app.graph_snapshots import load_graph_snapshot

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DECLARATION = PROJECT_ROOT / "data" / "manifests" / "north-central-demo.graph.v1.json"


def metrics_sidecar_path(snapshot_path: Path, dataset_id: str) -> Path:
    return snapshot_path.parent / f"{dataset_id}.metrics.v1.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--declaration",
        type=Path,
        default=DEFAULT_DECLARATION,
        help="Path to a versioned graph-build declaration",
    )
    args = parser.parse_args()
    declaration = load_graph_build_declaration(args.declaration)
    snapshot_path = project_path(PROJECT_ROOT, declaration.output_path)
    snapshot = load_graph_snapshot(snapshot_path)
    intelligence = GraphIntelligence(
        snapshot, declaration.coverage_label, declaration.coverage_note
    )
    intelligence.warm_metrics()
    out_path = metrics_sidecar_path(snapshot_path, snapshot.manifest.dataset_id)
    payload = {
        "graph_checksum": snapshot.manifest.graph_checksum,
        "dataset_id": snapshot.manifest.dataset_id,
        "approximate": len(intelligence.nodes) > BETWEENNESS_EXACT_LIMIT,
        "betweenness": intelligence._betweenness or {},
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({len(intelligence.nodes)} stations)")


if __name__ == "__main__":
    main()
