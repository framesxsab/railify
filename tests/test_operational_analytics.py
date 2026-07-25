import json
from pathlib import Path

import pytest

from app.data_contracts import load_operational_history
from app.operational_analytics import OperationalAnalytics


def test_history_fixture_is_versioned_and_analytics_are_deterministic() -> None:
    history = load_operational_history(Path("data/demo/north-central-history.v1.json"))
    analytics = OperationalAnalytics(history)

    summary = analytics.summary()

    assert summary["dataset_version"] == "1.0.0"
    assert summary["section_utilisation"] == [
        {
            "section_id": "section:NDLS-CSB",
            "observed_units": 15.0,
            "capacity_units": 20.0,
            "utilisation": 0.75,
        }
    ]
    assert summary["station_density"][0]["station_code"] == "CSB"
    assert summary == analytics.summary()


def test_history_rejects_unknown_trip_reference(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    fixture = json.loads(Path("data/demo/north-central-history.v1.json").read_text())
    fixture["stop_times"][0]["trip_id"] = "trip:missing"
    path.write_text(json.dumps(fixture), encoding="utf-8")

    with pytest.raises(ValueError, match="unknown trip"):
        load_operational_history(path)
