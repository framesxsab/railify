"""Extract a checksum-pinned OSM station review queue; never approves identities."""

from __future__ import annotations

import argparse
from pathlib import Path

from app.build_pipeline import project_path
from app.graph_snapshots import GraphBuildError
from app.osm_import import extract_station_candidates, write_station_candidate_review


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--osm", required=True)
    parser.add_argument("--osm-sha256", required=True)
    parser.add_argument("--output-csv", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument(
        "--location-storage",
        default="sparse_file_array",
        help="pyosmium location storage (use flex_mem for faster one-off extraction)",
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    root = Path(__file__).parents[1]
    osm_path = project_path(root, args.osm)
    csv_path = project_path(root, args.output_csv)
    report_path = project_path(root, args.report)
    if csv_path == report_path:
        raise GraphBuildError("candidate CSV and report paths must differ")
    if not args.force and (csv_path.exists() or report_path.exists()):
        raise GraphBuildError("candidate output exists; use --force to replace")
    location_storage = args.location_storage
    if location_storage == "sparse_file_array":
        location_cache = project_path(
            root,
            f"data/builds/osm-candidate-locations-{args.osm_sha256[:12]}.cache",
        )
        location_storage = f"sparse_file_array,{location_cache}"
    result = extract_station_candidates(
        osm_path,
        expected_osm_checksum=args.osm_sha256,
        location_storage=location_storage,
    )
    write_station_candidate_review(
        result,
        csv_path=csv_path,
        report_path=report_path,
    )
    print(
        f"candidates={len(result.candidates)} coded={result.coded_candidate_count} "
        f"missing_code={result.missing_code_count} "
        f"duplicate_codes={len(result.duplicate_codes)} "
        f"candidate_checksum={result.candidate_checksum} "
        f"csv={csv_path} report={report_path}"
    )


if __name__ == "__main__":
    main()
