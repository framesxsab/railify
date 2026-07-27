"""Compare OSM and Wikidata station candidates without approving identities."""

from __future__ import annotations

import argparse
import csv
import hashlib
from collections import Counter
from pathlib import Path

from app.build_pipeline import project_path
from app.graph_snapshots import GraphBuildError, canonical_json


def read_candidates(path: Path, code_field: str) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or code_field not in reader.fieldnames:
            raise GraphBuildError(f"{path} must contain a {code_field!r} column")
        return [
            {key: value.strip() for key, value in row.items() if key is not None}
            for row in reader
            if row.get(code_field, "").strip()
        ]


def unique_by_code(rows: list[dict[str, str]], code_field: str) -> dict[str, dict[str, str]]:
    counts = Counter(row[code_field].upper() for row in rows)
    return {
        row[code_field].upper(): row
        for row in rows
        if counts[row[code_field].upper()] == 1
    }


def reconcile(
    osm_rows: list[dict[str, str]], wikidata_rows: list[dict[str, str]]
) -> tuple[list[dict[str, str]], dict[str, object]]:
    osm_unique = unique_by_code(osm_rows, "code")
    wikidata_unique = unique_by_code(wikidata_rows, "station_code")
    matched_codes = sorted(set(osm_unique) & set(wikidata_unique))
    matches = [
        {
            "station_code": code,
            "osm_name": osm_unique[code].get("name", ""),
            "osm_type": osm_unique[code].get("osm_type", ""),
            "osm_id": osm_unique[code].get("osm_id", ""),
            "wikidata_id": wikidata_unique[code].get("wikidata_id", ""),
            "wikidata_name": wikidata_unique[code].get("name", ""),
            "review_status": "needs_review",
        }
        for code in matched_codes
    ]
    report = {
        "approval_status": "not_approved",
        "limitation": (
            "A shared code is a review lead only. This reconciliation does not approve "
            "station identity, state, zone, licence, currency, topology, or operations."
        ),
        "osm_coded_candidate_count": len(osm_rows),
        "wikidata_coded_candidate_count": len(wikidata_rows),
        "osm_unique_code_count": len(osm_unique),
        "wikidata_unique_code_count": len(wikidata_unique),
        "shared_unique_code_count": len(matches),
        "osm_only_unique_code_count": len(set(osm_unique) - set(wikidata_unique)),
        "wikidata_only_unique_code_count": len(set(wikidata_unique) - set(osm_unique)),
        "shared_candidate_checksum": hashlib.sha256(canonical_json(matches).encode()).hexdigest(),
    }
    return matches, report


def write_reconciliation(
    matches: list[dict[str, str]], report: dict[str, object], *, csv_path: Path, report_path: Path
) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "station_code", "osm_name", "osm_type", "osm_id", "wikidata_id", "wikidata_name",
        "review_status",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(matches)
    report_path.write_text(canonical_json(report) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--osm-candidates", required=True)
    parser.add_argument("--wikidata-candidates", required=True)
    parser.add_argument("--output-csv", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).parents[1]
    osm_path = project_path(root, args.osm_candidates)
    wikidata_path = project_path(root, args.wikidata_candidates)
    csv_path = project_path(root, args.output_csv)
    report_path = project_path(root, args.report)
    if csv_path == report_path:
        raise GraphBuildError("reconciliation CSV and report paths must differ")
    if not args.force and (csv_path.exists() or report_path.exists()):
        raise GraphBuildError("reconciliation output exists; use --force to replace")
    matches, report = reconcile(
        read_candidates(osm_path, "code"), read_candidates(wikidata_path, "station_code")
    )
    write_reconciliation(matches, report, csv_path=csv_path, report_path=report_path)
    print(
        f"shared_unique_codes={report['shared_unique_code_count']} "
        f"checksum={report['shared_candidate_checksum']} csv={csv_path} report={report_path}"
    )


if __name__ == "__main__":
    main()
