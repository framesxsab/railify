"""Idempotently bulk-load data/local/railify-national.db into PostgreSQL/PostGIS."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import Table, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection, Engine

from app.persistence import (
    DatasetRow,
    DatasetVersionRow,
    ImportRunRow,
    NationalBuildReportRow,
    NationalStationMetricRow,
    RunEventRow,
    SectionRow,
    StationRow,
    TrainRouteLegRow,
    TrainRunInstanceRow,
    TrainTemplateRow,
    TrainTemplateStopRow,
    create_database_engine,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SQLITE_DB = PROJECT_ROOT / "data" / "local" / "railify-national.db"


def _insert_ignore_stmt(dialect_name: str, table: Table) -> Any:
    if dialect_name == "postgresql":
        return postgresql.insert(table).on_conflict_do_nothing()
    if dialect_name == "sqlite":
        return sqlite.insert(table).on_conflict_do_nothing()
    raise RuntimeError(f"Unsupported SQL dialect for idempotent bulk load: {dialect_name}")


def _bulk_insert_ignore(
    conn: Connection,
    dialect_name: str,
    table: Table,
    rows: list[dict[str, Any]],
    *,
    batch_size: int = 1500,
) -> int:
    if not rows:
        return 0
    col_count = max(1, len(rows[0]))
    safe_batch = max(1, min(batch_size, 30_000 // col_count))
    inserted = 0
    stmt = _insert_ignore_stmt(dialect_name, table)
    for start in range(0, len(rows), safe_batch):
        chunk = rows[start : start + safe_batch]
        res = conn.execute(stmt, chunk)
        if res.rowcount is not None and res.rowcount > 0:
            inserted += int(res.rowcount)
    return inserted


def _stream_sqlite_batches(
    src: sqlite3.Connection,
    query: str,
    mapper: Callable[[sqlite3.Row], dict[str, Any]],
    batch_size: int,
) -> Sequence[list[dict[str, Any]]]:
    cur = src.execute(query)
    batches: list[list[dict[str, Any]]] = []
    while True:
        chunk = cur.fetchmany(batch_size)
        if not chunk:
            break
        batches.append([mapper(r) for r in chunk])
    return batches


def load_national_to_postgres(
    *,
    sqlite_path: Path = DEFAULT_SQLITE_DB,
    database_url: str,
    batch_size: int = 1500,
    run_migrations: bool = False,
) -> dict[str, Any]:
    """Idempotently bulk-load railify-national.db tables into PostGIS (or SQLite target)."""

    if not sqlite_path.is_file():
        raise FileNotFoundError(f"National SQLite database not found: {sqlite_path}")
    if not database_url.strip():
        raise RuntimeError("RAILIFY_DATABASE_URL (or --database-url) is required")

    t0 = time.perf_counter()
    if run_migrations:
        alembic_cfg = Config(str((PROJECT_ROOT / "alembic.ini").resolve()))
        alembic_cfg.set_main_option("script_location", str((PROJECT_ROOT / "migrations").resolve()))
        alembic_cfg.set_main_option("sqlalchemy.url", database_url)
        command.upgrade(alembic_cfg, "head")

    target_engine: Engine = create_database_engine(database_url)
    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    source_counts: dict[str, int] = {}
    inserted_counts: dict[str, int] = {}

    try:
        dialect_name = target_engine.dialect.name
        with target_engine.begin() as conn:
            # 1. datasets
            ds_rows = [
                {"id": str(r["id"]), "name": str(r["name"])}
                for r in src.execute("SELECT id, name FROM datasets ORDER BY id")
            ]
            source_counts["datasets"] = len(ds_rows)
            inserted_counts["datasets"] = _bulk_insert_ignore(
                conn, dialect_name, DatasetRow.__table__, ds_rows, batch_size=batch_size  # type: ignore[arg-type]
            )

            # 2. dataset_versions (enforce immutable content_hash parity)
            dv_rows = [
                {
                    "id": str(r["id"]),
                    "dataset_id": str(r["dataset_id"]),
                    "version": str(r["version"]),
                    "classification": str(r["classification"]),
                    "synthetic": bool(r["synthetic"]),
                    "content_hash": str(r["content_hash"]),
                    "source_name": str(r["source_name"]),
                    "source_url": str(r["source_url"]),
                    "license": str(r["license"]),
                    "retrieved_at": str(r["retrieved_at"]),
                    "confidence": str(r["confidence"]),
                }
                for r in src.execute("SELECT * FROM dataset_versions ORDER BY id")
            ]
            existing_versions = {
                row[0]: row[1]
                for row in conn.execute(
                    select(DatasetVersionRow.id, DatasetVersionRow.content_hash)
                ).all()
            }
            for dv in dv_rows:
                prev_hash = existing_versions.get(dv["id"])
                if prev_hash is not None and prev_hash != dv["content_hash"]:
                    raise RuntimeError(
                        f"Target DB dataset_version {dv['id']} has mismatched content_hash"
                    )
            source_counts["dataset_versions"] = len(dv_rows)
            inserted_counts["dataset_versions"] = _bulk_insert_ignore(
                conn, dialect_name, DatasetVersionRow.__table__, dv_rows, batch_size=batch_size  # type: ignore[arg-type]
            )

            # 3. import_runs
            ir_rows = [
                {
                    "content_hash": str(r["content_hash"]),
                    "dataset_id": str(r["dataset_id"]),
                    "status": str(r["status"]),
                    "issues_json": str(r["issues_json"]),
                }
                for r in src.execute("SELECT * FROM import_runs")
            ]
            source_counts["import_runs"] = len(ir_rows)
            inserted_counts["import_runs"] = _bulk_insert_ignore(
                conn, dialect_name, ImportRunRow.__table__, ir_rows, batch_size=batch_size  # type: ignore[arg-type]
            )

            # 4. stations (PostGIS PointWKT)
            st_rows = [
                {
                    "dataset_version_id": str(r["dataset_version_id"]),
                    "code": str(r["code"]),
                    "station_id": str(r["station_id"]),
                    "ordinal": int(r["ordinal"]),
                    "name": str(r["name"]),
                    "state_code": str(r["state_code"]),
                    "state_name": str(r["state_name"]),
                    "zone_code": str(r["zone_code"]),
                    "zone_name": str(r["zone_name"]),
                    "latitude": float(r["latitude"]),
                    "longitude": float(r["longitude"]),
                    "location": str(r["location"]),
                    "source_name": str(r["source_name"]),
                    "source_url": str(r["source_url"]),
                    "license": str(r["license"]),
                    "retrieved_at": str(r["retrieved_at"]),
                    "confidence": str(r["confidence"]),
                }
                for r in src.execute("SELECT * FROM stations ORDER BY ordinal")
            ]
            source_counts["stations"] = len(st_rows)
            inserted_counts["stations"] = _bulk_insert_ignore(
                conn, dialect_name, StationRow.__table__, st_rows, batch_size=batch_size  # type: ignore[arg-type]
            )

            # 5. sections (PostGIS LineStringWKT)
            sec_rows = [
                {
                    "dataset_version_id": str(r["dataset_version_id"]),
                    "section_id": str(r["section_id"]),
                    "ordinal": int(r["ordinal"]),
                    "from_code": str(r["from_code"]),
                    "to_code": str(r["to_code"]),
                    "gauge": str(r["gauge"]),
                    "direction": str(r["direction"]),
                    "distance_km": float(r["distance_km"]),
                    "geometry": str(r["geometry"]),
                    "coordinates_json": str(r["coordinates_json"]),
                    "source_name": str(r["source_name"]),
                    "source_url": str(r["source_url"]),
                    "license": str(r["license"]),
                    "retrieved_at": str(r["retrieved_at"]),
                    "confidence": str(r["confidence"]),
                }
                for r in src.execute("SELECT * FROM sections ORDER BY ordinal")
            ]
            source_counts["sections"] = len(sec_rows)
            inserted_counts["sections"] = _bulk_insert_ignore(
                conn, dialect_name, SectionRow.__table__, sec_rows, batch_size=batch_size  # type: ignore[arg-type]
            )

            # 6. national_station_metrics
            metric_rows = [
                {
                    "dataset_version_id": str(r["dataset_version_id"]),
                    "station_code": str(r["station_code"]),
                    "in_degree": int(r["in_degree"]),
                    "out_degree": int(r["out_degree"]),
                    "degree_centrality": float(r["degree_centrality"]),
                    "betweenness_centrality": (
                        float(r["betweenness_centrality"])
                        if r["betweenness_centrality"] is not None
                        else None
                    ),
                    "corridor_importance": (
                        float(r["corridor_importance"])
                        if r["corridor_importance"] is not None
                        else None
                    ),
                    "component_id": int(r["component_id"]),
                    "component_size": int(r["component_size"]),
                    "is_broad_gauge_backbone": bool(r["is_broad_gauge_backbone"]),
                }
                for r in src.execute("SELECT * FROM national_station_metrics")
            ]
            source_counts["national_station_metrics"] = len(metric_rows)
            inserted_counts["national_station_metrics"] = _bulk_insert_ignore(
                conn,
                dialect_name,
                NationalStationMetricRow.__table__,  # type: ignore[arg-type]
                metric_rows,
                batch_size=batch_size,
            )

            # 7. national_build_reports
            rep_rows = [
                {
                    "dataset_version_id": str(r["dataset_version_id"]),
                    "total_stations": int(r["total_stations"]),
                    "snapped_stations": int(r["snapped_stations"]),
                    "orphan_stations": int(r["orphan_stations"]),
                    "total_sections": int(r["total_sections"]),
                    "largest_component_stations": int(r["largest_component_stations"]),
                    "largest_broad_gauge_stations": int(r["largest_broad_gauge_stations"]),
                    "largest_broad_gauge_coverage_pct": float(
                        r["largest_broad_gauge_coverage_pct"]
                    ),
                    "heritage_island_components": int(r["heritage_island_components"]),
                    "topology_gate_passed": bool(r["topology_gate_passed"]),
                    "report_json": str(r["report_json"]),
                    "created_at": str(r["created_at"]),
                }
                for r in src.execute("SELECT * FROM national_build_reports")
            ]
            source_counts["national_build_reports"] = len(rep_rows)
            inserted_counts["national_build_reports"] = _bulk_insert_ignore(
                conn,
                dialect_name,
                NationalBuildReportRow.__table__,  # type: ignore[arg-type]
                rep_rows,
                batch_size=batch_size,
            )

            # 8. train_templates
            tpl_rows = [
                {
                    "train_number": str(r["train_number"]),
                    "name": str(r["name"]),
                    "category": str(r["category"]),
                    "rake_type": str(r["rake_type"]),
                    "livery": str(r["livery"]),
                    "run_days_bitmask": int(r["run_days_bitmask"]),
                    "origin_code": str(r["origin_code"]),
                    "destination_code": str(r["destination_code"]),
                    "corridor_3d_ready": bool(r["corridor_3d_ready"]),
                    "valid_from": str(r["valid_from"]),
                    "valid_to": str(r["valid_to"]) if r["valid_to"] is not None else None,
                    "source_dataset_version_id": str(r["source_dataset_version_id"]),
                    "data_provenance": str(r["data_provenance"]),
                    "provenance_json": str(r["provenance_json"]),
                }
                for r in src.execute("SELECT * FROM train_templates ORDER BY train_number")
            ]
            provs = {row["data_provenance"] for row in tpl_rows}
            data_provenance = (
                "real_timetable"
                if not provs or provs == {"real_timetable"}
                else (
                    "synthetic_scale_fixture"
                    if provs == {"synthetic_scale_fixture"}
                    else "mixed"
                )
            )
            source_counts["train_templates"] = len(tpl_rows)
            inserted_counts["train_templates"] = _bulk_insert_ignore(
                conn, dialect_name, TrainTemplateRow.__table__, tpl_rows, batch_size=batch_size  # type: ignore[arg-type]
            )

            # 9. train_template_stops (streamed in batches for low memory footprint)
            stop_total = 0
            stop_inserted = 0
            for batch in _stream_sqlite_batches(
                src,
                "SELECT * FROM train_template_stops ORDER BY train_number, seq",
                lambda r: {
                    "train_number": str(r["train_number"]),
                    "seq": int(r["seq"]),
                    "station_code": str(r["station_code"]),
                    "is_halt": bool(r["is_halt"]),
                    "arr_offset_min": (
                        int(r["arr_offset_min"]) if r["arr_offset_min"] is not None else None
                    ),
                    "dep_offset_min": (
                        int(r["dep_offset_min"]) if r["dep_offset_min"] is not None else None
                    ),
                    "min_halt_min": int(r["min_halt_min"]),
                    "dist_km": float(r["dist_km"]),
                },
                batch_size,
            ):
                stop_total += len(batch)
                stop_inserted += _bulk_insert_ignore(
                    conn, dialect_name, TrainTemplateStopRow.__table__, batch, batch_size=batch_size  # type: ignore[arg-type]
                )
            source_counts["train_template_stops"] = stop_total
            inserted_counts["train_template_stops"] = stop_inserted

            # 10. train_route_legs (streamed in batches)
            leg_total = 0
            leg_inserted = 0
            for batch in _stream_sqlite_batches(
                src,
                "SELECT * FROM train_route_legs ORDER BY train_number, from_seq",
                lambda r: {
                    "train_number": str(r["train_number"]),
                    "from_seq": int(r["from_seq"]),
                    "to_seq": int(r["to_seq"]),
                    "from_code": str(r["from_code"]),
                    "to_code": str(r["to_code"]),
                    "section_ids_json": str(r["section_ids_json"]),
                    "start_cum_km": float(r["start_cum_km"]),
                    "end_cum_km": float(r["end_cum_km"]),
                    "geom": str(r["geom"]),
                    "vertex_cum_km_json": str(r["vertex_cum_km_json"]),
                    "graph_checksum": str(r["graph_checksum"]),
                },
                batch_size,
            ):
                leg_total += len(batch)
                leg_inserted += _bulk_insert_ignore(
                    conn, dialect_name, TrainRouteLegRow.__table__, batch, batch_size=batch_size  # type: ignore[arg-type]
                )
            source_counts["train_route_legs"] = leg_total
            inserted_counts["train_route_legs"] = leg_inserted

            # 11. train_run_instances
            run_rows = [
                {
                    "train_number": str(r["train_number"]),
                    "start_date_ist": str(r["start_date_ist"]),
                    "status": str(r["status"]),
                    "last_station_code": (
                        str(r["last_station_code"]) if r["last_station_code"] is not None else None
                    ),
                    "last_event_at": (
                        str(r["last_event_at"]) if r["last_event_at"] is not None else None
                    ),
                    "delay_min": int(r["delay_min"]),
                    "confidence_tier": str(r["confidence_tier"]),
                    "uncertainty_km": float(r["uncertainty_km"]),
                    "position_basis_json": str(r["position_basis_json"]),
                    "source": str(r["source"]),
                    "updated_at": str(r["updated_at"]),
                }
                for r in src.execute(
                    "SELECT * FROM train_run_instances ORDER BY train_number, start_date_ist"
                )
            ]
            source_counts["train_run_instances"] = len(run_rows)
            inserted_counts["train_run_instances"] = _bulk_insert_ignore(
                conn, dialect_name, TrainRunInstanceRow.__table__, run_rows, batch_size=batch_size  # type: ignore[arg-type]
            )

            # 12. run_events
            ev_rows = [
                {
                    "id": str(r["id"]),
                    "train_number": str(r["train_number"]),
                    "start_date_ist": str(r["start_date_ist"]),
                    "station_code": str(r["station_code"]),
                    "event_type": str(r["event_type"]),
                    "observed_at": str(r["observed_at"]),
                    "observed_bucket": (
                        str(r["observed_bucket"]) if r["observed_bucket"] is not None else None
                    ),
                    "delay_min": int(r["delay_min"]),
                    "source": str(r["source"]),
                    "confidence": str(r["confidence"]),
                }
                for r in src.execute("SELECT * FROM run_events")
            ]
            source_counts["run_events"] = len(ev_rows)
            inserted_counts["run_events"] = _bulk_insert_ignore(
                conn, dialect_name, RunEventRow.__table__, ev_rows, batch_size=batch_size  # type: ignore[arg-type]
            )
    finally:
        src.close()
        target_engine.dispose()

    return {
        "status": "ok",
        "sqlite_path": str(sqlite_path),
        "data_provenance": data_provenance,
        "source_counts": source_counts,
        "inserted_counts": inserted_counts,
        "elapsed_seconds": round(time.perf_counter() - t0, 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite-db", type=Path, default=DEFAULT_SQLITE_DB)
    parser.add_argument(
        "--database-url",
        default=os.getenv("RAILIFY_DATABASE_URL", ""),
    )
    parser.add_argument("--batch-size", type=int, default=1500)
    parser.add_argument("--run-migrations", action="store_true")
    args = parser.parse_args()

    result = load_national_to_postgres(
        sqlite_path=args.sqlite_db,
        database_url=args.database_url,
        batch_size=args.batch_size,
        run_migrations=args.run_migrations,
    )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
