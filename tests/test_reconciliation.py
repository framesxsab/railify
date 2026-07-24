from pathlib import Path

from app.data_contracts import Station, load_bundle
from app.reconciliation import (
    MatchStatus,
    SourceStationRecord,
    StationReconciler,
    normalize_station_name,
)

DEMO_PATH = Path("data/demo/north-central-demo.v1.json")


def source_record(
    *,
    source_record_id: str,
    source_station_code: str,
    source_name: str,
    state_code: str | None = "DL",
) -> SourceStationRecord:
    provenance = load_bundle(DEMO_PATH).dataset.provenance
    return SourceStationRecord(
        source_record_id=source_record_id,
        source_station_code=source_station_code,
        source_name=source_name,
        state_code=state_code,
        provenance=provenance,
    )


def test_exact_source_code_match_preserves_raw_record() -> None:
    bundle = load_bundle(DEMO_PATH)
    raw = source_record(
        source_record_id="osm:node/123",
        source_station_code="ndls",
        source_name="New Delhi Railway Station",
    )

    match = StationReconciler(bundle.stations).reconcile(raw)

    assert raw.source_station_code == "ndls"
    assert match.status is MatchStatus.MATCHED
    assert match.canonical_station_code == "NDLS"
    assert match.confidence == 1.0


def test_name_and_state_match_is_deterministic() -> None:
    bundle = load_bundle(DEMO_PATH)
    raw = source_record(
        source_record_id="source:delhi-main",
        source_station_code="DELHI-MAIN",
        source_name="new-delhi",
    )

    match = StationReconciler(bundle.stations).reconcile(raw)

    assert match.status is MatchStatus.MATCHED
    assert match.canonical_station_code == "NDLS"
    assert match.confidence == 0.98
    assert normalize_station_name("New Delhi!") == "newdelhi"


def test_ambiguous_and_unknown_records_stay_in_review_queue() -> None:
    bundle = load_bundle(DEMO_PATH)
    duplicate_name_station = Station.model_validate(
        {
            **bundle.stations[1].model_dump(mode="json"),
            "id": "station:NDL2",
            "code": "NDL2",
            "name": "New Delhi",
        }
    )
    reconciler = StationReconciler([*bundle.stations, duplicate_name_station])
    report = reconciler.reconcile_all(
        [
            source_record(
                source_record_id="source:ambiguous",
                source_station_code="DELHI",
                source_name="New Delhi",
                state_code=None,
            ),
            source_record(
                source_record_id="source:unknown",
                source_station_code="UNKNOWN",
                source_name="Imaginary Junction",
            ),
        ]
    )

    assert [match.status for match in report.matches] == [
        MatchStatus.REVIEW_REQUIRED,
        MatchStatus.UNMATCHED,
    ]
    assert [match.source_record_id for match in report.review_queue] == [
        "source:ambiguous",
        "source:unknown",
    ]
