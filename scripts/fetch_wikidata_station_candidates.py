"""Export unapproved Indian Railways station-code candidates from Wikidata."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.build_pipeline import project_path
from app.graph_snapshots import GraphBuildError, canonical_json

QUERY_ENDPOINT = "https://query.wikidata.org/sparql"
QUERY = """
SELECT ?item ?itemLabel ?code ?coord WHERE {
  ?item wdt:P5696 ?code.
  OPTIONAL { ?item wdt:P625 ?coord. }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}
"""
WKT_POINT = re.compile(r"^Point\((?P<longitude>[^ ]+) (?P<latitude>[^ ]+)\)$")


def source_url() -> str:
    return f"{QUERY_ENDPOINT}?{urlencode({'format': 'json', 'query': QUERY})}"


def parse_candidates(payload: dict[str, object]) -> list[dict[str, str]]:
    results = payload.get("results")
    if not isinstance(results, dict) or not isinstance(results.get("bindings"), list):
        raise GraphBuildError("Wikidata response does not contain result bindings")
    candidates: list[dict[str, str]] = []
    for binding in results["bindings"]:
        if not isinstance(binding, dict):
            raise GraphBuildError("Wikidata response contains an invalid binding")
        item = binding.get("item")
        code = binding.get("code")
        if not isinstance(item, dict) or not isinstance(code, dict):
            raise GraphBuildError("Wikidata station candidate is missing item or code")
        item_url = str(item.get("value", ""))
        station_code = str(code.get("value", "")).strip().upper()
        if not item_url.startswith("http://www.wikidata.org/entity/") or not station_code:
            raise GraphBuildError("Wikidata station candidate has invalid identity")
        label = binding.get("itemLabel")
        coordinate = binding.get("coord")
        longitude = ""
        latitude = ""
        if isinstance(coordinate, dict):
            match = WKT_POINT.match(str(coordinate.get("value", "")))
            if match is not None:
                longitude = match.group("longitude")
                latitude = match.group("latitude")
        candidates.append(
            {
                "station_code": station_code,
                "name": str(label.get("value", "")).strip() if isinstance(label, dict) else "",
                "wikidata_id": item_url.rsplit("/", maxsplit=1)[-1],
                "longitude": longitude,
                "latitude": latitude,
                "review_status": "needs_review",
            }
        )
    return sorted(candidates, key=lambda row: (row["station_code"], row["wikidata_id"]))


def candidate_checksum(candidates: list[dict[str, str]]) -> str:
    return hashlib.sha256(canonical_json(candidates).encode()).hexdigest()


def duplicate_codes(candidates: list[dict[str, str]]) -> list[str]:
    return sorted(
        code
        for code, count in Counter(candidate["station_code"] for candidate in candidates).items()
        if count > 1
    )


def write_candidates(
    candidates: list[dict[str, str]],
    *,
    csv_path: Path,
    report_path: Path,
    retrieved_at: str,
) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(candidates[0]) if candidates else [
            "station_code", "name", "wikidata_id", "longitude", "latitude", "review_status"
        ])
        writer.writeheader()
        writer.writerows(candidates)
    report = {
        "source_name": "Wikidata Indian Railways station code (P5696)",
        "source_url": source_url(),
        "license": "CC0-1.0",
        "retrieved_at": retrieved_at,
        "approval_status": "not_approved",
        "candidate_count": len(candidates),
        "missing_name_count": sum(not candidate["name"] for candidate in candidates),
        "missing_coordinate_count": sum(
            not candidate["longitude"] or not candidate["latitude"] for candidate in candidates
        ),
        "duplicate_codes": duplicate_codes(candidates),
        "candidate_checksum": candidate_checksum(candidates),
    }
    report_path.write_text(canonical_json(report) + "\n", encoding="utf-8")


def fetch_payload() -> dict[str, object]:
    request = Request(
        source_url(),
        headers={"Accept": "application/sparql-results+json", "User-Agent": "Railify/0.1"},
    )
    with urlopen(request, timeout=120) as response:  # noqa: S310 - fixed public endpoint.
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise GraphBuildError("Wikidata response must be a JSON object")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-csv", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--retrieved-at", default=datetime.now(UTC).isoformat())
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).parents[1]
    csv_path = project_path(root, args.output_csv)
    report_path = project_path(root, args.report)
    if csv_path == report_path:
        raise GraphBuildError("candidate CSV and report paths must differ")
    if not args.force and (csv_path.exists() or report_path.exists()):
        raise GraphBuildError("candidate output exists; use --force to replace")
    candidates = parse_candidates(fetch_payload())
    write_candidates(
        candidates,
        csv_path=csv_path,
        report_path=report_path,
        retrieved_at=args.retrieved_at,
    )
    print(
        f"candidates={len(candidates)} duplicate_codes={len(duplicate_codes(candidates))} "
        f"candidate_checksum={candidate_checksum(candidates)} csv={csv_path} report={report_path}"
    )


if __name__ == "__main__":
    main()
