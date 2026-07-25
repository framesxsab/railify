"""Validate and transactionally import a canonical bundle into Railify's database."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from app.data_contracts import load_bundle
from app.graph_snapshots import canonical_json
from app.persistence import create_database_engine, persist_bundle

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BUNDLE = PROJECT_ROOT / "data" / "demo" / "north-central-demo.v1.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    args = parser.parse_args()
    database_url = os.getenv("RAILIFY_DATABASE_URL")
    if not database_url:
        raise SystemExit("RAILIFY_DATABASE_URL is required")

    outcome = persist_bundle(
        create_database_engine(database_url),
        load_bundle(args.bundle),
    )
    print(
        canonical_json(
            {
                "status": outcome.status,
                "content_hash": outcome.content_hash,
                "dataset_id": outcome.report.dataset_id,
                "issue_count": len(outcome.report.issues),
            }
        )
    )
    if outcome.status == "quarantined":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
