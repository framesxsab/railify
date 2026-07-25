"""Convert pinned OSM topology plus an approved station master to Railify JSON."""

from __future__ import annotations

import argparse
from pathlib import Path

from app.build_pipeline import project_path
from app.graph_snapshots import GraphBuildError
from app.osm_import import import_osm_network, write_import_result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--osm", required=True)
    parser.add_argument("--osm-sha256", required=True)
    parser.add_argument("--station-master", required=True)
    parser.add_argument("--station-master-sha256", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--dataset-name", required=True)
    parser.add_argument("--dataset-version", required=True)
    parser.add_argument("--osm-source-url", required=True)
    parser.add_argument("--station-source-name", required=True)
    parser.add_argument("--station-source-url", required=True)
    parser.add_argument("--station-source-license", required=True)
    parser.add_argument("--retrieved-at", required=True)
    parser.add_argument("--minimum-station-coverage", type=float, default=1.0)
    parser.add_argument("--max-snap-distance-km", type=float, default=0.5)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    root = Path(__file__).parents[1]
    osm_path = project_path(root, args.osm)
    station_master_path = project_path(root, args.station_master)
    output_path = project_path(root, args.output)
    if output_path.exists() and not args.force:
        raise GraphBuildError("output already exists; use --force to replace")
    location_cache = project_path(
        root, f"data/builds/osm-locations-{args.osm_sha256[:12]}.cache"
    )
    result = import_osm_network(
        osm_path,
        station_master_path,
        expected_osm_checksum=args.osm_sha256,
        expected_station_master_checksum=args.station_master_sha256,
        dataset_id=args.dataset_id,
        dataset_name=args.dataset_name,
        dataset_version=args.dataset_version,
        osm_source_url=args.osm_source_url,
        station_source_name=args.station_source_name,
        station_source_url=args.station_source_url,
        station_source_license=args.station_source_license,
        retrieved_at=args.retrieved_at,
        minimum_station_coverage=args.minimum_station_coverage,
        max_snap_distance_km=args.max_snap_distance_km,
        location_storage=f"sparse_file_array,{location_cache}",
    )
    write_import_result(result, output_path)
    print(
        f"stations={result.matched_station_count}/{result.station_master_count} "
        f"sections={len(result.bundle.sections)} "
        f"railway_nodes={result.railway_node_count} "
        f"railway_ways={result.railway_way_count} output={output_path}"
    )


if __name__ == "__main__":
    main()
