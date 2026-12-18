from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

import app.main as main_module
from app.connectors import (
    CircuitBreaker,
    CircuitState,
    HttpJunctionBoardProvider,
    JunctionBoardEntry,
    JunctionBoardPayload,
    ReplayJunctionBoardProvider,
    RetryPolicy,
)
from app.data_contracts import (
    Direction,
    Gauge,
    Geometry,
    Provenance,
    Section,
)
from app.delay_priors import DelayPriorEngine
from app.persistence import RunEventRow, StationBoardSweepRow
from app.radar_contracts import (
    RadarScheduleBundle,
    TrainRouteLeg,
    TrainRunInstance,
    TrainTemplate,
    TrainTemplateStop,
)
from app.radar_engine import IST, RadarEngine, position_at
from app.sweeper import JunctionSweeper
from app.trackside import TracksideRadarEngine, crossing_probability

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _reset_phase3_state() -> Iterator[None]:
    main_module.request_times.clear()
    if main_module.RADAR_ENGINE is not None:
        main_module.RADAR_ENGINE.clear_runtime_mutations()
    if main_module.CROWD_SIGHTING_SERVICE is not None:
        main_module.CROWD_SIGHTING_SERVICE.rate_limiter.clear()
        main_module.CROWD_SIGHTING_SERVICE.audit_records.clear()
    yield
    main_module.request_times.clear()
    if main_module.RADAR_ENGINE is not None:
        main_module.RADAR_ENGINE.clear_runtime_mutations()
    if main_module.CROWD_SIGHTING_SERVICE is not None:
        main_module.CROWD_SIGHTING_SERVICE.rate_limiter.clear()
        main_module.CROWD_SIGHTING_SERVICE.audit_records.clear()


def _prov() -> Provenance:
    return Provenance(
        source_name="Phase 3 test fixture",
        source_url="https://example.test/phase3",
        license="CC0-1.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="deterministic test fixture",
    )


def _multiday_bundle() -> RadarScheduleBundle:
    tpl = TrainTemplate(
        train_number="12302",
        name="Howrah Rajdhani",
        category="rajdhani",
        rake_type="LHB-22",
        livery="crimson_rajdhani",
        run_days_bitmask=127,
        origin_code="NDLS",
        destination_code="PRYJ",
        valid_from="2026-01-01",
        provenance=_prov(),
    )
    # Day 0 21:00 (1260) -> Day 1 02:30 CNB (1590) -> Day 2 05:00 PRYJ (3180)
    stops = [
        TrainTemplateStop(
            train_number="12302",
            seq=1,
            station_code="NDLS",
            is_halt=True,
            arr_offset_min=None,
            dep_offset_min=1260,
            min_halt_min=0,
            dist_km=0.0,
        ),
        TrainTemplateStop(
            train_number="12302",
            seq=2,
            station_code="CNB",
            is_halt=True,
            arr_offset_min=1590,
            dep_offset_min=1600,
            min_halt_min=3,
            dist_km=435.0,
        ),
        TrainTemplateStop(
            train_number="12302",
            seq=3,
            station_code="PRYJ",
            is_halt=True,
            arr_offset_min=3180,
            dep_offset_min=None,
            min_halt_min=0,
            dist_km=635.0,
        ),
    ]
    chk = "a" * 64
    legs = [
        TrainRouteLeg(
            train_number="12302",
            from_seq=1,
            to_seq=2,
            from_code="NDLS",
            to_code="CNB",
            section_ids=["section:NDLS-CNB"],
            start_cum_km=0.0,
            end_cum_km=435.0,
            coordinates=[(77.22, 28.64), (78.80, 27.50), (80.35, 26.45)],
            vertex_cum_km=[0.0, 217.5, 435.0],
            graph_checksum=chk,
        ),
        TrainRouteLeg(
            train_number="12302",
            from_seq=2,
            to_seq=3,
            from_code="CNB",
            to_code="PRYJ",
            section_ids=["section:CNB-PRYJ"],
            start_cum_km=435.0,
            end_cum_km=635.0,
            coordinates=[(80.35, 26.45), (81.10, 25.95), (81.83, 25.45)],
            vertex_cum_km=[435.0, 535.0, 635.0],
            graph_checksum=chk,
        ),
    ]
    runs = [
        TrainRunInstance(
            train_number="12302",
            start_date_ist=day,
            status="running",
            delay_min=0,
            confidence_tier="schedule_estimated",
            uncertainty_km=5.0,
            source="schedule_baseline",
            updated_at="2026-07-02T02:35:00+05:30",
        )
        for day in ("2026-07-01", "2026-07-02", "2026-07-03")
    ]
    return RadarScheduleBundle(
        dataset_id="multiday-sweep-test",
        dataset_version="1.0.0",
        graph_checksum=chk,
        reference_time_ist="2026-07-02T02:35:00+05:30",
        templates=[tpl],
        stops=stops,
        route_legs=legs,
        run_instances=runs,
        run_events=[],
    )


