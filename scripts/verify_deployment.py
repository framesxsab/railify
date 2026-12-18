"""Verify live Railify release identity, operational endpoints, and security headers."""

from __future__ import annotations

import argparse
import json

from app.release_verification import verify_deployment, verify_operational_smoke


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--expected-dataset-id", default=None)
    parser.add_argument("--expected-graph-checksum", default=None)
    parser.add_argument("--expected-provenance", default="real_timetable")
    parser.add_argument("--allow-local", action="store_true")
    parser.add_argument("--require-pmtiles", action="store_true")
    parser.add_argument("--verify-metrics-blocked", action="store_true")
    parser.add_argument("--metrics-xff", default=None)
    args = parser.parse_args()

    smoke = verify_operational_smoke(
        args.base_url,
        allow_local=args.allow_local,
        expected_provenance=(
            None if args.expected_provenance == "any" else args.expected_provenance
        ),
        require_pmtiles=args.require_pmtiles,
        verify_metrics_blocked=args.verify_metrics_blocked,
        metrics_headers={"X-Forwarded-For": args.metrics_xff} if args.metrics_xff else None,
    )
    output: dict[str, object] = {"operational_smoke": json.loads(smoke.as_json())}

    if args.expected_dataset_id and args.expected_graph_checksum:
        release = verify_deployment(
            args.base_url,
            expected_dataset_id=args.expected_dataset_id,
            expected_graph_checksum=args.expected_graph_checksum,
            allow_local=args.allow_local,
        )
        output["release_identity"] = json.loads(release.as_json())

    print(json.dumps(output, sort_keys=True))


if __name__ == "__main__":
    main()
