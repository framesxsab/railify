"""Transactional persistence for canonical, versioned railway network bundles."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.types import UserDefinedType

from app.data_contracts import (
    DataClassification,
    Dataset,
    DatasetVersion,
    Direction,
    Gauge,
    Geometry,
    ImportBundle,
    ImportOutcome,
    Provenance,
    Section,
    State,
    Station,
    Zone,
    bundle_content_hash,
    validate_bundle,
)
from app.graph_snapshots import GraphSnapshot, write_graph_snapshot


class PersistenceError(RuntimeError):
    """Raised when a database import would violate an immutable data contract."""


class SpatialWKT(UserDefinedType[str]):
    """PostGIS geometry in PostgreSQL and plain WKT text in SQLite tests."""

    cache_ok = True
    geometry_type = "GEOMETRY"

    def get_col_spec(self, **_: object) -> str:
        return f"geometry({self.geometry_type},4326)"

    @property
    def python_type(self) -> type[str]:
        return str


class PointWKT(SpatialWKT):
    geometry_type = "POINT"


class LineStringWKT(SpatialWKT):
    geometry_type = "LINESTRING"


@compiles(SpatialWKT, "sqlite")
def compile_spatial_wkt_for_sqlite(
    _: SpatialWKT,
    __: object,
    **___: object,
) -> str:
    return "TEXT"


class Base(DeclarativeBase):
    pass


class DatasetRow(Base):
    __tablename__ = "datasets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)


class DatasetVersionRow(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "version", name="uq_dataset_versions_identity"),
    )

    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        ForeignKey("datasets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    classification: Mapped[str] = mapped_column(String(32), nullable=False)
    synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    source_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    license: Mapped[str] = mapped_column(String(128), nullable=False)
    retrieved_at: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)


class ImportRunRow(Base):
    __tablename__ = "import_runs"

    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    issues_json: Mapped[str] = mapped_column(Text, nullable=False)


class StationRow(Base):
    __tablename__ = "stations"

    dataset_version_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    code: Mapped[str] = mapped_column(String(8), primary_key=True)
    station_id: Mapped[str] = mapped_column(String(32), nullable=False)
    ordinal: Mapped[int] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    state_code: Mapped[str] = mapped_column(String(3), nullable=False)
    state_name: Mapped[str] = mapped_column(String(255), nullable=False)
    zone_code: Mapped[str] = mapped_column(String(6), nullable=False)
    zone_name: Mapped[str] = mapped_column(String(255), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    location: Mapped[str] = mapped_column(PointWKT(), nullable=False)
    source_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    license: Mapped[str] = mapped_column(String(128), nullable=False)
    retrieved_at: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)


class SectionRow(Base):
    __tablename__ = "sections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["dataset_version_id", "from_code"],
            ["stations.dataset_version_id", "stations.code"],
            ondelete="CASCADE",
            name="fk_sections_from_station",
        ),
        ForeignKeyConstraint(
            ["dataset_version_id", "to_code"],
            ["stations.dataset_version_id", "stations.code"],
            ondelete="CASCADE",
            name="fk_sections_to_station",
        ),
    )

    dataset_version_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    section_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    ordinal: Mapped[int] = mapped_column(nullable=False)
    from_code: Mapped[str] = mapped_column(String(8), nullable=False)
    to_code: Mapped[str] = mapped_column(String(8), nullable=False)
    gauge: Mapped[str] = mapped_column(String(16), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    distance_km: Mapped[float] = mapped_column(Float, nullable=False)
    geometry: Mapped[str] = mapped_column(LineStringWKT(), nullable=False)
    coordinates_json: Mapped[str] = mapped_column(Text, nullable=False)
    source_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    license: Mapped[str] = mapped_column(String(128), nullable=False)
    retrieved_at: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)


def create_database_engine(database_url: str) -> Engine:
    return create_engine(database_url, pool_pre_ping=True)


def dataset_version_id(dataset_id: str, version: str) -> str:
    return f"{dataset_id}@{version}"


def point_wkt(longitude: float, latitude: float) -> str:
    return f"SRID=4326;POINT({longitude} {latitude})"


def line_string_wkt(coordinates: Sequence[tuple[float, float]]) -> str:
    points = ", ".join(f"{longitude} {latitude}" for longitude, latitude in coordinates)
    return f"SRID=4326;LINESTRING({points})"


def provenance_fields(provenance: Provenance) -> dict[str, str]:
    return {
        "source_name": provenance.source_name,
        "source_url": str(provenance.source_url),
        "license": provenance.license,
        "retrieved_at": provenance.retrieved_at,
        "confidence": provenance.confidence,
    }


def provenance_from_row(row: DatasetVersionRow | StationRow | SectionRow) -> Provenance:
    return Provenance.model_validate(
        {
            "source_name": row.source_name,
            "source_url": row.source_url,
            "license": row.license,
            "retrieved_at": row.retrieved_at,
            "confidence": row.confidence,
        }
    )


def persist_bundle(engine: Engine, bundle: ImportBundle) -> ImportOutcome:
    """Import once or quarantine atomically; a dataset version is immutable."""

    content_hash = bundle_content_hash(bundle)
    report = validate_bundle(bundle)
    with Session(engine) as session, session.begin():
        previous_run = session.get(ImportRunRow, content_hash)
        if previous_run is not None:
            if previous_run.status == "imported":
                version_id = dataset_version_id(
                    bundle.dataset.dataset.id,
                    bundle.dataset.version,
                )
                imported_version = session.get(DatasetVersionRow, version_id)
                if (
                    imported_version is None
                    or imported_version.content_hash != content_hash
                ):
                    raise PersistenceError(
                        "import evidence does not match the persisted dataset version"
                    )
                return ImportOutcome("already_imported", content_hash, report)
            return ImportOutcome("quarantined", content_hash, report)

        if not report.is_valid:
            session.add(
                ImportRunRow(
                    content_hash=content_hash,
                    dataset_id=bundle.dataset.dataset.id,
                    status="quarantined",
                    issues_json=json.dumps(report.model_dump(mode="json"), sort_keys=True),
                )
            )
            return ImportOutcome("quarantined", content_hash, report)

        version_id = dataset_version_id(
            bundle.dataset.dataset.id,
            bundle.dataset.version,
        )
        existing_version = session.get(DatasetVersionRow, version_id)
        if existing_version is not None:
            if existing_version.content_hash == content_hash:
                return ImportOutcome("already_imported", content_hash, report)
            raise PersistenceError(
                f"dataset version {version_id} already exists with different content"
            )

        dataset_row = session.get(DatasetRow, bundle.dataset.dataset.id)
        if dataset_row is None:
            session.add(
                DatasetRow(
                    id=bundle.dataset.dataset.id,
                    name=bundle.dataset.dataset.name,
                )
            )
        elif dataset_row.name != bundle.dataset.dataset.name:
            raise PersistenceError(
                f"dataset {dataset_row.id} already exists with a different name"
            )

        session.add(
            DatasetVersionRow(
                id=version_id,
                dataset_id=bundle.dataset.dataset.id,
                version=bundle.dataset.version,
                classification=bundle.dataset.classification.value,
                synthetic=bundle.dataset.synthetic,
                content_hash=content_hash,
                **provenance_fields(bundle.dataset.provenance),
            )
        )
        # PostgreSQL enforces the station endpoint foreign keys immediately.
        session.flush()
        session.add_all(
            [
                StationRow(
                    dataset_version_id=version_id,
                    code=station.code,
                    station_id=station.id,
                    ordinal=ordinal,
                    name=station.name,
                    state_code=station.state.code,
                    state_name=station.state.name,
                    zone_code=station.zone.code,
                    zone_name=station.zone.name,
                    latitude=station.latitude,
                    longitude=station.longitude,
                    location=point_wkt(station.longitude, station.latitude),
                    **provenance_fields(station.provenance),
                )
                for ordinal, station in enumerate(bundle.stations)
            ]
        )
        session.flush()
        session.add_all(
            [
                SectionRow(
                    dataset_version_id=version_id,
                    section_id=section.id,
                    ordinal=ordinal,
                    from_code=section.from_code,
                    to_code=section.to_code,
                    gauge=section.gauge.value,
                    direction=section.direction.value,
                    distance_km=section.distance_km,
                    geometry=line_string_wkt(section.geometry.coordinates),
                    coordinates_json=json.dumps(section.geometry.coordinates),
                    **provenance_fields(section.provenance),
                )
                for ordinal, section in enumerate(bundle.sections)
            ]
        )
        session.add(
            ImportRunRow(
                content_hash=content_hash,
                dataset_id=bundle.dataset.dataset.id,
                status="imported",
                issues_json=json.dumps(report.model_dump(mode="json"), sort_keys=True),
            )
        )
    return ImportOutcome("imported", content_hash, report)


def load_persisted_bundle(
    engine: Engine,
    *,
    dataset_id: str,
    version: str,
) -> ImportBundle:
    version_id = dataset_version_id(dataset_id, version)
    with Session(engine) as session:
        version_row = session.get(DatasetVersionRow, version_id)
        dataset_row = session.get(DatasetRow, dataset_id)
        if version_row is None or dataset_row is None:
            raise PersistenceError(f"dataset version {version_id} is not present")
        station_rows = session.scalars(
            select(StationRow)
            .where(StationRow.dataset_version_id == version_id)
            .order_by(StationRow.ordinal)
        ).all()
        section_rows = session.scalars(
            select(SectionRow)
            .where(SectionRow.dataset_version_id == version_id)
            .order_by(SectionRow.ordinal)
        ).all()

        return ImportBundle(
            dataset=DatasetVersion(
                dataset=Dataset(id=dataset_row.id, name=dataset_row.name),
                version=version_row.version,
                classification=DataClassification(version_row.classification),
                synthetic=version_row.synthetic,
                provenance=provenance_from_row(version_row),
            ),
            stations=[
                Station(
                    id=row.station_id,
                    code=row.code,
                    name=row.name,
                    state=State(code=row.state_code, name=row.state_name),
                    zone=Zone(code=row.zone_code, name=row.zone_name),
                    latitude=row.latitude,
                    longitude=row.longitude,
                    provenance=provenance_from_row(row),
                )
                for row in station_rows
            ],
            sections=[
                Section(
                    id=row.section_id,
                    from_code=row.from_code,
                    to_code=row.to_code,
                    gauge=Gauge(row.gauge),
                    direction=Direction(row.direction),
                    distance_km=row.distance_km,
                    geometry=Geometry(
                        coordinates=json.loads(row.coordinates_json),
                    ),
                    provenance=provenance_from_row(row),
                )
                for row in section_rows
            ],
        )


def materialize_persisted_graph(
    engine: Engine,
    *,
    dataset_id: str,
    version: str,
    expected_content_hash: str,
    output_path: Path,
) -> GraphSnapshot:
    bundle = load_persisted_bundle(
        engine,
        dataset_id=dataset_id,
        version=version,
    )
    actual_hash = bundle_content_hash(bundle)
    if actual_hash != expected_content_hash:
        raise PersistenceError(
            "persisted bundle content hash does not match the pinned import hash"
        )
    return write_graph_snapshot(bundle, output_path)