def test_migration_0003_evolves_sweeps_events_and_sightings_cleanly(tmp_path: Path) -> None:
    db_path = tmp_path / "phase3_mig.db"
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    command.upgrade(config, "head")
    command.check(config)

    engine = create_engine(f"sqlite:///{db_path}")
    insp = inspect(engine)
    sweep_cols = {col["name"] for col in insp.get_columns("station_board_sweeps")}
    event_cols = {col["name"] for col in insp.get_columns("run_events")}
    sighting_cols = {col["name"] for col in insp.get_columns("crowd_sightings")}
    assert {"provider", "latency_ms", "trains_updated", "status", "error_code"} <= sweep_cols
    assert "observed_bucket" in event_cols
    assert {"along_track_km", "client_ip_hash", "quarantine_reason"} <= sighting_cols
    engine.dispose()

    command.downgrade(config, "0002_train_schedules")
    engine2 = create_engine(f"sqlite:///{db_path}")
    insp2 = inspect(engine2)
    assert "provider" not in {col["name"] for col in insp2.get_columns("station_board_sweeps")}
    engine2.dispose()

    command.upgrade(config, "head")


def test_multiday_station_board_matching_and_idempotent_sweeps(tmp_path: Path) -> None:
    db_path = tmp_path / "sweeper.db"
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    command.upgrade(config, "head")
    db_engine = create_engine(f"sqlite:///{db_path}")

    bundle = _multiday_bundle()
    radar = RadarEngine(bundle)
    # Seed templates and run instances for FK integrity on run_events
    from app.persistence import (
        DatasetRow,
        DatasetVersionRow,
        TrainRunInstanceRow,
        TrainTemplateRow,
    )

    with Session(db_engine) as session, session.begin():
        session.add(DatasetRow(id="ds", name="ds"))
        session.add(
            DatasetVersionRow(
                id="ds@1",
                dataset_id="ds",
                version="1.0.0",
                classification="open",
                synthetic=True,
                content_hash="b" * 64,
                source_name="test",
                source_url="https://example.test",
                license="CC0-1.0",
                retrieved_at="2026-07-01T00:00:00Z",
                confidence="test",
            )
        )
        session.add(
            TrainTemplateRow(
                train_number="12302",
                name="Howrah Rajdhani",
                category="rajdhani",
                rake_type="LHB-22",
                livery="crimson_rajdhani",
                run_days_bitmask=127,
                origin_code="NDLS",
                destination_code="PRYJ",
                corridor_3d_ready=False,
                valid_from="2026-01-01",
                source_dataset_version_id="ds@1",
                provenance_json="{}",
            )
        )
        for run in bundle.run_instances:
            session.add(
                TrainRunInstanceRow(
                    train_number=run.train_number,
                    start_date_ist=run.start_date_ist,
                    status=run.status,
                    delay_min=0,
                    confidence_tier="schedule_estimated",
                    uncertainty_km=5.0,
                    position_basis_json="{}",
                    source="schedule_baseline",
                    updated_at=run.updated_at,
                )
            )

    # CNB entry at 2026-07-02 02:35 IST must match 2026-07-01 run (CNB sched = July 2 02:30),
    # NOT 2026-07-02 (CNB sched = July 3 02:30, -24h) or 2026-07-03 (-48h).
    # Also include an out-of-window entry at 2026-07-05 18:00 IST (> +24h after all runs).
    entries = [
        JunctionBoardEntry(
            train_number="12302",
            station_code="CNB",
            event_type="arr",
            observed_at="2026-07-02T02:35:00+05:30",
            delay_min=5,
        ),
        JunctionBoardEntry(
            train_number="12302",
            station_code="CNB",
            event_type="arr",
            observed_at="2026-07-05T18:00:00+05:30",
            delay_min=50,
        ),
    ]
    provider = ReplayJunctionBoardProvider({"CNB": entries})
    sweeper = JunctionSweeper(radar, provider, db_engine=db_engine, bucket_minutes=5)

    # Repeated 60-second polls inside the same 5-minute bucket
    r1 = sweeper.sweep_station("CNB", as_of=datetime(2026, 7, 2, 2, 36, tzinfo=IST))
    r2 = sweeper.sweep_station("CNB", as_of=datetime(2026, 7, 2, 2, 37, tzinfo=IST))
    r3 = sweeper.sweep_station("CNB", as_of=datetime(2026, 7, 2, 2, 38, tzinfo=IST))

    assert r1.status == "ok" and r1.trains_updated == 1
    assert r2.status == "ok" and r2.trains_updated == 0
    assert r3.status == "ok" and r3.trains_updated == 0

    assert len(radar.events[("12302", "2026-07-01")]) == 1
    assert radar.events.get(("12302", "2026-07-02"), []) == []
    assert radar.events.get(("12302", "2026-07-03"), []) == []

    with Session(db_engine) as session:
        event_rows = session.scalars(select(RunEventRow)).all()
        sweep_rows = session.scalars(select(StationBoardSweepRow)).all()
        assert len(event_rows) == 1
        assert event_rows[0].start_date_ist == "2026-07-01"
        assert len(sweep_rows) == 3
    db_engine.dispose()


