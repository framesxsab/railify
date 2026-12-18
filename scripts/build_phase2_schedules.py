"""Generate Phase 2 dual-corridor schedule, leg-geometry, run-instance, and event bundle."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import AnyHttpUrl

from app.data_contracts import Provenance, load_bundle
from app.graph_intelligence import GraphIntelligence
from app.graph_snapshots import load_graph_snapshot
from app.osm_import import haversine_km
from app.radar_contracts import (
    RadarScheduleBundle,
    RunEvent,
    TrainRouteLeg,
    TrainRunInstance,
    TrainTemplate,
    TrainTemplateStop,
)
from app.radar_engine import IST

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_PATH = PROJECT_ROOT / "data" / "phase2" / "dual-corridor.v1.json"
SNAPSHOT_PATH = PROJECT_ROOT / "data" / "builds" / "dual-corridor.graph.v1.json"
OUT_SCHEDULES = PROJECT_ROOT / "data" / "phase2" / "dual-corridor-schedules.v1.json"

REFERENCE_TIME = datetime(2026, 7, 2, 14, 30, 0, tzinfo=IST)


def _prov() -> Provenance:
    return Provenance(
        source_name="Railify Phase 2 Dual-Corridor Schedule Baseline",
        source_url=AnyHttpUrl("https://www.openstreetmap.org/copyright"),
        license="ODbL-1.0 + CC0-1.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence=(
            "OSM-snapped corridor route legs with illustrative timetable & causal run events"
        ),
    )


def _build_leg(
    train_number: str,
    from_stop: TrainTemplateStop,
    to_stop: TrainTemplateStop,
    gi: GraphIntelligence,
    sections_by_id: dict[str, tuple[str, str, list[tuple[float, float]]]],
    graph_checksum: str,
    start_cum_km: float,
) -> tuple[TrainRouteLeg, float]:
    route = gi.routes(from_stop.station_code, to_stop.station_code, alternatives=1)[0]
    section_ids: list[str] = []
    coords: list[tuple[float, float]] = []
    for step in route.steps:
        section_ids.append(step.section_id)
        f_code, _t_code, raw_coords = sections_by_id[step.section_id]
        ordered = raw_coords if f_code == step.from_code else list(reversed(raw_coords))
        for pt in ordered:
            if not coords or coords[-1] != pt:
                coords.append(pt)

    vertex_cum_km = [start_cum_km]
    running_km = start_cum_km
    for prev_pt, curr_pt in zip(coords, coords[1:], strict=False):
        running_km += haversine_km(prev_pt[1], prev_pt[0], curr_pt[1], curr_pt[0])
        vertex_cum_km.append(round(running_km, 4))

    if vertex_cum_km[-1] <= start_cum_km:
        vertex_cum_km[-1] = round(start_cum_km + max(route.distance_km, 0.5), 4)
        running_km = vertex_cum_km[-1]

    leg = TrainRouteLeg(
        train_number=train_number,
        from_seq=from_stop.seq,
        to_seq=to_stop.seq,
        from_code=from_stop.station_code,
        to_code=to_stop.station_code,
        section_ids=section_ids,
        start_cum_km=round(start_cum_km, 4),
        end_cum_km=round(running_km, 4),
        coordinates=coords,
        vertex_cum_km=vertex_cum_km,
        graph_checksum=graph_checksum,
    )
    return leg, running_km


def main() -> None:
    bundle = load_bundle(BUNDLE_PATH)
    snapshot = load_graph_snapshot(SNAPSHOT_PATH)
    gi = GraphIntelligence(snapshot)
    graph_checksum = snapshot.manifest.graph_checksum
    sections_by_id = {
        sec.id: (sec.from_code, sec.to_code, list(sec.geometry.coordinates))
        for sec in bundle.sections
    }

    prov = _prov()
    templates = [
        TrainTemplate(
            train_number="22436",
            name="New Delhi - Prayagraj Vande Bharat",
            category="vande_bharat",
            rake_type="EMU-16",
            livery="saffron_white",
            run_days_bitmask=127,
            origin_code="NDLS",
            destination_code="PRYJ",
            corridor_3d_ready=False,
            valid_from="2026-01-01",
            provenance=prov,
        ),
        TrainTemplate(
            train_number="12302",
            name="New Delhi - Prayagraj Rajdhani",
            category="rajdhani",
            rake_type="LHB-22",
            livery="crimson_rajdhani",
            run_days_bitmask=127,
            origin_code="NDLS",
            destination_code="PRYJ",
            corridor_3d_ready=False,
            valid_from="2026-01-01",
            provenance=prov,
        ),
        TrainTemplate(
            train_number="12560",
            name="Shiv Ganga Superfast Express",
            category="superfast",
            rake_type="LHB-22",
            livery="utkrisht_blue",
            run_days_bitmask=127,
            origin_code="NDLS",
            destination_code="PRYJ",
            corridor_3d_ready=False,
            valid_from="2026-01-01",
            provenance=prov,
        ),
        TrainTemplate(
            train_number="04182",
            name="Kanpur - Prayagraj MEMU",
            category="memu",
            rake_type="MEMU-12",
            livery="memu_silver_blue",
            run_days_bitmask=127,
            origin_code="CNB",
            destination_code="PRYJ",
            corridor_3d_ready=False,
            valid_from="2026-01-01",
            provenance=prov,
        ),
        TrainTemplate(
            train_number="26401",
            name="Katra - Srinagar USBRL Vande Bharat",
            category="vande_bharat",
            rake_type="EMU-8",
            livery="saffron_white",
            run_days_bitmask=127,
            origin_code="SVDK",
            destination_code="SINA",
            corridor_3d_ready=True,
            valid_from="2026-01-01",
            provenance=prov,
        ),
        TrainTemplate(
            train_number="14612",
            name="Kashmir Valley Vistadome Express",
            category="express",
            rake_type="LHB-16",
            livery="vistadome_green",
            run_days_bitmask=127,
            origin_code="SINA",
            destination_code="SVDK",
            corridor_3d_ready=True,
            valid_from="2026-01-01",
            provenance=prov,
        ),
        TrainTemplate(
            train_number="12004",
            name="New Delhi - Prayagraj Swarna Shatabdi",
            category="shatabdi",
            rake_type="LHB-18",
            livery="utkrisht_blue",
            run_days_bitmask=127,
            origin_code="NDLS",
            destination_code="PRYJ",
            corridor_3d_ready=False,
            valid_from="2026-01-01",
            provenance=prov,
        ),
    ]

    # Stop tables: (train_number, [(code, is_halt, arr_off, dep_off, min_halt)])
    raw_stop_specs: dict[str, list[tuple[str, bool, int | None, int | None, int]]] = {
        "22436": [
            ("NDLS", True, None, 600, 0),    # 10:00
            ("CSB", False, 604, 604, 0),     # 10:04 pass
            ("GZB", False, 624, 624, 0),     # 10:24 pass
            ("ALJN", False, 705, 705, 0),    # 11:45 pass
            ("TDL", False, 755, 755, 0),     # 12:35 pass
            ("ETW", False, 805, 805, 0),     # 13:25 pass
            ("CNB", True, 855, 862, 3),      # 14:15 - 14:22
            ("FTP", False, 905, 905, 0),     # 15:05 pass
            ("PRYJ", True, 975, None, 0),    # 16:15
        ],
        "12302": [
            # Multi-day midnight-crossing trunk timing (Day 0 21:00 -> Day 1 05:30)
            ("NDLS", True, None, 1260, 0),   # Day 0 21:00
            ("GZB", False, 1288, 1288, 0),
            ("ALJN", False, 1375, 1375, 0),
            ("TDL", False, 1435, 1435, 0),   # Day 0 23:55
            ("ETW", False, 1495, 1495, 0),   # Day 1 00:55
            ("CNB", True, 1590, 1600, 3),    # Day 1 02:30 - 02:40
            ("FTP", False, 1650, 1650, 0),
            ("PRYJ", True, 1740, None, 0),   # Day 1 05:00
        ],
        "12560": [
            ("NDLS", True, None, 480, 0),    # 08:00
            ("GZB", True, 508, 510, 2),
            ("ALJN", True, 595, 598, 2),
            ("TDL", True, 660, 665, 2),
            ("ETW", True, 725, 727, 2),
            ("CNB", True, 830, 840, 3),      # 13:50 - 14:00
            ("FTP", True, 892, 894, 2),
            ("PRYJ", True, 980, None, 0),    # 16:20
        ],
        "04182": [
            ("CNB", True, None, 810, 0),     # 13:30
            ("FTP", True, 875, 877, 2),      # 14:35 - 14:37
            ("PRYJ", True, 965, None, 0),    # 16:05
        ],
        "26401": [
            ("SVDK", True, None, 810, 0),    # 13:30
            ("REAI", True, 845, 848, 2),     # 14:05 - 14:08 (crosses Chenab Bridge to SMBR)
            ("SMBR", False, 890, 890, 0),    # 14:50 pass
            ("BAHL", True, 920, 924, 2),     # 15:20 - 15:24
            ("QG", True, 945, 947, 2),
            ("ANT", True, 970, 972, 2),
            ("ATPA", False, 992, 992, 0),
            ("SINA", True, 1015, None, 0),   # 16:55
        ],
        "14612": [
            ("SINA", True, None, 760, 0),    # 12:40
            ("ATPA", True, 785, 787, 2),
            ("ANT", True, 812, 814, 2),
            ("QG", True, 840, 842, 2),
            ("BAHL", True, 865, 872, 3),     # 14:25 - 14:32
            ("SMBR", True, 902, 904, 2),
            ("REAI", True, 948, 950, 2),     # crosses Chenab Bridge from SMBR
            ("SVDK", True, 985, None, 0),    # 16:25
        ],
        "12004": [
            ("NDLS", True, None, 540, 0),    # 09:00 (no live anchor -> historical prior)
            ("GZB", False, 566, 566, 0),
            ("ALJN", False, 650, 650, 0),
            ("TDL", False, 705, 705, 0),
            ("ETW", False, 760, 760, 0),
            ("CNB", True, 825, 830, 3),      # 13:45 - 13:50
            ("FTP", False, 875, 875, 0),     # 14:35 pass
            ("PRYJ", True, 945, None, 0),    # 15:45
        ],
    }

    all_stops: list[TrainTemplateStop] = []
    all_legs: list[TrainRouteLeg] = []

    for train_number, stop_defs in raw_stop_specs.items():
        train_stops: list[TrainTemplateStop] = []
        cum_km = 0.0
        for seq_idx, (code, is_halt, arr_off, dep_off, min_halt) in enumerate(stop_defs, start=1):
            if seq_idx > 1:
                prev_code = stop_defs[seq_idx - 2][0]
                route = gi.routes(prev_code, code, alternatives=1)[0]
                cum_km = round(cum_km + route.distance_km, 3)
            train_stops.append(
                TrainTemplateStop(
                    train_number=train_number,
                    seq=seq_idx,
                    station_code=code,
                    is_halt=is_halt,
                    arr_offset_min=arr_off,
                    dep_offset_min=dep_off,
                    min_halt_min=min_halt,
                    dist_km=cum_km,
                )
            )
        all_stops.extend(train_stops)

        leg_cum_km = 0.0
        for s_from, s_to in zip(train_stops, train_stops[1:], strict=False):
            leg, leg_cum_km = _build_leg(
                train_number,
                s_from,
                s_to,
                gi,
                sections_by_id,
                graph_checksum,
                leg_cum_km,
            )
            all_legs.append(leg)

    ref_iso = REFERENCE_TIME.isoformat()
    run_instances = [
        TrainRunInstance(
            train_number="22436",
            start_date_ist="2026-07-02",
            status="running",
            last_station_code="CNB",
            last_event_at=(REFERENCE_TIME - timedelta(minutes=8)).isoformat(),
            delay_min=4,
            confidence_tier="live_anchored",
            uncertainty_km=0.7,
            source="junction_board_sweep",
            updated_at=ref_iso,
        ),
        TrainRunInstance(
            train_number="12302",
            start_date_ist="2026-07-01",
            status="completed",
            last_station_code="PRYJ",
            last_event_at="2026-07-02T05:04:00+05:30",
            delay_min=4,
            confidence_tier="live_anchored",
            uncertainty_km=0.3,
            source="junction_board_sweep",
            updated_at="2026-07-02T05:04:00+05:30",
        ),
        TrainRunInstance(
            train_number="12302",
            start_date_ist="2026-07-02",
            status="scheduled",
            delay_min=0,
            confidence_tier="schedule_estimated",
            uncertainty_km=5.0,
            source="schedule_baseline",
            updated_at=ref_iso,
        ),
        TrainRunInstance(
            train_number="12560",
            start_date_ist="2026-07-02",
            status="running",
            last_station_code="CNB",
            last_event_at=(REFERENCE_TIME - timedelta(minutes=22)).isoformat(),
            delay_min=18,
            confidence_tier="delay_adjusted",
            uncertainty_km=4.3,
            source="junction_board_sweep",
            updated_at=ref_iso,
        ),
        TrainRunInstance(
            train_number="04182",
            start_date_ist="2026-07-02",
            status="running",
            last_station_code="CNB",
            last_event_at=(REFERENCE_TIME - timedelta(minutes=55)).isoformat(),
            delay_min=3,
            confidence_tier="delay_adjusted",
            uncertainty_km=2.8,
            source="junction_board_sweep",
            updated_at=ref_iso,
        ),
        TrainRunInstance(
            train_number="26401",
            start_date_ist="2026-07-02",
            status="running",
            last_station_code="REAI",
            last_event_at=(REFERENCE_TIME - timedelta(minutes=10)).isoformat(),
            delay_min=2,
            confidence_tier="live_anchored",
            uncertainty_km=0.8,
            source="junction_board_sweep",
            updated_at=ref_iso,
        ),
        TrainRunInstance(
            train_number="14612",
            start_date_ist="2026-07-02",
            status="running",
            last_station_code="BAHL",
            last_event_at=(REFERENCE_TIME - timedelta(minutes=26)).isoformat(),
            delay_min=11,
            confidence_tier="delay_adjusted",
            uncertainty_km=3.5,
            source="junction_board_sweep",
            updated_at=ref_iso,
        ),
        TrainRunInstance(
            train_number="12004",
            start_date_ist="2026-07-02",
            status="running",
            delay_min=10,
            confidence_tier="historical_estimated",
            uncertainty_km=6.0,
            source="historical_prior",
            updated_at=ref_iso,
        ),
    ]

    run_events = [
        RunEvent(
            id="ev-22436-ndls",
            train_number="22436",
            start_date_ist="2026-07-02",
            station_code="NDLS",
            event_type="dep",
            observed_at="2026-07-02T10:02:00+05:30",
            delay_min=2,
            source="junction_board_sweep",
            confidence="confirmed",
        ),
        RunEvent(
            id="ev-22436-cnb",
            train_number="22436",
            start_date_ist="2026-07-02",
            station_code="CNB",
            event_type="dep",
            observed_at=(REFERENCE_TIME - timedelta(minutes=8)).isoformat(),
            delay_min=4,
            source="junction_board_sweep",
            confidence="confirmed",
        ),
        RunEvent(
            id="ev-12302-0701-cnb",
            train_number="12302",
            start_date_ist="2026-07-01",
            station_code="CNB",
            event_type="arr",
            observed_at="2026-07-02T02:38:00+05:30",
            delay_min=8,
            source="junction_board_sweep",
            confidence="confirmed",
        ),
        RunEvent(
            id="ev-12560-etw",
            train_number="12560",
            start_date_ist="2026-07-02",
            station_code="ETW",
            event_type="dep",
            observed_at="2026-07-02T12:22:00+05:30",
            delay_min=15,
            source="junction_board_sweep",
            confidence="confirmed",
        ),
        RunEvent(
            id="ev-12560-cnb",
            train_number="12560",
            start_date_ist="2026-07-02",
            station_code="CNB",
            event_type="dep",
            observed_at=(REFERENCE_TIME - timedelta(minutes=22)).isoformat(),
            delay_min=18,
            source="junction_board_sweep",
            confidence="confirmed",
        ),
        RunEvent(
            id="ev-04182-cnb",
            train_number="04182",
            start_date_ist="2026-07-02",
            station_code="CNB",
            event_type="dep",
            observed_at=(REFERENCE_TIME - timedelta(minutes=55)).isoformat(),
            delay_min=3,
            source="junction_board_sweep",
            confidence="confirmed",
        ),
        RunEvent(
            id="ev-26401-reai",
            train_number="26401",
            start_date_ist="2026-07-02",
            station_code="REAI",
            event_type="dep",
            observed_at=(REFERENCE_TIME - timedelta(minutes=10)).isoformat(),
            delay_min=2,
            source="junction_board_sweep",
            confidence="confirmed",
        ),
        RunEvent(
            id="ev-14612-bahl",
            train_number="14612",
            start_date_ist="2026-07-02",
            station_code="BAHL",
            event_type="arr",
            observed_at=(REFERENCE_TIME - timedelta(minutes=26)).isoformat(),
            delay_min=11,
            source="junction_board_sweep",
            confidence="confirmed",
        ),
    ]

    # 7 days of historical prior events across CNB-FTP, ETW-CNB, and USBRL corridors
    historical_events: list[RunEvent] = []
    shatabdi_delays = [6, 8, 10, 10, 12, 24]
    for day_offset, delay_val in enumerate(shatabdi_delays, start=1):
        obs_day = REFERENCE_TIME - timedelta(days=day_offset)
        historical_events.append(
            RunEvent(
                id=f"hist-12004-ftp-{day_offset}",
                train_number="12004",
                start_date_ist=obs_day.strftime("%Y-%m-%d"),
                station_code="FTP",
                event_type="pass",
                observed_at=obs_day.replace(hour=14, minute=45).isoformat(),
                delay_min=delay_val,
                source="historical_archive",
                confidence="confirmed",
            )
        )
    for day_offset, delay_val in enumerate([12, 16, 20, 28, 35], start=1):
        obs_day = REFERENCE_TIME - timedelta(days=day_offset)
        historical_events.append(
            RunEvent(
                id=f"hist-12560-ftp-{day_offset}",
                train_number="12560",
                start_date_ist=obs_day.strftime("%Y-%m-%d"),
                station_code="FTP",
                event_type="arr",
                observed_at=obs_day.replace(hour=14, minute=55).isoformat(),
                delay_min=delay_val,
                source="historical_archive",
                confidence="confirmed",
            )
        )
    for day_offset, delay_val in enumerate([1, 2, 4, 5, 8], start=1):
        obs_day = REFERENCE_TIME - timedelta(days=day_offset)
        historical_events.append(
            RunEvent(
                id=f"hist-26401-smbr-{day_offset}",
                train_number="26401",
                start_date_ist=obs_day.strftime("%Y-%m-%d"),
                station_code="SMBR",
                event_type="pass",
                observed_at=obs_day.replace(hour=14, minute=52).isoformat(),
                delay_min=delay_val,
                source="historical_archive",
                confidence="confirmed",
            )
        )

    schedule_bundle = RadarScheduleBundle(
        dataset_id="railify-dual-corridor-schedules-v1",
        dataset_version="1.0.0",
        graph_checksum=graph_checksum,
        reference_time_ist=ref_iso,
        templates=templates,
        stops=all_stops,
        route_legs=all_legs,
        run_instances=run_instances,
        run_events=run_events,
        historical_events=historical_events,
    )
    OUT_SCHEDULES.parent.mkdir(parents=True, exist_ok=True)
    OUT_SCHEDULES.write_text(
        json.dumps(schedule_bundle.model_dump(mode="json"), indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"Wrote {OUT_SCHEDULES}: {len(templates)} templates, "
        f"{len(all_stops)} stops, {len(all_legs)} route legs"
    )


if __name__ == "__main__":
    main()
