from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.data_contracts import ImportBundle, bundle_content_hash, load_bundle
from app.persistence import (
    DatasetVersionRow,
    ImportRunRow,
    PersistenceError,
    SectionRow,
    StationRow,
    create_database_engine,
    load_persisted_bundle,
    materialize_persisted_graph,
    persist_bundle,
)


@pytest.fixture
def migrated_engine(tmp_path: Path) -> Engine:
    database_path = (tmp_path / "railify.sqlite").resolve()
    database_url = f"sqlite+pysqlite:///{database_path.as_posix()}"
    config = Config(str(Path("alembic.ini").resolve()))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")
    command.check(config)
    return create_database_engine(database_url)


def test_migration_creates_canonical_network_schema(migrated_engine: Engine) -> None:
    inspector = inspect(migrated_engine)

    assert set(inspector.get_table_names()) == {
        "alembic_version",
        "crowd_sightings",
        "datasets",
        "dataset_versions",
        "import_runs",
        "national_build_reports",
        "national_station_metrics",
        "run_events",
        "section_live_state",
        "sections",
        "station_board_sweeps",
        "stations",
        "sweeper_leases",
        "train_route_legs",
        "train_run_instances",
        "train_template_stops",
        "train_templates",
    }


def test_import_is_idempotent_and_round_trips_canonical_bundle(
    migrated_engine: Engine,
) -> None:
    bundle = load_bundle(Path("data/demo/north-central-demo.v1.json"))

    first = persist_bundle(migrated_engine, bundle)
    second = persist_bundle(migrated_engine, bundle)
    loaded = load_persisted_bundle(
        migrated_engine,
        dataset_id=bundle.dataset.dataset.id,
        version=bundle.dataset.version,
    )

    assert first.status == "imported"
    assert second.status == "already_imported"
    assert first.content_hash == bundle_content_hash(bundle)
    assert loaded.model_dump(mode="json") == bundle.model_dump(mode="json")
    with Session(migrated_engine) as session:
        assert session.scalar(select(StationRow).limit(1)).location.startswith(
            "SRID=4326;POINT"
        )
        assert session.scalar(select(SectionRow).limit(1)).geometry.startswith(
            "SRID=4326;LINESTRING"
        )


def test_dataset_version_is_immutable(migrated_engine: Engine) -> None:
    bundle = load_bundle(Path("data/demo/north-central-demo.v1.json"))
    persist_bundle(migrated_engine, bundle)
    changed_station = bundle.stations[0].model_copy(update={"name": "Changed"})
    changed = bundle.model_copy(
        update={"stations": [changed_station, *bundle.stations[1:]]}
    )

    with pytest.raises(PersistenceError, match="different content"):
        persist_bundle(migrated_engine, changed)


def test_idempotency_fails_closed_when_import_evidence_is_orphaned(
    migrated_engine: Engine,
) -> None:
    bundle = load_bundle(Path("data/demo/north-central-demo.v1.json"))
    persist_bundle(migrated_engine, bundle)
    with Session(migrated_engine) as session, session.begin():
        session.execute(delete(DatasetVersionRow))

    with pytest.raises(PersistenceError, match="evidence does not match"):
        persist_bundle(migrated_engine, bundle)


def test_invalid_bundle_is_quarantined_without_network_rows(
    migrated_engine: Engine,
) -> None:
    bundle = load_bundle(Path("data/demo/north-central-demo.v1.json"))
    invalid = ImportBundle(
        dataset=bundle.dataset,
        stations=[bundle.stations[0], bundle.stations[0]],
        sections=bundle.sections,
    )

    outcome = persist_bundle(migrated_engine, invalid)

    assert outcome.status == "quarantined"
    with Session(migrated_engine) as session:
        assert session.scalars(select(StationRow)).all() == []
        run = session.get(ImportRunRow, outcome.content_hash)
        assert run is not None
        assert run.status == "quarantined"
        assert "duplicate_station_code" in run.issues_json


def test_graph_materialization_requires_pinned_persisted_content(
    migrated_engine: Engine,
    tmp_path: Path,
) -> None:
    bundle = load_bundle(Path("data/demo/north-central-demo.v1.json"))
    outcome = persist_bundle(migrated_engine, bundle)
    output = tmp_path / "graph.json"

    snapshot = materialize_persisted_graph(
        migrated_engine,
        dataset_id=bundle.dataset.dataset.id,
        version=bundle.dataset.version,
        expected_content_hash=outcome.content_hash,
        output_path=output,
    )

    assert output.exists()
    assert snapshot.manifest.statistics.station_count == len(bundle.stations)
    with pytest.raises(PersistenceError, match="pinned import hash"):
        materialize_persisted_graph(
            migrated_engine,
            dataset_id=bundle.dataset.dataset.id,
            version=bundle.dataset.version,
            expected_content_hash="0" * 64,
            output_path=output,
        )
