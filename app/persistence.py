"""Transactional persistence for canonical, versioned railway network bundles."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    select,
    text,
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
    __table_args__ = (
        Index("ix_stations_lat_lon", "latitude", "longitude"),
    )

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


class TrainTemplateRow(Base):
    __tablename__ = "train_templates"

    train_number: Mapped[str] = mapped_column(String(5), primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    rake_type: Mapped[str] = mapped_column(String(32), nullable=False)
    livery: Mapped[str] = mapped_column(String(32), nullable=False)
    run_days_bitmask: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    origin_code: Mapped[str] = mapped_column(String(8), nullable=False)
    destination_code: Mapped[str] = mapped_column(String(8), nullable=False)
    corridor_3d_ready: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    valid_from: Mapped[str] = mapped_column(String(10), nullable=False)
    valid_to: Mapped[str | None] = mapped_column(String(10), nullable=True)
    source_dataset_version_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    data_provenance: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="real_timetable"
    )
    provenance_json: Mapped[str] = mapped_column(Text, nullable=False)


class TrainTemplateStopRow(Base):
    __tablename__ = "train_template_stops"

    train_number: Mapped[str] = mapped_column(
        ForeignKey("train_templates.train_number", ondelete="CASCADE"),
        primary_key=True,
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    station_code: Mapped[str] = mapped_column(String(8), nullable=False)
    is_halt: Mapped[bool] = mapped_column(Boolean, nullable=False)
    arr_offset_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dep_offset_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    min_halt_min: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="2"
    )
    dist_km: Mapped[float] = mapped_column(Float, nullable=False)


class TrainRouteLegRow(Base):
    __tablename__ = "train_route_legs"

    train_number: Mapped[str] = mapped_column(
        ForeignKey("train_templates.train_number", ondelete="CASCADE"),
        primary_key=True,
    )
    from_seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    to_seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    from_code: Mapped[str] = mapped_column(String(8), nullable=False)
    to_code: Mapped[str] = mapped_column(String(8), nullable=False)
    section_ids_json: Mapped[str] = mapped_column(Text, nullable=False)
    start_cum_km: Mapped[float] = mapped_column(Float, nullable=False)
    end_cum_km: Mapped[float] = mapped_column(Float, nullable=False)
    geom: Mapped[str] = mapped_column(LineStringWKT(), nullable=False)
    vertex_cum_km_json: Mapped[str] = mapped_column(Text, nullable=False)
    graph_checksum: Mapped[str] = mapped_column(String(64), nullable=False)


class TrainRunInstanceRow(Base):
    __tablename__ = "train_run_instances"
    __table_args__ = (
        Index("ix_train_run_instances_status_updated", "status", "updated_at"),
    )

    train_number: Mapped[str] = mapped_column(
        ForeignKey("train_templates.train_number", ondelete="CASCADE"),
        primary_key=True,
    )
    start_date_ist: Mapped[str] = mapped_column(String(10), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    last_station_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    last_event_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delay_min: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    confidence_tier: Mapped[str] = mapped_column(String(32), nullable=False)
    uncertainty_km: Mapped[float] = mapped_column(Float, nullable=False)
    position_basis_json: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)


class RunEventRow(Base):
    __tablename__ = "run_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["train_number", "start_date_ist"],
            ["train_run_instances.train_number", "train_run_instances.start_date_ist"],
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "train_number",
            "start_date_ist",
            "station_code",
            "event_type",
            "source",
            "observed_bucket",
            name="uq_run_events_idempotency",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    train_number: Mapped[str] = mapped_column(String(5), nullable=False)
    start_date_ist: Mapped[str] = mapped_column(String(10), nullable=False)
    station_code: Mapped[str] = mapped_column(String(8), nullable=False)
    event_type: Mapped[str] = mapped_column(String(16), nullable=False)
    observed_at: Mapped[str] = mapped_column(String(64), nullable=False)
    observed_bucket: Mapped[str | None] = mapped_column(String(32), nullable=True)
    delay_min: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[str] = mapped_column(String(64), nullable=False)


class SectionLiveStateRow(Base):
    __tablename__ = "section_live_state"

    section_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[str] = mapped_column(String(64), nullable=False)
    active_train_count: Mapped[int] = mapped_column(Integer, nullable=False)
    mean_delay_delta_min: Mapped[float] = mapped_column(Float, nullable=False)
    p90_delay_min: Mapped[float] = mapped_column(Float, nullable=False)
    congestion_level: Mapped[str] = mapped_column(String(16), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)


class CrowdSightingRow(Base):
    __tablename__ = "crowd_sightings"
    __table_args__ = (
        CheckConstraint("distance_to_track_m <= 1500", name="ck_sighting_geofence"),
        Index("ix_crowd_sightings_run_observed", "train_number", "start_date_ist", "observed_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    train_number: Mapped[str] = mapped_column(String(5), nullable=False)
    start_date_ist: Mapped[str] = mapped_column(String(10), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    distance_to_track_m: Mapped[float] = mapped_column(Float, nullable=False)
    along_track_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    observed_at: Mapped[str] = mapped_column(String(64), nullable=False)
    device_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    client_ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    accepted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    quarantine_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StationBoardSweepRow(Base):
    __tablename__ = "station_board_sweeps"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    station_code: Mapped[str] = mapped_column(String(8), nullable=False)
    swept_at: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="replay"
    )
    latency_ms: Mapped[float] = mapped_column(
        Float, nullable=False, server_default="0.0"
    )
    trains_captured_count: Mapped[int] = mapped_column(Integer, nullable=False)
    trains_updated: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="ok"
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_checksum: Mapped[str] = mapped_column(String(64), nullable=False)


class NationalStationMetricRow(Base):
    __tablename__ = "national_station_metrics"
    __table_args__ = (
        Index("ix_national_station_metrics_component", "component_id", "corridor_importance"),
    )

    dataset_version_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    station_code: Mapped[str] = mapped_column(String(8), primary_key=True)
    in_degree: Mapped[int] = mapped_column(Integer, nullable=False)
    out_degree: Mapped[int] = mapped_column(Integer, nullable=False)
    degree_centrality: Mapped[float] = mapped_column(Float, nullable=False)
    betweenness_centrality: Mapped[float | None] = mapped_column(Float, nullable=True)
    corridor_importance: Mapped[float | None] = mapped_column(Float, nullable=True)
    component_id: Mapped[int] = mapped_column(Integer, nullable=False)
    component_size: Mapped[int] = mapped_column(Integer, nullable=False)
    is_broad_gauge_backbone: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )


class NationalBuildReportRow(Base):
    __tablename__ = "national_build_reports"

    dataset_version_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    total_stations: Mapped[int] = mapped_column(Integer, nullable=False)
    snapped_stations: Mapped[int] = mapped_column(Integer, nullable=False)
    orphan_stations: Mapped[int] = mapped_column(Integer, nullable=False)
    total_sections: Mapped[int] = mapped_column(Integer, nullable=False)
    largest_component_stations: Mapped[int] = mapped_column(Integer, nullable=False)
    largest_broad_gauge_stations: Mapped[int] = mapped_column(Integer, nullable=False)
    largest_broad_gauge_coverage_pct: Mapped[float] = mapped_column(Float, nullable=False)
    heritage_island_components: Mapped[int] = mapped_column(Integer, nullable=False)
    topology_gate_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    report_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)


class SweeperLeaseRow(Base):
    __tablename__ = "sweeper_leases"

    lease_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    holder_id: Mapped[str] = mapped_column(String(128), nullable=False)
    acquired_at: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)


def database_engine_kwargs(
    database_url: str,
    *,
    pool_size: int | None = None,
    max_overflow: int | None = None,
) -> dict[str, Any]:
    """Return SQLAlchemy engine kwargs including Postgres pool configuration."""

    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if not database_url.strip().lower().startswith("sqlite"):
        resolved_pool_size = (
            pool_size
            if pool_size is not None
            else int(os.getenv("RAILIFY_DB_POOL_SIZE", "10"))
        )
        resolved_max_overflow = (
            max_overflow
            if max_overflow is not None
            else int(os.getenv("RAILIFY_DB_MAX_OVERFLOW", "20"))
        )
        kwargs["pool_size"] = max(1, resolved_pool_size)
        kwargs["max_overflow"] = max(0, resolved_max_overflow)
        kwargs["pool_recycle"] = 1800
    return kwargs


def create_database_engine(
    database_url: str,
    *,
    pool_size: int | None = None,
    max_overflow: int | None = None,
) -> Engine:
    return create_engine(
        database_url,
        **database_engine_kwargs(
            database_url,
            pool_size=pool_size,
            max_overflow=max_overflow,
        ),
    )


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
