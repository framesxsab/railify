from __future__ import annotations

from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect

import app.main as main_module
from app.data_contracts import Provenance
from app.radar_contracts import (
    RadarScheduleBundle,
    RunEvent,
    TrainRouteLeg,
    TrainRunInstance,
    TrainTemplate,
    TrainTemplateStop,
)
from app.radar_engine import IST, RadarEngine, position_at

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _prov() -> Provenance:
    return Provenance(
        source_name="Phase 2 test fixture",
        source_url="https://example.test/radar",
        license="CC0-1.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="deterministic test fixture",
    )


def _sample_template(train_number: str = "12302") -> TrainTemplate:
    return TrainTemplate(
        train_number=train_number,
        name="Howrah Rajdhani",
        category="rajdhani",
        rake_type="LHB-22",
        livery="crimson_rajdhani",
        run_days_bitmask=127,
        origin_code="NDLS",
        destination_code="PRYJ",
        corridor_3d_ready=False,
        valid_from="2026-01-01",
        provenance=_prov(),
    )


def _sample_stops_and_legs(
    train_number: str = "12302",
) -> tuple[list[TrainTemplateStop], dict[tuple[int, int], TrainRouteLeg]]:
    # Day 0 23:30 (1410) -> passing GZB at 00:00 (1440, is_halt=False) ->
    # halt CNB arr 01:00 (1500), dep 01:10 (1510, min_halt_min=3) ->
    # Day 2 01:15 (2955) arrival at PRYJ
    stops = [
        TrainTemplateStop(
            train_number=train_number,
            seq=1,
            station_code="NDLS",
            is_halt=True,
            arr_offset_min=None,
            dep_offset_min=1410,
            min_halt_min=0,
            dist_km=0.0,
        ),
        TrainTemplateStop(
            train_number=train_number,
            seq=2,
            station_code="GZB",
            is_halt=False,
            arr_offset_min=1440,
            dep_offset_min=1440,
            min_halt_min=0,
            dist_km=25.0,
        ),
        TrainTemplateStop(
            train_number=train_number,
            seq=3,
            station_code="CNB",
            is_halt=True,
            arr_offset_min=1500,
            dep_offset_min=1510,
            min_halt_min=3,
            dist_km=435.0,
        ),
        TrainTemplateStop(
            train_number=train_number,
            seq=4,
            station_code="PRYJ",
            is_halt=True,
            arr_offset_min=2955,
            dep_offset_min=None,
            min_halt_min=0,
            dist_km=635.0,
        ),
    ]
    chk = "a" * 64
    legs = {
        (1, 2): TrainRouteLeg(
            train_number=train_number,
            from_seq=1,
            to_seq=2,
            from_code="NDLS",
            to_code="GZB",
            section_ids=["section:NDLS-GZB"],
            start_cum_km=0.0,
            end_cum_km=25.0,
            coordinates=[(77.22, 28.64), (77.32, 28.65), (77.43, 28.65)],
            vertex_cum_km=[0.0, 12.5, 25.0],
            graph_checksum=chk,
        ),
        (2, 3): TrainRouteLeg(
            train_number=train_number,
            from_seq=2,
            to_seq=3,
            from_code="GZB",
            to_code="CNB",
            section_ids=["section:ALJN-GZB", "section:ALJN-CNB"],
            start_cum_km=25.0,
            end_cum_km=435.0,
            coordinates=[(77.43, 28.65), (78.80, 27.50), (80.35, 26.45)],
            vertex_cum_km=[25.0, 230.0, 435.0],
            graph_checksum=chk,
        ),
        (3, 4): TrainRouteLeg(
            train_number=train_number,
            from_seq=3,
            to_seq=4,
            from_code="CNB",
            to_code="PRYJ",
            section_ids=["section:CNB-FTP", "section:FTP-PRYJ"],
            start_cum_km=435.0,
            end_cum_km=635.0,
            coordinates=[(80.35, 26.45), (80.80, 25.92), (81.83, 25.45)],
            vertex_cum_km=[435.0, 535.0, 635.0],
            graph_checksum=chk,
        ),
    }
    return stops, legs


