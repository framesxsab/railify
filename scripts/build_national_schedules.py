"""National timetable ETL & deterministic synthetic scale fixture generator."""

from __future__ import annotations

import argparse
import csv
import json
import random
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.data_contracts import (
    DataClassification,
    Dataset,
    DatasetVersion,
    Provenance,
)
from app.osm_import import haversine_km
from app.persistence import (
    Base,
    DatasetRow,
    DatasetVersionRow,
    RunEventRow,
    SectionRow,
    StationRow,
    TrainRouteLegRow,
    TrainRunInstanceRow,
    TrainTemplateRow,
    TrainTemplateStopRow,
    create_database_engine,
    dataset_version_id,
    line_string_wkt,
)
from app.radar_contracts import (
    DataProvenance,
    RunEvent,
    TrainCategory,
    TrainRouteLeg,
    TrainRunInstance,
    TrainTemplate,
    TrainTemplateStop,
    load_radar_schedule_bundle,
)
from app.radar_engine import IST

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "local" / "railify-national.db"
DEFAULT_DUAL_SCHEDULES = PROJECT_ROOT / "data" / "phase2" / "dual-corridor-schedules.v1.json"
DEFAULT_SUMMARY_PATH = PROJECT_ROOT / "data" / "local" / "national-schedules-report.json"

REFERENCE_TIME = datetime(2026, 7, 2, 14, 30, 0, tzinfo=IST)

CATEGORY_SPECS: list[tuple[TrainCategory, str, str, float, float]] = [
    ("vande_bharat", "EMU-16", "saffron_white", 0.015, 88.0),
    ("rajdhani", "LHB-22", "crimson_rajdhani", 0.015, 82.0),
    ("shatabdi", "LHB-18", "utkrisht_blue", 0.015, 80.0),
    ("duronto", "LHB-22", "utkrisht_blue", 0.015, 76.0),
    ("superfast", "LHB-22", "utkrisht_blue", 0.24, 62.0),
    ("express", "ICF-20", "utkrisht_blue", 0.35, 52.0),
    ("memu", "MEMU-12", "memu_silver_blue", 0.20, 44.0),
    ("passenger", "ICF-14", "memu_silver_blue", 0.15, 38.0),
]


def _pick_category(rng: random.Random) -> tuple[TrainCategory, str, str, float]:
    r = rng.random()
    acc = 0.0
    for cat, rake, livery, weight, speed in CATEGORY_SPECS:
        acc += weight
        if r <= acc:
            return cat, rake, livery, speed
    return "express", "ICF-20", "utkrisht_blue", 52.0


def _parse_hhmm_to_min(raw: str) -> int | None:
    text = raw.strip()
    if not text or text.lower() in {"none", "null", "source", "dest"}:
        return None
    parts = text.split(":")
    if len(parts) >= 2:
        return int(parts[0]) * 60 + int(parts[1])
    return int(float(text))