def test_http_junction_provider_env_gate_schema_validation_and_circuit_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RAILIFY_LIVE_JUNCTION_HTTP_ENABLED", raising=False)
    monkeypatch.delenv("RAILIFY_LIVE_JUNCTION_BASE_URL", raising=False)

    radar = RadarEngine(_multiday_bundle())
    disabled_provider = HttpJunctionBoardProvider()
    disabled_sweeper = JunctionSweeper(radar, disabled_provider)
    disabled_rec = disabled_sweeper.sweep_station("CNB")
    assert disabled_rec.status == "disabled"
    assert disabled_rec.error_code == "connector_disabled"

    # Controlled clock + mock transport for circuit-breaker transitions
    fake_now = [100.0]
    sleeps: list[float] = []
    calls = [0]
    mode = ["invalid_schema"]

    def transport(_url: str, _timeout: float) -> bytes:
        calls[0] += 1
        if mode[0] == "invalid_schema":
            return json.dumps({"bad": "payload"}).encode("utf-8")
        payload = JunctionBoardPayload(
            station_code="CNB",
            swept_at="2026-07-02T02:35:00+05:30",
            provider="http_junction_board",
            entries=[
                JunctionBoardEntry(
                    train_number="12302",
                    station_code="CNB",
                    event_type="arr",
                    observed_at="2026-07-02T02:35:00+05:30",
                    delay_min=5,
                )
            ],
        )
        return payload.model_dump_json().encode("utf-8")

    breaker = CircuitBreaker(
        "test_http",
        failure_threshold=2,
        recovery_timeout_seconds=30.0,
        clock=lambda: fake_now[0],
    )
    provider = HttpJunctionBoardProvider(
        enabled=True,
        base_url="https://boards.example.test",
        timeout_seconds=2.0,
        retry_policy=RetryPolicy(max_attempts=2, initial_delay_seconds=1, max_delay_seconds=4),
        circuit_breaker=breaker,
        transport=transport,
        sleep_fn=sleeps.append,
    )
    sweeper = JunctionSweeper(radar, provider, circuit_breaker=breaker)

    # 2 failed sweeps open the circuit
    fail1 = sweeper.sweep_station("CNB")
    assert fail1.status == "error"
    assert fail1.error_code == "ConnectorPayloadError"
    assert sleeps == [1.0]

    fail2 = sweeper.sweep_station("CNB")
    assert fail2.status == "error"
    assert breaker.current_state() is CircuitState.OPEN

    # While OPEN, transport must not be called
    calls_before_open = calls[0]
    open_rec = sweeper.sweep_station("CNB")
    assert open_rec.status == "circuit_open"
    assert calls[0] == calls_before_open

    # Advance clock past recovery timeout -> HALF_OPEN -> probe succeeds -> CLOSED
    fake_now[0] += 31.0
    assert breaker.current_state() is CircuitState.HALF_OPEN
    mode[0] = "ok"
    rec_ok = sweeper.sweep_station("CNB", as_of=datetime(2026, 7, 2, 2, 36, tzinfo=IST))
    assert rec_ok.status == "ok"
    assert rec_ok.trains_updated == 1
    assert breaker.current_state() is CircuitState.CLOSED


