"""Verify live Railify release identity, readiness, and security headers."""

from __future__ import annotations

import argparse

from app.release_verification import verify_deployment


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--expected-dataset-id", required=True)
    parser.add_argument("--expected-graph-checksum", required=True)
    parser.add_argument("--allow-local", action="store_true")
    args = parser.parse_args()
    evidence = verify_deployment(
        args.base_url,
        expected_dataset_id=args.expected_dataset_id,
        expected_graph_checksum=args.expected_graph_checksum,
        allow_local=args.allow_local,
    )
    print(evidence.as_json())


if __name__ == "__main__":
    main()