def test_migration_0002_train_schedules_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "phase2_test.db"
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{db_path}")
    tables = set(inspect(engine).get_table_names())
    expected = {
        "train_templates",
        "train_template_stops",
        "train_route_legs",
        "train_run_instances",
        "run_events",
        "section_live_state",
        "crowd_sightings",
        "station_board_sweeps",
    }
    assert expected <= tables
    engine.dispose()

    command.downgrade(config, "0001_canonical_network")
    engine2 = create_engine(f"sqlite:///{db_path}")
    tables_after = set(inspect(engine2).get_table_names())
    assert expected.isdisjoint(tables_after)
    engine2.dispose()


def test_midnight_rollover_dwell_compression_and_as_of_causality() -> None:
    tpl = _sample_template()
    stops, legs = _sample_stops_and_legs()
    run = TrainRunInstance(
        train_number="12302",
        start_date_ist="2026-07-01",
        status="running",
        last_station_code="CNB",
        last_event_at="2026-07-02T01:12:00+05:30",
        delay_min=12,
        confidence_tier="live_anchored",
        uncertainty_km=0.4,
        source="ntes_mock",
        updated_at="2026-07-02T01:12:00+05:30",
    )
    # Event 1 at GZB (00:00 IST on July 2, on-time)
    # Event 2 at CNB (01:12 IST on July 2, +12 min late -> halt absorbs 7 min -> +5 min dep)
    events = [
        RunEvent(
            id="ev-1",
            train_number="12302",
            start_date_ist="2026-07-01",
            station_code="GZB",
            event_type="pass",
            observed_at="2026-07-02T00:00:00+05:30",
            delay_min=0,
            source="junction_sweep",
            confidence="confirmed",
        ),
        RunEvent(
            id="ev-2",
            train_number="12302",
            start_date_ist="2026-07-01",
            station_code="CNB",
            event_type="arr",
            observed_at="2026-07-02T01:12:00+05:30",
            delay_min=12,
            source="junction_sweep",
            confidence="confirmed",
        ),
    ]

    # Scrubbing to 2026-07-02 00:05 IST (across midnight): must NOT see ev-2 (+12 min)!
    past_pos = position_at(
        tpl,
        stops,
        legs,
        run,
        events,
        datetime(2026, 7, 2, 0, 5, tzinfo=IST),
    )
    assert past_pos is not None
    assert past_pos.position.delay_min == 0
    assert past_pos.position.position_basis.last_station == "GZB"
    assert past_pos.position.leg_seq == 2

    # At 2026-07-02 01:13 IST: halted at CNB with +12 min arrival delay,
    # scheduled halt = 10 min, min_halt = 3 min -> absorbable = 7 min -> departure at 01:15 (+5 min)
    halt_pos = position_at(
        tpl,
        stops,
        legs,
        run,
        events,
        datetime(2026, 7, 2, 1, 13, tzinfo=IST),
    )
    assert halt_pos is not None
    assert halt_pos.position.speed_kmh == 0.0
    assert halt_pos.upcoming_stops[0].station_code == "PRYJ"
    assert halt_pos.upcoming_stops[0].projected_delay_min == 5

    # Day 2 at 01:15 IST (2955 + 5 = 2960 -> right before compressed arrival)
    day2_pos = position_at(
        tpl,
        stops,
        legs,
        run,
        events,
        datetime(2026, 7, 3, 1, 18, tzinfo=IST),
    )
    assert day2_pos is not None
    assert day2_pos.position.from_code == "CNB"
    assert day2_pos.position.to_code == "PRYJ"