def test_three_tier_hierarchical_priors_and_fog_spread_uncertainty() -> None:
    priors = DelayPriorEngine(min_train_samples=5, min_category_samples=3, min_corridor_samples=1)
    # Tier 1: train 12302 on section:NDLS-CNB at hour bucket 0 (5 samples, high fog spread)
    for delay in (8, 10, 12, 38, 42):
        priors.add_observation("12302", "rajdhani", "section:NDLS-CNB", 0, delay)
    # Tier 2: category rajdhani on section:CNB-PRYJ (3 samples from another rajdhani)
    for delay in (4, 6, 8):
        priors.add_observation("12310", "rajdhani", "section:CNB-PRYJ", 0, delay)
    # Tier 3: corridor-only on section:SVDK-REAI (1 sample from passenger)
    priors.add_observation("04601", "passenger", "section:SVDK-REAI", 0, 15)

    p1 = priors.lookup("12302", "rajdhani", "section:NDLS-CNB", 0)
    assert p1 is not None
    assert p1.prior_tier == "train_section_hour"
    assert p1.sample_count == 5
    assert p1.p90_delay_min > p1.p50_delay_min

    p2 = priors.lookup("12302", "rajdhani", "section:CNB-PRYJ", 0)
    assert p2 is not None
    assert p2.prior_tier == "category_section_hour"
    assert p2.sample_count == 3

    p3 = priors.lookup("12302", "rajdhani", "section:SVDK-REAI", 0)
    assert p3 is not None
    assert p3.prior_tier == "corridor_section_hour"
    assert p3.sample_count == 1

    assert priors.lookup("12302", "rajdhani", "section:UNKNOWN", 0) is None

    # Verify fog spread widens uncertainty_km in position_at()
    bundle = _multiday_bundle()
    tpl = bundle.templates[0]
    stops = bundle.stops
    legs = {(leg.from_seq, leg.to_seq): leg for leg in bundle.route_legs}
    run = bundle.run_instances[0]
    query_ts = datetime(2026, 7, 2, 0, 30, tzinfo=IST)  # hour bucket 0, between NDLS & CNB

    calm_priors = DelayPriorEngine()
    for d in (12, 12, 12, 12, 13):
        calm_priors.add_observation("12302", "rajdhani", "section:NDLS-CNB", 0, d)

    fog_pos = position_at(tpl, stops, legs, run, [], query_ts, delay_priors=priors)
    calm_pos = position_at(tpl, stops, legs, run, [], query_ts, delay_priors=calm_priors)
    sched_pos = position_at(tpl, stops, legs, run, [], query_ts, delay_priors=None)

    assert fog_pos is not None and calm_pos is not None and sched_pos is not None
    assert fog_pos.position.confidence_tier == "historical_estimated"
    assert fog_pos.position.position_basis.prior_tier == "train_section_hour"
    assert fog_pos.position.position_basis.prior_sample_count == 5
    assert fog_pos.position.uncertainty_km > calm_pos.position.uncertainty_km
    assert sched_pos.position.confidence_tier == "schedule_estimated"