def import_real_timetable_dump(
    input_path: Path,
    stations_by_code: dict[str, tuple[float, float]],
    adj: dict[str, list[tuple[str, str, float, list[tuple[float, float]]]]],
    graph_checksum: str,
) -> tuple[
    list[TrainTemplate],
    list[TrainTemplateStop],
    list[TrainRouteLeg],
    list[TrainRunInstance],
    list[RunEvent],
]:
    """Canonical importer for standard open Indian Railways JSON/CSV schedule dumps."""

    if not input_path.is_file():
        raise FileNotFoundError(f"Real timetable input not found: {input_path}")

    prov = Provenance(
        source_name=f"Open Indian Railways Timetable ({input_path.name})",
        source_url="https://indianrailways.gov.in/",  # type: ignore[arg-type]
        license="OGDL-India",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="canonical open timetable import tagged real_timetable",
    )

    raw_trains: dict[str, dict[str, Any]] = {}
    if input_path.suffix.lower() == ".json":
        payload = json.loads(input_path.read_text(encoding="utf-8"))
        records = payload if isinstance(payload, list) else payload.get("trains", [])
        for rec in records:
            num = str(rec.get("train_number", "")).strip().zfill(5)
            if len(num) == 5 and num.isdigit():
                raw_trains[num] = rec
    elif input_path.suffix.lower() == ".csv":
        grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
        with input_path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                num = str(row.get("train_number", "")).strip().zfill(5)
                if len(num) == 5 and num.isdigit():
                    grouped[num].append(row)
        for num, rows in grouped.items():
            rows.sort(key=lambda r: int(r.get("seq", 0)))
            raw_trains[num] = {
                "train_number": num,
                "name": rows[0].get("train_name") or f"Train {num}",
                "category": rows[0].get("category") or "express",
                "stops": rows,
            }
    else:
        raise ValueError(f"Unsupported schedule format: {input_path.suffix}")

    templates: list[TrainTemplate] = []
    stops_out: list[TrainTemplateStop] = []
    legs_out: list[TrainRouteLeg] = []
    runs_out: list[TrainRunInstance] = []
    events_out: list[RunEvent] = []

    sec_lookup: dict[tuple[str, str], tuple[str, float, list[tuple[float, float]]]] = {}
    for u, nbrs in adj.items():
        for v, sid, dist_km, coords in nbrs:
            sec_lookup[(u, v)] = (sid, dist_km, coords)

    for num, rec in sorted(raw_trains.items()):
        raw_stops = rec.get("stops", [])
        valid_stops = [
            s
            for s in raw_stops
            if str(s.get("station_code", "")).strip().upper() in stations_by_code
        ]
        if len(valid_stops) < 2:
            continue

        cat = str(rec.get("category", "express")).lower()
        if cat not in {c[0] for c in CATEGORY_SPECS}:
            cat = "express"

        t_stops: list[TrainTemplateStop] = []
        cum_km = 0.0
        prev_day_off = 0
        for idx, rs in enumerate(valid_stops, start=1):
            code = str(rs["station_code"]).strip().upper()
            arr_m = _parse_hhmm_to_min(str(rs.get("arr_offset_min") or rs.get("arrival") or ""))
            dep_m = _parse_hhmm_to_min(str(rs.get("dep_offset_min") or rs.get("departure") or ""))
            if arr_m is None and dep_m is None:
                arr_m = prev_day_off + 20
                dep_m = arr_m + 2
            if arr_m is not None and arr_m < prev_day_off:
                arr_m += 1440
            if dep_m is not None and dep_m < (arr_m if arr_m is not None else prev_day_off):
                dep_m += 1440
            prev_day_off = dep_m if dep_m is not None else (arr_m or prev_day_off)
            if idx > 1:
                prev_code = t_stops[-1].station_code
                direct = sec_lookup.get((prev_code, code))
                if direct:
                    cum_km += direct[1]
                else:
                    lon1, lat1 = stations_by_code[prev_code]
                    lon2, lat2 = stations_by_code[code]
                    cum_km += max(haversine_km(lat1, lon1, lat2, lon2), 0.5)
            t_stops.append(
                TrainTemplateStop(
                    train_number=num,
                    seq=idx,
                    station_code=code,
                    is_halt=True,
                    arr_offset_min=arr_m,
                    dep_offset_min=dep_m,
                    min_halt_min=(
                        2 if arr_m is not None and dep_m is not None and dep_m > arr_m else 0
                    ),
                    dist_km=round(cum_km, 2),
                )
            )

        templates.append(
            TrainTemplate(
                train_number=num,
                name=str(rec.get("name") or f"Train {num}"),
                category=cat,  # type: ignore[arg-type]
                rake_type="LHB-20",
                livery="utkrisht_blue",
                run_days_bitmask=127,
                origin_code=t_stops[0].station_code,
                destination_code=t_stops[-1].station_code,
                corridor_3d_ready=False,
                valid_from="2026-01-01",
                data_provenance="real_timetable",
                provenance=prov,
            )
        )
        stops_out.extend(t_stops)
        for s1, s2 in zip(t_stops, t_stops[1:], strict=False):
            direct = sec_lookup.get((s1.station_code, s2.station_code))
            if direct:
                sid, _d, coords = direct
                sids = [sid]
            else:
                sids = [f"section:{s1.station_code}-{s2.station_code}"]
                coords = [stations_by_code[s1.station_code], stations_by_code[s2.station_code]]
            legs_out.append(
                TrainRouteLeg(
                    train_number=num,
                    from_seq=s1.seq,
                    to_seq=s2.seq,
                    from_code=s1.station_code,
                    to_code=s2.station_code,
                    section_ids=sids,
                    start_cum_km=s1.dist_km,
                    end_cum_km=max(s2.dist_km, s1.dist_km + 0.5),
                    coordinates=coords,
                    vertex_cum_km=[s1.dist_km, max(s2.dist_km, s1.dist_km + 0.5)],
                    graph_checksum=graph_checksum,
                )
            )
        runs_out.append(
            TrainRunInstance(
                train_number=num,
                start_date_ist="2026-07-02",
                status="running",
                last_station_code=t_stops[0].station_code,
                last_event_at=REFERENCE_TIME.isoformat(),
                delay_min=0,
                confidence_tier="schedule_estimated",
                uncertainty_km=4.0,
                source="real_timetable_import",
                updated_at=REFERENCE_TIME.isoformat(),
            )
        )

    return templates, stops_out, legs_out, runs_out, events_out


