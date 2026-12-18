"""Benchmark Phase 4 national-scale radar, trackside, pulse & PMTiles endpoints."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.main as main_module
from app.data_contracts import (
    Direction,
    Gauge,
    Geometry,
    Provenance,
    Section,
)
from app.persistence import (
    DatasetVersionRow,
    RunEventRow,
    SectionRow,
    TrainRouteLegRow,
    TrainRunInstanceRow,
    TrainTemplateRow,
    TrainTemplateStopRow,
    create_database_engine,
)
from app.radar_contracts import (
    DataProvenance,
    RadarScheduleBundle,
    RunEvent,
    TrainRouteLeg,
    TrainRunInstance,
    TrainTemplate,
    TrainTemplateStop,
)
from app.radar_engine import RadarEngine, build_section_bbox_map
from app.tiles import lonlat_to_tile_xy
from app.trackside import TracksideRadarEngine

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "local" / "railify-national.db"
PMTILES_PATH = PROJECT_ROOT / "data" / "local" / "india-rail.pmtiles"


def percentile(samples: list[float], pct: float) -> float:
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    idx = min(len(ordered) - 1, max(0, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[idx]


def load_national_runtime() -> tuple[list[Section], RadarScheduleBundle]:
    engine = create_database_engine(f"sqlite:///{DB_PATH}")
    prov = Provenance(
        source_name="National SQLite Benchmark Loader",
        source_url="https://download.geofabrik.de/asia/india.html",  # type: ignore[arg-type]
        license="ODbL-1.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="loaded from indexed railify-national.db",
    )

    with Session(engine) as session:
        ver_row = session.scalars(
            select(DatasetVersionRow).where(
                DatasetVersionRow.dataset_id == "railify-india-national-v1"
            )
        ).first()
        if ver_row is None:
            raise RuntimeError("National network missing from DB")

        sections = [
            Section(
                id=row.section_id,
                from_code=row.from_code,
                to_code=row.to_code,
                gauge=Gauge(row.gauge),
                direction=Direction(row.direction),
                distance_km=row.distance_km,
                geometry=Geometry(
                    coordinates=[tuple(pt) for pt in json.loads(row.coordinates_json)]
                ),
                provenance=prov,
            )
            for row in session.scalars(
                select(SectionRow).where(SectionRow.dataset_version_id == ver_row.id)
            )
        ]

        templates = [
            TrainTemplate(
                train_number=row.train_number,
                name=row.name,
                category=row.category,  # type: ignore[arg-type]
                rake_type=row.rake_type,
                livery=row.livery,
                run_days_bitmask=row.run_days_bitmask,
                origin_code=row.origin_code,
                destination_code=row.destination_code,
                corridor_3d_ready=row.corridor_3d_ready,
                valid_from=row.valid_from,
                valid_to=row.valid_to,
                data_provenance=row.data_provenance,  # type: ignore[arg-type]
                provenance=prov,
            )
            for row in session.scalars(select(TrainTemplateRow))
        ]

        stops = [
            TrainTemplateStop(
                train_number=row.train_number,
                seq=row.seq,
                station_code=row.station_code,
                is_halt=row.is_halt,
                arr_offset_min=row.arr_offset_min,
                dep_offset_min=row.dep_offset_min,
                min_halt_min=row.min_halt_min,
                dist_km=row.dist_km,
            )
            for row in session.scalars(select(TrainTemplateStopRow))
        ]

        legs = [
            TrainRouteLeg(
                train_number=row.train_number,
                from_seq=row.from_seq,
                to_seq=row.to_seq,
                from_code=row.from_code,
                to_code=row.to_code,
                section_ids=json.loads(row.section_ids_json),
                start_cum_km=row.start_cum_km,
                end_cum_km=row.end_cum_km,
                coordinates=[
                    (float(p.split()[0]), float(p.split()[1]))
                    for p in row.geom.split("LINESTRING(", 1)[1].rstrip(")").split(", ")
                ],
                vertex_cum_km=json.loads(row.vertex_cum_km_json),
                graph_checksum=row.graph_checksum,
            )
            for row in session.scalars(select(TrainRouteLegRow))
        ]

        runs = [
            TrainRunInstance(
                train_number=row.train_number,
                start_date_ist=row.start_date_ist,
                status=row.status,  # type: ignore[arg-type]
                last_station_code=row.last_station_code,
                last_event_at=row.last_event_at,
                delay_min=row.delay_min,
                confidence_tier=row.confidence_tier,  # type: ignore[arg-type]
                uncertainty_km=row.uncertainty_km,
                source=row.source,
                updated_at=row.updated_at,
            )
            for row in session.scalars(select(TrainRunInstanceRow))
        ]

        events = [
            RunEvent(
                id=row.id,
                train_number=row.train_number,
                start_date_ist=row.start_date_ist,
                station_code=row.station_code,
                event_type=row.event_type,  # type: ignore[arg-type]
                observed_at=row.observed_at,
                delay_min=row.delay_min,
                source=row.source,
                confidence=row.confidence,
            )
            for row in session.scalars(select(RunEventRow))
        ]

    engine.dispose()
    provs = {t.data_provenance for t in templates}
    overall_prov: DataProvenance = (
        "real_timetable"
        if provs == {"real_timetable"}
        else ("synthetic_scale_fixture" if provs == {"synthetic_scale_fixture"} else "mixed")
    )
    bundle = RadarScheduleBundle(
        dataset_id="railify-national-benchmark",
        dataset_version="1.0.0",
        graph_checksum=ver_row.content_hash,
        reference_time_ist="2026-07-02T14:30:00+05:30",
        data_provenance=overall_prov,
        templates=templates,
        stops=stops,
        route_legs=legs,
        run_instances=runs,
        run_events=events,
    )
    return sections, bundle


def _bench_get(
    client: TestClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    runs: int = 100,
) -> tuple[int, float, float, float, bytes]:
    warm = client.get(url, headers=headers)
    assert warm.status_code in {200, 206}, f"{url} returned {warm.status_code}"
    main_module.request_times.clear()
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        resp = client.get(url, headers=headers)
        assert resp.status_code in {200, 206}
        samples.append((time.perf_counter() - t0) * 1000.0)
    main_module.request_times.clear()
    return (
        warm.status_code,
        len(warm.content) / 1024.0,
        percentile(samples, 50),
        percentile(samples, 95),
        warm.content,
    )


def main() -> None:
    t0 = time.perf_counter()
    sections, bundle = load_national_runtime()
    radar = RadarEngine(bundle)
    trackside = TracksideRadarEngine(radar, sections)
    sec_bboxes = build_section_bbox_map(sections)
    load_sec = time.perf_counter() - t0

    # Warm national frame once and measure cold frame computation
    t_frame = time.perf_counter()
    pulse = radar.national_pulse(section_bboxes=sec_bboxes)
    cold_frame_ms = (time.perf_counter() - t_frame) * 1000.0

    main_module.RADAR_ENGINE = radar
    main_module.TRACKSIDE_RADAR = trackside
    main_module.SECTION_BBOX_MAP = sec_bboxes
    main_module.PMTILES_PATH = PMTILES_PATH
    main_module._PMTILES_READER_CACHE = None

    tx5, ty5 = lonlat_to_tile_xy(78.9, 22.6, 5)
    tx10, ty10 = lonlat_to_tile_xy(77.22, 28.64, 10)

    with TestClient(main_module.app) as client:
        _, kb_z5, p50_z5, p95_z5, raw_z5 = _bench_get(
            client, "/api/radar/active?bbox=68,6,97,36&zoom=5"
        )
        _, kb_z10, p50_z10, p95_z10, raw_z10 = _bench_get(
            client, "/api/radar/active?bbox=77.0,25.0,82.0,29.0&zoom=10"
        )
        _, kb_pulse, p50_pulse, p95_pulse, _ = _bench_get(client, "/api/radar/pulse")
        _, kb_nearby, p50_nearby, p95_nearby, raw_nearby = _bench_get(
            client,
            "/api/trains/nearby?lat=26.4539&lon=80.3512&radius_km=5&from_min=-15&to_min=30",
        )
        st_rng, kb_rng, p50_rng, p95_rng, _ = _bench_get(
            client,
            "/api/tiles/india-rail.pmtiles",
            headers={"Range": "bytes=0-4095"},
        )
        st_mvt5, kb_mvt5, p50_mvt5, p95_mvt5, _ = _bench_get(
            client, f"/api/tiles/5/{tx5}/{ty5}.mvt"
        )
        st_mvt10, kb_mvt10, p50_mvt10, p95_mvt10, _ = _bench_get(
            client, f"/api/tiles/10/{tx10}/{ty10}.mvt"
        )

    z5_json = json.loads(raw_z5)
    z10_json = json.loads(raw_z10)
    nearby_json = json.loads(raw_nearby)
    pmtiles_mb = PMTILES_PATH.stat().st_size / (1024.0 * 1024.0) if PMTILES_PATH.is_file() else 0.0

    results = {
        "load_seconds": round(load_sec, 2),
        "sections": len(sections),
        "templates": len(bundle.templates),
        "run_instances": len(bundle.run_instances),
        "active_trains_at_ref": pulse.active_trains,
        "cold_frame_ms": round(cold_frame_ms, 2),
        "pmtiles_size_mb": round(pmtiles_mb, 3),
        "radar_active_z5": {
            "returned": len(z5_json["trains"]),
            "total_in_bbox": z5_json["total_active_in_bbox"],
            "payload_kb": round(kb_z5, 2),
            "p50_ms": round(p50_z5, 3),
            "p95_ms": round(p95_z5, 3),
        },
        "radar_active_z10": {
            "returned": len(z10_json["trains"]),
            "total_in_bbox": z10_json["total_active_in_bbox"],
            "payload_kb": round(kb_z10, 2),
            "p50_ms": round(p50_z10, 3),
            "p95_ms": round(p95_z10, 3),
        },
        "radar_pulse": {
            "payload_kb": round(kb_pulse, 2),
            "p50_ms": round(p50_pulse, 3),
            "p95_ms": round(p95_pulse, 3),
            "bottlenecks": len(pulse.top_bottlenecks),
        },
        "trains_nearby": {
            "just_passed": len(nearby_json["just_passed"]),
            "approaching": len(nearby_json["approaching"]),
            "payload_kb": round(kb_nearby, 2),
            "p50_ms": round(p50_nearby, 3),
            "p95_ms": round(p95_nearby, 3),
        },
        "pmtiles_range": {
            "status": st_rng,
            "payload_kb": round(kb_rng, 2),
            "p50_ms": round(p50_rng, 3),
            "p95_ms": round(p95_rng, 3),
        },
        "mvt_z5": {
            "status": st_mvt5,
            "payload_kb": round(kb_mvt5, 2),
            "p50_ms": round(p50_mvt5, 3),
            "p95_ms": round(p95_mvt5, 3),
        },
        "mvt_z10": {
            "status": st_mvt10,
            "payload_kb": round(kb_mvt10, 2),
            "p50_ms": round(p50_mvt10, 3),
            "p95_ms": round(p95_mvt10, 3),
        },
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