def test_three_concurrent_multiday_runs_and_uncertainty_monotonicity() -> None:
    tpl = _sample_template()
    stops, legs = _sample_stops_and_legs()
    runs = [
        TrainRunInstance(
            train_number="12302",
            start_date_ist=day,
            status="running",
            delay_min=0,
            confidence_tier="schedule_estimated",
            uncertainty_km=5.0,
            source="schedule_baseline",
            updated_at="2026-07-03T00:10:00+05:30",
        )
        for day in ("2026-07-01", "2026-07-02", "2026-07-03")
    ]
    # Make run 2026-07-03 start at 00:05 by shifting stops? No: at 2026-07-03T00:10,
    # run 2026-07-01 is at 48h10m (active, ends 49h15m=2955m),
    # run 2026-07-02 is at 24h10m (active, started 23h30m=1410m),
    # and add a 4th day 2026-06-30? Wait: 2026-06-30 + 2955m = 2026-07-02 01:15.
    # For 3 concurrent runs at 2026-07-03 00:10, make stop 4 arr_offset_min = 4395 (Day 3 01:15)!
    stops[3] = stops[3].model_copy(update={"arr_offset_min": 4395})
    bundle = RadarScheduleBundle(
        dataset_id="multi-day-test",
        dataset_version="1.0.0",
        graph_checksum="a" * 64,
        reference_time_ist="2026-07-03T00:10:00+05:30",
        templates=[tpl],
        stops=stops,
        route_legs=list(legs.values()),
        run_instances=runs,
        run_events=[],
    )
    engine = RadarEngine(bundle)
    # Query at 2026-07-03 00:10 IST: 2026-07-01 (48h10m), 2026-07-02 (24h10m), 2026-07-03?
    # Wait: 2026-07-03 starts at 23:30, so use 2026-07-03T23:45 IST ->
    # 2026-07-01 (71h45m <= 73h15m), 2026-07-02 (47h45m), 2026-07-03 (23h45m)!
    active = engine.active_trains(datetime(2026, 7, 3, 23, 45, tzinfo=IST))
    assert [a.start_date_ist for a in active] == ["2026-07-01", "2026-07-02", "2026-07-03"]

    # Monotonic uncertainty with age
    ev = RunEvent(
        id="ev-mono",
        train_number="12302",
        start_date_ist="2026-07-03",
        station_code="GZB",
        event_type="pass",
        observed_at="2026-07-04T00:00:00+05:30",
        delay_min=0,
        source="junction_sweep",
        confidence="confirmed",
    )
    u1 = position_at(
        tpl, stops, legs, runs[2], [ev], datetime(2026, 7, 4, 0, 5, tzinfo=IST)
    )
    u2 = position_at(
        tpl, stops, legs, runs[2], [ev], datetime(2026, 7, 4, 0, 25, tzinfo=IST)
    )
    assert u1 is not None and u2 is not None
    assert u2.position.uncertainty_km > u1.position.uncertainty_km
    assert u2.position.uncertainty_km <= 410.0

    # Section live state aggregation directly from section_ids
    sec_states = engine.section_live_state(datetime(2026, 7, 3, 23, 45, tzinfo=IST))
    assert any(s.active_train_count >= 1 for s in sec_states)


def test_phase2_radar_api_endpoints() -> None:
    with TestClient(main_module.app) as client:
        active = client.get("/api/radar/active")
        assert active.status_code == 200
        trains = active.json()["trains"]
        assert len(trains) >= 4
        assert any(t["corridor_3d_ready"] for t in trains)

        # Alias endpoint
        alias = client.get("/api/trains/active")
        assert alias.status_code == 200
        assert len(alias.json()["trains"]) == len(trains)

        first = trains[0]
        runs = client.get(f"/api/trains/{first['train_number']}/runs")
        assert runs.status_code == 200
        assert len(runs.json()["runs"]) >= 1

        pos = client.get(
            f"/api/trains/{first['train_number']}/runs/{first['start_date_ist']}/position"
        )
        assert pos.status_code == 200
        assert pos.json()["position"]["run_id"] == first["run_id"]

        live_state = client.get("/api/sections/live-state")
        assert live_state.status_code == 200
        assert len(live_state.json()["sections"]) >= 1