def test_trackside_radar_polyline_reversal_and_crossing_probability() -> None:
    # Single stored section A -> B; test forward (A->B) and reverse (B->A) trains simultaneously
    chk = "c" * 64
    sec = Section(
        id="section:AAA-BBB",
        from_code="AAA",
        to_code="BBB",
        gauge=Gauge.BROAD,
        direction=Direction.BIDIRECTIONAL,
        distance_km=100.0,
        geometry=Geometry(coordinates=[(77.0, 28.0), (78.0, 28.0)]),
        provenance=_prov(),
    )
    tpl_fwd = TrainTemplate(
        train_number="11111",
        name="Forward Express",
        category="express",
        rake_type="LHB-16",
        livery="utkrisht_blue",
        run_days_bitmask=127,
        origin_code="AAA",
        destination_code="BBB",
        valid_from="2026-01-01",
        provenance=_prov(),
    )
    tpl_rev = TrainTemplate(
        train_number="22222",
        name="Reverse Express",
        category="express",
        rake_type="LHB-16",
        livery="saffron_white",
        run_days_bitmask=127,
        origin_code="BBB",
        destination_code="AAA",
        valid_from="2026-01-01",
        provenance=_prov(),
    )
    # Both trains run 100 min (600..700 = 10:00..11:40 IST) with is_halt=False for linear speed
    stops = [
        TrainTemplateStop(
            train_number="11111", seq=1, station_code="AAA", is_halt=False,
            arr_offset_min=600, dep_offset_min=600, min_halt_min=0, dist_km=0.0,
        ),
        TrainTemplateStop(
            train_number="11111", seq=2, station_code="BBB", is_halt=False,
            arr_offset_min=700, dep_offset_min=700, min_halt_min=0, dist_km=100.0,
        ),
        TrainTemplateStop(
            train_number="22222", seq=1, station_code="BBB", is_halt=False,
            arr_offset_min=600, dep_offset_min=600, min_halt_min=0, dist_km=0.0,
        ),
        TrainTemplateStop(
            train_number="22222", seq=2, station_code="AAA", is_halt=False,
            arr_offset_min=700, dep_offset_min=700, min_halt_min=0, dist_km=100.0,
        ),
    ]
    legs = [
        TrainRouteLeg(
            train_number="11111", from_seq=1, to_seq=2, from_code="AAA", to_code="BBB",
            section_ids=["section:AAA-BBB"], start_cum_km=0.0, end_cum_km=100.0,
            coordinates=[(77.0, 28.0), (78.0, 28.0)], vertex_cum_km=[0.0, 100.0],
            graph_checksum=chk,
        ),
        TrainRouteLeg(
            train_number="22222", from_seq=1, to_seq=2, from_code="BBB", to_code="AAA",
            section_ids=["section:AAA-BBB"], start_cum_km=0.0, end_cum_km=100.0,
            coordinates=[(78.0, 28.0), (77.0, 28.0)], vertex_cum_km=[0.0, 100.0],
            graph_checksum=chk,
        ),
    ]
    runs = [
        TrainRunInstance(
            train_number=num, start_date_ist="2026-07-02", status="running",
            updated_at="2026-07-02T10:00:00+05:30",
        )
        for num in ("11111", "22222")
    ]
    bundle = RadarScheduleBundle(
        dataset_id="bidir-test", dataset_version="1.0.0", graph_checksum=chk,
        reference_time_ist="2026-07-02T10:15:00+05:30",
        templates=[tpl_fwd, tpl_rev], stops=stops, route_legs=legs,
        run_instances=runs, run_events=[],
    )
    trackside = TracksideRadarEngine(RadarEngine(bundle), [sec])

    # Query near A (lon=77.1, 10% along A->B) at 10:15 IST (615 min):
    # - Forward train crossed at 610 min -> delta_min = -5.0 (just passed!)
    # - Reverse train crosses at 690 min -> if queried at 11:20 IST (680 min), delta_min = +10.0!
    res_early = trackside.query_nearby(
        28.0, 77.1, radius_km=5.0, from_min=-15.0, to_min=30.0,
        query_ts_ist=datetime(2026, 7, 2, 10, 15, tzinfo=IST),
    )
    assert [t.train_number for t in res_early.just_passed] == ["11111"]
    assert res_early.just_passed[0].delta_min == pytest.approx(-5.0, abs=0.2)
    assert res_early.just_passed[0].heading_deg == pytest.approx(90.0, abs=1.0)
    assert "Towards BBB (E)" == res_early.just_passed[0].direction_label

    res_late = trackside.query_nearby(
        28.0, 77.1, radius_km=5.0, from_min=-15.0, to_min=30.0,
        query_ts_ist=datetime(2026, 7, 2, 11, 20, tzinfo=IST),
    )
    assert [t.train_number for t in res_late.approaching] == ["22222"]
    assert res_late.approaching[0].delta_min == pytest.approx(10.0, abs=0.2)
    assert res_late.approaching[0].heading_deg == pytest.approx(270.0, abs=1.0)
    assert "Towards AAA (W)" == res_late.approaching[0].direction_label

    # Crossing probability ranking: well-inside-window & tight sigma > edge-of-window & wide sigma
    high_prob = crossing_probability(10.0, 2.0, -15.0, 30.0)
    low_prob = crossing_probability(29.0, 8.0, -15.0, 30.0)
    assert high_prob > low_prob

    # Live API check on dual-corridor CNB-FTP + time-scrub 'at'
    with TestClient(main_module.app) as client:
        r_live = client.get(
            "/api/trains/nearby",
            params={"lat": 26.023507, "lon": 80.679255, "radius_km": 5.0},
        )
        assert r_live.status_code == 200
        body = r_live.json()
        assert len(body["just_passed"]) >= 1
        assert len(body["approaching"]) >= 1
        assert body["just_passed"][0]["train_number"] == "04182"

        r_scrub = client.get(
            "/api/trains/nearby",
            params={
                "lat": 26.023507,
                "lon": 80.679255,
                "radius_km": 5.0,
                "at": "2026-07-02T14:40:00+05:30",
            },
        )
        assert r_scrub.status_code == 200
        # 10 min later, 12004 should have crossed into just_passed
        assert any(t["train_number"] == "12004" for t in r_scrub.json()["just_passed"])