def generate_synthetic_scale_fixture(
    stations_by_code: dict[str, tuple[float, float]],
    adj: dict[str, list[tuple[str, str, float, list[tuple[float, float]]]]],
    graph_checksum: str,
    *,
    target_trains: int = 12_400,
    excluded_numbers: set[str] | None = None,
    seed: int = 20260702,
) -> tuple[
    list[TrainTemplate],
    list[TrainTemplateStop],
    list[TrainRouteLeg],
    list[TrainRunInstance],
    list[RunEvent],
]:
    """Generate deterministic national synthetic_scale_fixture across real OSM sections."""

    rng = random.Random(seed)
    excluded = excluded_numbers or set()

    # Keep only connected stations with at least 1 outgoing edge
    connected_codes = sorted(code for code, nbrs in adj.items() if nbrs)
    hub_codes = sorted(code for code in connected_codes if len(adj[code]) >= 3)
    if not hub_codes:
        hub_codes = connected_codes

    prov = Provenance(
        source_name="Railify Synthetic Scale Benchmark Fixture (real OSM national graph)",
        source_url="https://download.geofabrik.de/asia/india.html",  # type: ignore[arg-type]
        license="ODbL-1.0 + Apache-2.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="synthetic_scale_fixture for national performance benchmarking only",
    )

    templates: list[TrainTemplate] = []
    stops_out: list[TrainTemplateStop] = []
    legs_out: list[TrainRouteLeg] = []
    runs_out: list[TrainRunInstance] = []
    events_out: list[RunEvent] = []

    ref_min_of_day = REFERENCE_TIME.hour * 60 + REFERENCE_TIME.minute  # 870

    generated = 0
    num_cursor = 10_000
    while generated < target_trains:
        num = f"{num_cursor:05d}"
        num_cursor += 1
        if num in excluded:
            continue
        if num_cursor > 99_999:
            break

        cat, rake, livery, avg_kmh = _pick_category(rng)
        is_flagship = cat in {"vande_bharat", "rajdhani", "shatabdi", "duronto"}

        start_code = rng.choice(hub_codes if is_flagship else connected_codes)
        num_legs = rng.randint(8, 16) if is_flagship else rng.randint(5, 12)

        # Momentum-guided corridor walk on the real OSM graph
        path_codes: list[str] = [start_code]
        path_sections: list[tuple[str, float, list[tuple[float, float]]]] = []
        visited_in_train = {start_code}
        prev_vec: tuple[float, float] | None = None

        curr = start_code
        for _ in range(num_legs):
            nbrs = [n for n in adj[curr] if n[0] not in visited_in_train]
            if not nbrs:
                break
            if prev_vec is not None and len(nbrs) > 1:
                cx, cy = stations_by_code[curr]
                scored: list[tuple[float, tuple[str, str, float, list[tuple[float, float]]]]] = []
                for item in nbrs:
                    nx, ny = stations_by_code[item[0]]
                    dx, dy = nx - cx, ny - cy
                    mag = (dx * dx + dy * dy) ** 0.5 or 1e-6
                    dot = (prev_vec[0] * dx + prev_vec[1] * dy) / mag
                    scored.append((dot + rng.uniform(-0.25, 0.25), item))
                scored.sort(key=lambda x: x[0], reverse=True)
                chosen = scored[0][1]
            else:
                chosen = rng.choice(nbrs)

            nxt, sid, dist_km, coords = chosen
            cx, cy = stations_by_code[curr]
            nx, ny = stations_by_code[nxt]
            mag = ((nx - cx) ** 2 + (ny - cy) ** 2) ** 0.5 or 1e-6
            prev_vec = ((nx - cx) / mag, (ny - cy) / mag)

            path_codes.append(nxt)
            path_sections.append((sid, dist_km, coords))
            visited_in_train.add(nxt)
            curr = nxt

        if len(path_codes) < 3:
            continue

        # Schedule departures so ~3,500 (~28%) are concurrently active at 14:30 IST
        # Total journey ~180 to 420 min -> ~28% of 1440 min day gives ~3,500 concurrent active runs
        if rng.random() < 0.30:
            # Active right now window: start between ref - dur + 15 and ref - 15
            dep_min = ref_min_of_day - rng.randint(15, 210)
            if dep_min < 0:
                start_date = "2026-07-01"
                dep_min += 1440
            else:
                start_date = "2026-07-02"
        else:
            dep_min = rng.randint(0, 1439)
            start_date = "2026-07-02"

        t_stops: list[TrainTemplateStop] = []
        cum_km = 0.0
        curr_min = dep_min
        for idx, code in enumerate(path_codes):
            seq = idx + 1
            if idx == 0:
                t_stops.append(
                    TrainTemplateStop(
                        train_number=num,
                        seq=seq,
                        station_code=code,
                        is_halt=True,
                        arr_offset_min=None,
                        dep_offset_min=curr_min,
                        min_halt_min=0,
                        dist_km=0.0,
                    )
                )
            else:
                sid, dist_km, coords = path_sections[idx - 1]
                leg_min = max(6, round((dist_km / avg_kmh) * 60.0))
                arr_min = curr_min + leg_min
                is_last = idx == len(path_codes) - 1
                halt_min = 0 if is_last else rng.choice([2, 2, 3, 5])
                t_stops.append(
                    TrainTemplateStop(
                        train_number=num,
                        seq=seq,
                        station_code=code,
                        is_halt=True,
                        arr_offset_min=arr_min,
                        dep_offset_min=None if is_last else arr_min + halt_min,
                        min_halt_min=0 if is_last else min(2, halt_min),
                        dist_km=round(cum_km + dist_km, 3),
                    )
                )

                # Build leg geometry
                vertex_cum = [round(cum_km, 4)]
                run_km = cum_km
                for pt_a, pt_b in zip(coords, coords[1:], strict=False):
                    run_km += haversine_km(pt_a[1], pt_a[0], pt_b[1], pt_b[0])
                    vertex_cum.append(round(run_km, 4))
                if vertex_cum[-1] <= cum_km:
                    vertex_cum[-1] = round(cum_km + max(dist_km, 0.5), 4)
                    run_km = vertex_cum[-1]

                legs_out.append(
                    TrainRouteLeg(
                        train_number=num,
                        from_seq=seq - 1,
                        to_seq=seq,
                        from_code=path_codes[idx - 1],
                        to_code=code,
                        section_ids=[sid],
                        start_cum_km=round(cum_km, 4),
                        end_cum_km=round(run_km, 4),
                        coordinates=coords,
                        vertex_cum_km=vertex_cum,
                        graph_checksum=graph_checksum,
                    )
                )
                cum_km = run_km
                curr_min = arr_min + halt_min

        # Inject realistic delay distribution: ~68% on-time/<=5m, ~25% 6-25m, ~7% 26-75m
        roll = rng.random()
        if roll < 0.68:
            delay_min = rng.randint(0, 4)
        elif roll < 0.93:
            delay_min = rng.randint(6, 25)
        else:
            delay_min = rng.randint(26, 75)

        start_day_dt = datetime.fromisoformat(f"{start_date}T00:00:00+05:30")
        ev_station = t_stops[0].station_code
        ev_min = t_stops[0].dep_offset_min or dep_min
        ev_dt = start_day_dt + timedelta(minutes=ev_min + delay_min)
        conf_tier = "live_anchored" if delay_min >= 15 and rng.random() < 0.5 else "delay_adjusted"

        templates.append(
            TrainTemplate(
                train_number=num,
                name=f"{path_codes[0]} - {path_codes[-1]} {cat.replace('_', ' ').title()}",
                category=cat,
                rake_type=rake,
                livery=livery,
                run_days_bitmask=127,
                origin_code=path_codes[0],
                destination_code=path_codes[-1],
                corridor_3d_ready=False,
                valid_from="2026-01-01",
                data_provenance="synthetic_scale_fixture",
                provenance=prov,
            )
        )
        stops_out.extend(t_stops)
        runs_out.append(
            TrainRunInstance(
                train_number=num,
                start_date_ist=start_date,
                status="running",
                last_station_code=ev_station,
                last_event_at=ev_dt.isoformat(),
                delay_min=delay_min,
                confidence_tier=conf_tier if delay_min > 0 else "schedule_estimated",
                uncertainty_km=0.5 if conf_tier == "live_anchored" else 2.5,
                source="synthetic_scale_benchmark",
                updated_at=REFERENCE_TIME.isoformat(),
            )
        )
        if delay_min > 0:
            events_out.append(
                RunEvent(
                    id=f"ev:{num}:{start_date}:1",
                    train_number=num,
                    start_date_ist=start_date,
                    station_code=ev_station,
                    event_type="dep",
                    observed_at=ev_dt.isoformat(),
                    delay_min=delay_min,
                    source="synthetic_scale_benchmark",
                    confidence="synthetic_benchmark",
                )
            )

        generated += 1

    return templates, stops_out, legs_out, runs_out, events_out


