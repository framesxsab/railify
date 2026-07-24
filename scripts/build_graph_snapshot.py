"""Build a checksum-pinned routing graph snapshot from a declared local input."""

from __future__ import annotations

import argparse
from pathlib import Path

from app.build_pipeline import build_declared_graph_snapshot
from app.graph_snapshots import canonical_json

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DECLARATION = PROJECT_ROOT / "data" / "manifests" / "north-central-demo.graph.v1.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--declaration",
        type=Path,
        default=DEFAULT_DECLARATION,
        help="Path to a versioned graph-build declaration",
    )
    args = parser.parse_args()
    result = build_declared_graph_snapshot(PROJECT_ROOT, args.declaration)
    print(canonical_json(result.model_dump(mode="json")))


if __name__ == "__main__":
    main()
