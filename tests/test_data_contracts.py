from pathlib import Path

from app.data_contracts import ImportRegistry, Severity, load_bundle, validate_bundle

DEMO_PATH = Path("data/demo/north-central-demo.v1.json")


def test_demo_bundle_is_valid_and_idempotent() -> None:
    bundle = load_bundle(DEMO_PATH)
    registry = ImportRegistry()

    first = registry.import_bundle(bundle)
    second = registry.import_bundle(bundle)

    assert first.status == "imported"
    assert second.status == "already_imported"
    assert first.content_hash == second.content_hash
    assert first.report.is_valid


def test_unknown_section_endpoint_is_quarantined() -> None:
    bundle = load_bundle(DEMO_PATH)
    invalid_section = bundle.sections[0].model_copy(
        update={"to_code": "MISS", "id": "section:NDLS-MISS"}
    )
    invalid_bundle = bundle.model_copy(update={"sections": [invalid_section, *bundle.sections[1:]]})

    outcome = ImportRegistry().import_bundle(invalid_bundle)

    assert outcome.status == "quarantined"
    assert not outcome.report.is_valid
    assert outcome.report.issues[0].severity is Severity.ERROR
    assert outcome.report.issues[0].code == "unknown_section_endpoint"


def test_duplicate_station_code_is_reported() -> None:
    bundle = load_bundle(DEMO_PATH)
    duplicate_bundle = bundle.model_copy(
        update={"stations": [*bundle.stations, bundle.stations[0]]}
    )

    report = validate_bundle(duplicate_bundle)

    assert not report.is_valid
    assert {issue.code for issue in report.issues} == {"duplicate_station_code"}