def persist_schedules_sqlite(
    db_path: Path,
    templates: list[TrainTemplate],
    stops: list[TrainTemplateStop],
    legs: list[TrainRouteLeg],
    runs: list[TrainRunInstance],
    events: list[RunEvent],
    *,
    dataset_id: str = "railify-national-schedules-v1",
    dataset_version: str = "1.0.0",
    data_provenance: DataProvenance = "synthetic_scale_fixture",
) -> None:
    """Persist templates, stops, route legs, run instances, and events to indexed SQLite tables."""

    engine = create_database_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)

    ver_id = dataset_version_id(dataset_id, dataset_version)
    sched_ds = DatasetVersion(
        dataset=Dataset(id=dataset_id, name="Railify National Schedules"),
        version=dataset_version,
        classification=DataClassification.DERIVED,
        synthetic=(data_provenance != "real_timetable"),
        provenance=templates[0].provenance,
    )

    with Session(engine) as session, session.begin():
        session.execute(delete(RunEventRow))
        session.execute(delete(TrainRunInstanceRow))
        session.execute(delete(TrainRouteLegRow))
        session.execute(delete(TrainTemplateStopRow))
        session.execute(delete(TrainTemplateRow))

        if session.get(DatasetRow, dataset_id) is None:
            session.add(DatasetRow(id=dataset_id, name=sched_ds.dataset.name))
            session.flush()
        if session.get(DatasetVersionRow, ver_id) is None:
            session.add(
                DatasetVersionRow(
                    id=ver_id,
                    dataset_id=dataset_id,
                    version=dataset_version,
                    classification=sched_ds.classification.value,
                    synthetic=sched_ds.synthetic,
                    content_hash=f"schedules-{dataset_id}-{dataset_version}".ljust(64, "0")[:64],
                    source_name=sched_ds.provenance.source_name,
                    source_url=str(sched_ds.provenance.source_url),
                    license=sched_ds.provenance.license,
                    retrieved_at=sched_ds.provenance.retrieved_at,
                    confidence=sched_ds.provenance.confidence,
                )
            )
            session.flush()

        session.bulk_insert_mappings(
            TrainTemplateRow,  # type: ignore[arg-type]
            [
                {
                    "train_number": t.train_number,
                    "name": t.name,
                    "category": t.category,
                    "rake_type": t.rake_type,
                    "livery": t.livery,
                    "run_days_bitmask": t.run_days_bitmask,
                    "origin_code": t.origin_code,
                    "destination_code": t.destination_code,
                    "corridor_3d_ready": t.corridor_3d_ready,
                    "valid_from": t.valid_from,
                    "valid_to": t.valid_to,
                    "source_dataset_version_id": ver_id,
                    "data_provenance": t.data_provenance,
                    "provenance_json": json.dumps(t.provenance.model_dump(mode="json")),
                }
                for t in templates
            ],
        )
        session.bulk_insert_mappings(
            TrainTemplateStopRow,  # type: ignore[arg-type]
            [s.model_dump() for s in stops],
        )
        session.bulk_insert_mappings(
            TrainRouteLegRow,  # type: ignore[arg-type]
            [
                {
                    "train_number": leg.train_number,
                    "from_seq": leg.from_seq,
                    "to_seq": leg.to_seq,
                    "from_code": leg.from_code,
                    "to_code": leg.to_code,
                    "section_ids_json": json.dumps(leg.section_ids),
                    "start_cum_km": leg.start_cum_km,
                    "end_cum_km": leg.end_cum_km,
                    "geom": line_string_wkt(leg.coordinates),
                    "vertex_cum_km_json": json.dumps(leg.vertex_cum_km),
                    "graph_checksum": leg.graph_checksum,
                }
                for leg in legs
            ],
        )
        session.bulk_insert_mappings(
            TrainRunInstanceRow,  # type: ignore[arg-type]
            [
                {
                    "train_number": r.train_number,
                    "start_date_ist": r.start_date_ist,
                    "status": r.status,
                    "last_station_code": r.last_station_code,
                    "last_event_at": r.last_event_at,
                    "delay_min": r.delay_min,
                    "confidence_tier": r.confidence_tier,
                    "uncertainty_km": r.uncertainty_km,
                    "position_basis_json": "{}",
                    "source": r.source,
                    "updated_at": r.updated_at,
                }
                for r in runs
            ],
        )
        session.bulk_insert_mappings(
            RunEventRow,  # type: ignore[arg-type]
            [
                {
                    "id": ev.id,
                    "train_number": ev.train_number,
                    "start_date_ist": ev.start_date_ist,
                    "station_code": ev.station_code,
                    "event_type": ev.event_type,
                    "observed_at": ev.observed_at,
                    "observed_bucket": None,
                    "delay_min": ev.delay_min,
                    "source": ev.source,
                    "confidence": ev.confidence,
                }
                for ev in events
            ],
        )
    engine.dispose()


