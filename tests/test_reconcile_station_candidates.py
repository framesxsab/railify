import json
from pathlib import Path

from scripts.reconcile_station_candidates import reconcile, write_reconciliation


def test_reconciliation_matches_only_unique_codes_and_never_approves(tmp_path: Path) -> None:
    matches, report = reconcile(
        [
            {"code": "ABC", "name": "Alpha", "osm_type": "node", "osm_id": "1"},
            {"code": "DUP", "name": "One", "osm_type": "node", "osm_id": "2"},
            {"code": "DUP", "name": "Two", "osm_type": "way", "osm_id": "3"},
        ],
        [
            {"station_code": "ABC", "name": "Alpha station", "wikidata_id": "Q1"},
            {"station_code": "DUP", "name": "Duplicate", "wikidata_id": "Q2"},
            {"station_code": "ONLY", "name": "Only", "wikidata_id": "Q3"},
        ],
    )
    assert matches == [
        {
            "station_code": "ABC", "osm_name": "Alpha", "osm_type": "node", "osm_id": "1",
            "wikidata_id": "Q1", "wikidata_name": "Alpha station", "review_status": "needs_review",
        }
    ]
    assert report["approval_status"] == "not_approved"
    assert report["shared_unique_code_count"] == 1
    assert report["wikidata_only_unique_code_count"] == 2

    csv_path = tmp_path / "matches.csv"
    report_path = tmp_path / "report.json"
    write_reconciliation(matches, report, csv_path=csv_path, report_path=report_path)
    assert "needs_review" in csv_path.read_text(encoding="utf-8")
    assert json.loads(report_path.read_text(encoding="utf-8"))["approval_status"] == "not_approved"