def test_crowd_sightings_geofence_plausibility_rate_limit_and_corroboration() -> None:
    assert main_module.RADAR_ENGINE is not None
    # Find 22436's actual position at 14:30 IST (near CNB-FTP start)
    pos_22436 = main_module.RADAR_ENGINE.train_position("22436", "2026-07-02")
    assert pos_22436 is not None
    true_lat = pos_22436.position.latitude
    true_lon = pos_22436.position.longitude

    with TestClient(main_module.app) as client:
        # Gate 1: > 1500m off-track rejected with 422
        off_track = client.post(
            "/api/sightings",
            json={
                "train_number": "22436",
                "start_date_ist": "2026-07-02",
                "latitude": true_lat + 0.1,
                "longitude": true_lon + 0.1,
                "device_id": "device-offtrack-1",
            },
        )
        assert off_track.status_code == 422

        # Gate 2: standing right on the track at NDLS tagging 22436 (>400km away) -> quarantined
        spoof = client.post(
            "/api/sightings",
            json={
                "train_number": "22436",
                "start_date_ist": "2026-07-02",
                "latitude": 28.6417,
                "longitude": 77.2212,
                "device_id": "device-spoof-ndls",
            },
        )
        assert spoof.status_code == 200
        spoof_body = spoof.json()
        assert spoof_body["status"] == "quarantined"
        assert spoof_body["accepted"] is False
        assert spoof_body["quarantine_reason"] == "spatio_temporal_implausible"

        # 1st valid sighting near train's true envelope -> crowd_spotted (~0.5 km)
        s1 = client.post(
            "/api/sightings",
            json={
                "train_number": "22436",
                "start_date_ist": "2026-07-02",
                "latitude": true_lat,
                "longitude": true_lon,
                "device_id": "spotter-phone-alpha",
            },
        )
        assert s1.status_code == 200
        b1 = s1.json()
        assert b1["status"] == "accepted"
        assert b1["corroborated"] is False
        assert b1["corroborating_devices"] == 1
        assert b1["effective_confidence_tier"] == "crowd_spotted"
        assert b1["effective_uncertainty_km"] == pytest.approx(0.5, abs=0.05)

        # 2nd distinct device within 5 min -> tightens to ~0.2 km
        s2 = client.post(
            "/api/sightings",
            json={
                "train_number": "22436",
                "start_date_ist": "2026-07-02",
                "latitude": true_lat,
                "longitude": true_lon,
                "device_id": "spotter-phone-bravo",
            },
        )
        assert s2.status_code == 200
        b2 = s2.json()
        assert b2["corroborated"] is True
        assert b2["corroborating_devices"] == 2
        assert b2["effective_uncertainty_km"] == pytest.approx(0.2, abs=0.05)

        # After 11 minutes (> 10 min TTL), sighting expires back to live_anchored/delay_adjusted
        after_ttl = client.get(
            "/api/trains/22436/runs/2026-07-02/position",
            params={"t": "2026-07-02T14:41:00+05:30"},
        )
        assert after_ttl.status_code == 200
        assert after_ttl.json()["position"]["confidence_tier"] != "crowd_spotted"

        # Gate 3: rate limiting per device_id -> 429 with Retry-After
        for _ in range(5):
            r = client.post(
                "/api/sightings",
                json={
                    "train_number": "22436",
                    "start_date_ist": "2026-07-02",
                    "latitude": true_lat,
                    "longitude": true_lon,
                    "device_id": "spotter-phone-alpha",
                },
            )
            assert r.status_code == 200
        limited = client.post(
            "/api/sightings",
            json={
                "train_number": "22436",
                "start_date_ist": "2026-07-02",
                "latitude": true_lat,
                "longitude": true_lon,
                "device_id": "spotter-phone-alpha",
            },
        )
        assert limited.status_code == 429
        assert "retry-after" in {k.lower() for k in limited.headers}