def build_national_schedules(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    dual_schedules_path: Path = DEFAULT_DUAL_SCHEDULES,
    real_input_path: Path | None = None,
    summary_path: Path = DEFAULT_SUMMARY_PATH,
    target_synthetic_trains: int = 12_400,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    engine = create_database_engine(f"sqlite:///{db_path}")
    stations_by_code: dict[str, tuple[float, float]] = {}
    adj: dict[str, list[tuple[str, str, float, list[tuple[float, float]]]]] = defaultdict(list)

    with Session(engine) as session:
        ver_row = session.scalars(
            select(DatasetVersionRow).where(
                DatasetVersionRow.dataset_id == "railify-india-national-v1"
            )
        ).first()
        if ver_row is None:
            raise RuntimeError(
                "National network not found in DB; run build_national_corridors.py first"
            )
        ver_id = ver_row.id
        graph_checksum = ver_row.content_hash
        for st in session.scalars(
            select(StationRow).where(StationRow.dataset_version_id == ver_id)
        ):
            stations_by_code[st.code] = (st.longitude, st.latitude)
        for sec in session.scalars(
            select(SectionRow).where(SectionRow.dataset_version_id == ver_id)
        ):
            coords = [tuple(pt) for pt in json.loads(sec.coordinates_json)]
            adj[sec.from_code].append((sec.to_code, sec.section_id, sec.distance_km, coords))
            adj[sec.to_code].append(
                (sec.from_code, sec.section_id, sec.distance_km, list(reversed(coords)))
            )
    engine.dispose()

    templates: list[TrainTemplate] = []
    stops: list[TrainTemplateStop] = []
    legs: list[TrainRouteLeg] = []
    runs: list[TrainRunInstance] = []
    events: list[RunEvent] = []
    seen_numbers: set[str] = set()

    # 1. Preserve verified dual-corridor real schedules if stations exist in national graph
    if dual_schedules_path.is_file():
        dual = load_radar_schedule_bundle(dual_schedules_path)
        for t in dual.templates:
            t_stops = [s for s in dual.stops if s.train_number == t.train_number]
            if all(s.station_code in stations_by_code for s in t_stops):
                templates.append(t.model_copy(update={"data_provenance": "real_timetable"}))
                stops.extend(t_stops)
                legs.extend(
                    leg.model_copy(update={"graph_checksum": graph_checksum})
                    for leg in dual.route_legs
                    if leg.train_number == t.train_number
                )
                runs.extend(r for r in dual.run_instances if r.train_number == t.train_number)
                events.extend(ev for ev in dual.run_events if ev.train_number == t.train_number)
                seen_numbers.add(t.train_number)

    # 2. Optional canonical real timetable import
    if real_input_path is not None:
        rt, rs, rl, rr, re_ = import_real_timetable_dump(
            real_input_path, stations_by_code, adj, graph_checksum
        )
        for t in rt:
            if t.train_number not in seen_numbers:
                templates.append(t)
                seen_numbers.add(t.train_number)
        stops.extend(s for s in rs if s.train_number in seen_numbers)
        legs.extend(leg for leg in rl if leg.train_number in seen_numbers)
        runs.extend(r for r in rr if r.train_number in seen_numbers)
        events.extend(ev for ev in re_ if ev.train_number in seen_numbers)

    # 3. Deterministic synthetic_scale_fixture up to target_synthetic_trains
    remaining = max(0, target_synthetic_trains - len(templates))
    if remaining > 0:
        st_t, st_s, st_l, st_r, st_e = generate_synthetic_scale_fixture(
            stations_by_code,
            adj,
            graph_checksum,
            target_trains=remaining,
            excluded_numbers=seen_numbers,
        )
        templates.extend(st_t)
        stops.extend(st_s)
        legs.extend(st_l)
        runs.extend(st_r)
        events.extend(st_e)

    provs = {t.data_provenance for t in templates}
    overall_prov: DataProvenance = (
        "real_timetable"
        if provs == {"real_timetable"}
        else ("synthetic_scale_fixture" if provs == {"synthetic_scale_fixture"} else "mixed")
    )

    persist_schedules_sqlite(
        db_path,
        templates,
        stops,
        legs,
        runs,
        events,
        data_provenance=overall_prov,
    )

    summary = {
        "data_provenance": overall_prov,
        "real_timetable_trains": sum(1 for t in templates if t.data_provenance == "real_timetable"),
        "synthetic_scale_fixture_trains": sum(
            1 for t in templates if t.data_provenance == "synthetic_scale_fixture"
        ),
        "total_templates": len(templates),
        "total_stops": len(stops),
        "total_route_legs": len(legs),
        "total_run_instances": len(runs),
        "total_run_events": len(events),
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "generated_at": datetime.now(UTC).isoformat(),
    }
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--real-input", type=Path, default=None)
    parser.add_argument("--target-trains", type=int, default=12_400)
    args = parser.parse_args()

    summary = build_national_schedules(
        db_path=args.db,
        real_input_path=args.real_input,
        target_synthetic_trains=args.target_trains,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
