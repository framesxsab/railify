"""Materialize a checksum-pinned graph snapshot from the canonical database."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from app.build_pipeline import project_path
from app.graph_snapshots import canonical_json
from app.persistence import create_database_engine, materialize_persisted_graph

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--expected-content-hash", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    database_url = os.getenv("RAILIFY_DATABASE_URL")
    if not database_url:
        raise SystemExit("RAILIFY_DATABASE_URL is required")

    output_path = project_path(PROJECT_ROOT, args.output)
    snapshot = materialize_persisted_graph(
        create_database_engine(database_url),
        dataset_id=args.dataset_id,
        version=args.version,
        expected_content_hash=args.expected_content_hash,
        output_path=output_path,
    )
    print(
        canonical_json(
            {
                "output_path": str(output_path),
                "graph_checksum": snapshot.manifest.graph_checksum,
                "station_count": snapshot.manifest.statistics.station_count,
                "directed_edge_count": snapshot.manifest.statistics.directed_edge_count,
            }
        )
    )


if __name__ == "__main__":
    main()
