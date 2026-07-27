import json
from pathlib import Path

from scripts.fetch_wikidata_station_candidates import (
    candidate_checksum,
    parse_candidates,
    write_candidates,
)


def test_wikidata_candidates_are_sorted_and_unapproved() -> None:
    candidates = parse_candidates(
        {
            "results": {
                "bindings": [
                    {
                        "item": {"value": "http://www.wikidata.org/entity/Q2"},
                        "itemLabel": {"value": "Beta"},
                        "code": {"value": "bta"},
                        "coord": {"value": "Point(77.2 28.6)"},
                    },
                    {
                        "item": {"value": "http://www.wikidata.org/entity/Q1"},
                        "code": {"value": "ALP"},
                    },
                ]
            }
        }
    )

    assert candidates == [
        {
            "station_code": "ALP",
            "name": "",
            "wikidata_id": "Q1",
            "longitude": "",
            "latitude": "",
            "review_status": "needs_review",
        },
        {
            "station_code": "BTA",
            "name": "Beta",
            "wikidata_id": "Q2",
            "longitude": "77.2",
            "latitude": "28.6",
            "review_status": "needs_review",
        },
    ]
    assert len(candidate_checksum(candidates)) == 64


def test_wikidata_candidate_report_never_approves_rows(tmp_path: Path) -> None:
    candidates = [
        {
            "station_code": "ONE",
            "name": "One",
            "wikidata_id": "Q1",
            "longitude": "77.2",
            "latitude": "28.6",
            "review_status": "needs_review",
        },
        {
            "station_code": "ONE",
            "name": "Two",
            "wikidata_id": "Q2",
            "longitude": "",
            "latitude": "",
            "review_status": "needs_review",
        },
    ]
    csv_path = tmp_path / "candidates.csv"
    report_path = tmp_path / "report.json"

    write_candidates(
        candidates,
        csv_path=csv_path,
        report_path=report_path,
        retrieved_at="2026-07-27T00:00:00+00:00",
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert csv_path.read_text(encoding="utf-8").count("needs_review") == 2
    assert report["approval_status"] == "not_approved"
    assert report["duplicate_codes"] == ["ONE"]
    assert report["missing_coordinate_count"] == 1