def test_ripple_delay_propagation_and_scenario_live_overlay() -> None:
    assert main_module.SCENARIO_ENGINE is not None
    baseline_before = json.dumps(main_module.SCENARIO_ENGINE._baseline_sections, sort_keys=True)

    with TestClient(main_module.app) as client:
        ripple = client.get("/api/sections/section:CNB-FTP/ripple")
        assert ripple.status_code == 200
        rep = ripple.json()
        assert rep["risk_level"] in {"moderate", "high"}
        assert "12560:2026-07-02" in rep["trigger_trains"]
        assert any(t["train_number"] == "22436" for t in rep["affected_trains"])
        assert "section:FTP-PRYJ" in rep["downstream_sections"]

        payload = {
            "name": "Live overlay test",
            "actions": [
                {
                    "kind": "new_train",
                    "section_id": "section:NDLS-CSB",
                    "additional_units": 1.0,
                }
            ],
        }
        static_resp = client.post("/api/scenarios/evaluate", json=payload)
        overlay_resp = client.post("/api/scenarios/evaluate?live_overlay=true", json=payload)
        assert static_resp.status_code == 200
        assert overlay_resp.status_code == 200
        assert static_resp.json().get("live_overlay") is None
        assert overlay_resp.json()["live_overlay"]["enabled"] is True
        assert "section:CNB-FTP" in overlay_resp.json()["live_overlay"]["ripple_sections"]

    baseline_after = json.dumps(main_module.SCENARIO_ENGINE._baseline_sections, sort_keys=True)
    assert baseline_after == baseline_before
