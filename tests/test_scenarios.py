import pytest

from app.scenarios import ScenarioEngine, ScenarioRequest


@pytest.fixture
def engine() -> ScenarioEngine:
    return ScenarioEngine(
        [{"section_id": "section:NDLS-CSB", "observed_units": 15.0, "capacity_units": 20.0}],
        {"NDLS", "CSB"},
    )


def test_maintenance_scenario_is_immutable_and_reports_deltas(engine: ScenarioEngine) -> None:
    result = engine.run(
        ScenarioRequest.model_validate(
            {
                "name": "Morning block",
                "actions": [
                    {
                        "kind": "maintenance_block",
                        "section_id": "section:NDLS-CSB",
                        "capacity_reduction_fraction": 0.25,
                    }
                ],
            }
        )
    )

    assert result["baseline"]["max_utilisation"] == 0.75
    assert result["estimate"]["max_utilisation"] == 1.0
    assert result["deltas"]["max_utilisation"] == 0.25
    assert "never mutate" in str(result["limitation"])


def test_scenario_rejects_unknown_section_and_unsupported_new_link(engine: ScenarioEngine) -> None:
    with pytest.raises(ValueError, match="not in the declared"):
        engine.run(
            ScenarioRequest.model_validate(
                {
                    "name": "Bad section",
                    "actions": [
                        {
                            "kind": "new_train",
                            "section_id": "section:NDLS-ZZ",
                            "additional_units": 1,
                        }
                    ],
                }
            )
        )
    with pytest.raises(ValueError, match="already exists"):
        engine.run(
            ScenarioRequest.model_validate(
                {
                    "name": "Duplicate link",
                    "actions": [
                        {
                            "kind": "new_link",
                            "from_code": "NDLS",
                            "to_code": "CSB",
                            "distance_km": 1,
                        }
                    ],
                }
            )
        )
