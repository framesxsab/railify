from __future__ import annotations

import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect

import app.main as main_module
from app.connectors import ReplayJunctionBoardProvider
from app.persistence import create_database_engine, database_engine_kwargs
from app.radar_contracts import load_radar_schedule_bundle
from app.radar_engine import IST, RadarEngine
from app.runtime import load_national_sqlite_runtime
from app.sweeper import BackgroundSweeperService, JunctionSweeper, SweeperLeaseManager
from app.terrain import (
    TerrainTileStore,
    build_train_elevation_profile,
    decode_rgb_png,
    decode_terrarium_rgb,
    encode_rgb_png,
    encode_terrarium_rgb,
    usbrl_ground_elevation_m,
)
from app.tiles import lonlat_to_tile_xy


def test_terrarium_rgb_and_png_round_trip() -> None:
    for elev in (-420.5, 0.0, 330.0, 689.25, 1735.5, 2480.0, 8848.1):
        r, g, b = encode_terrarium_rgb(elev)
        decoded = decode_terrarium_rgb(r, g, b)
        assert abs(decoded - elev) < 0.02

    rgb = bytearray(16 * 16 * 3)
    for y in range(16):
        for x in range(16):
            r, g, b = encode_terrarium_rgb(330.0 + x * 12.5 + y * 5.0)
            idx = (y * 16 + x) * 3
            rgb[idx : idx + 3] = bytes((r, g, b))
    png = encode_rgb_png(16, 16, bytes(rgb))
    w, h, raw_rgb = decode_rgb_png(png)
    assert (w, h) == (16, 16)
    assert raw_rgb == bytes(rgb)


def test_terrain_http_caching_and_bounds(tmp_path: Path) -> None:
    tx, ty = lonlat_to_tile_xy(74.8844, 33.1499, 10)
    store = TerrainTileStore(None)
    assert store.get_tile(10, 0, 0) is None
    tile = store.get_tile(10, tx, ty)
    assert tile is not None
    png_bytes, etag = tile
    w, h, _ = decode_rgb_png(png_bytes)
    assert (w, h) == (256, 256)

    with TestClient(main_module.app) as client:
        cfg = client.get("/api/terrain/config")
        assert cfg.status_code == 200
        cfg_body = cfg.json()
        assert cfg_body["encoding"] == "terrarium"
        assert cfg_body["maxzoom"] == 12

        resp = client.get(f"/api/terrain/10/{tx}/{ty}.png")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        assert "max-age=86400" in resp.headers["cache-control"]
        assert resp.headers["etag"]

        resp_304 = client.get(
            f"/api/terrain/10/{tx}/{ty}.png",
            headers={"If-None-Match": resp.headers["etag"]},
        )
        assert resp_304.status_code == 304

        oob = client.get("/api/terrain/10/0/0.png")
        assert oob.status_code == 404


def test_usbrl_elevation_profile_and_bridge_clearances() -> None:
    bundle = load_radar_schedule_bundle(Path("data/phase2/dual-corridor-schedules.v1.json"))
    for num in ("26401", "14612"):
        legs = sorted(
            (leg for leg in bundle.route_legs if leg.train_number == num),
            key=lambda item: item.from_seq,
        )
        prof = build_train_elevation_profile(num, "2026-07-02", legs, corridor_3d_ready=True)
        assert prof.corridor_3d_ready is True
        assert prof.total_km > 320.0
        assert len(prof.points) > 400
        spans = {s.id: s for s in prof.engineering_spans}
        assert "chenab-rail-bridge" in spans
        assert "anji-khad-bridge" in spans
        assert "pir-panjal-tunnel" in spans
        chenab = spans["chenab-rail-bridge"]
        assert chenab.deck_elevation_m == pytest.approx(689.0)
        assert chenab.max_clearance_m >= 355.0
        anji = spans["anji-khad-bridge"]
        assert anji.max_clearance_m >= 325.0
        tunnel = spans["pir-panjal-tunnel"]
        assert tunnel.kind == "tunnel"
        assert tunnel.max_clearance_m < -500.0
        assert all(-3.5 <= pt.gradient_pct <= 3.5 for pt in prof.points)

    assert usbrl_ground_elevation_m(74.8844, 33.1499) <= 350.0

    with TestClient(main_module.app) as client:
        ok = client.get("/api/trains/26401/runs/2026-07-02/elevation")
        assert ok.status_code == 200
        body = ok.json()
        assert body["train_number"] == "26401"
        assert any(s["id"] == "chenab-rail-bridge" for s in body["engineering_spans"])

        not_3d = client.get("/api/trains/12004/runs/2026-07-02/elevation")
        assert not_3d.status_code == 404


def test_data_provenance_filtering_on_radar_and_pulse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = load_radar_schedule_bundle(Path("data/phase2/dual-corridor-schedules.v1.json"))
    mixed_templates = [
        t.model_copy(
            update={
                "data_provenance": (
                    "synthetic_scale_fixture" if idx >= 2 else "real_timetable"
                )
            }
        )
        for idx, t in enumerate(bundle.templates)
    ]
    mixed_bundle = bundle.model_copy(
        update={"data_provenance": "mixed", "templates": mixed_templates}
    )
    engine = RadarEngine(mixed_bundle)
    monkeypatch.setattr(main_module, "RADAR_ENGINE", engine)

    with TestClient(main_module.app) as client:
        all_radar = client.get("/api/radar/active?data_provenance=all")
        real_radar = client.get("/api/radar/active?data_provenance=real_timetable")
        assert all_radar.status_code == 200
        assert real_radar.status_code == 200
        assert all_radar.json()["data_provenance"] == "mixed"
        assert real_radar.json()["data_provenance"] == "real_timetable"
        assert len(real_radar.json()["trains"]) < len(all_radar.json()["trains"])
        assert len(real_radar.json()["trains"]) >= 1

        all_pulse = client.get("/api/radar/pulse?data_provenance=all")
        real_pulse = client.get("/api/radar/pulse?data_provenance=real_timetable")
        assert all_pulse.status_code == 200
        assert real_pulse.status_code == 200
        assert all_pulse.json()["data_provenance"] == "mixed"
        assert real_pulse.json()["data_provenance"] == "real_timetable"
        assert real_pulse.json()["active_trains"] == len(real_radar.json()["trains"])


def test_healthz_readyz_lifecycle_and_prometheus_histograms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "_RUNTIME_READY", False)
    unready_client = TestClient(main_module.app)
    assert unready_client.get("/healthz").status_code == 200
    not_ready = unready_client.get("/readyz")
    assert not_ready.status_code == 503
    assert not_ready.json()["status"] == "not_ready"

    with TestClient(main_module.app) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 200
        r_body = ready.json()
        assert r_body["status"] == "ready"
        assert r_body["backend_mode"] == main_module.RUNTIME_BACKEND
        assert r_body["station_count"] > 0

        tx, ty = lonlat_to_tile_xy(74.8844, 33.1499, 10)
        assert client.get(f"/api/terrain/10/{tx}/{ty}.png").status_code == 200
        assert client.get("/api/radar/active").status_code == 200

        metrics = client.get("/api/metrics")
        assert metrics.status_code == 200
        text = metrics.text
        assert "railify_http_request_duration_seconds_bucket{" in text
        assert "railify_radar_frame_build_seconds_bucket{" in text
        assert "railify_tile_request_duration_seconds_bucket{" in text
        assert "railify_terrain_request_duration_seconds_bucket{" in text


def test_sweeper_lease_contention_and_migration_0005(tmp_path: Path) -> None:
    db_path = (tmp_path / "phase5_lease.sqlite").resolve()
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    config = Config(str(Path("alembic.ini").resolve()))
    config.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(config, "head")
    command.check(config)

    engine = create_database_engine(db_url)
    assert "sweeper_leases" in inspect(engine).get_table_names()

    t0 = datetime(2026, 7, 2, 12, 0, 0, tzinfo=UTC)
    mgr_a = SweeperLeaseManager(engine, holder_id="worker-a", lease_ttl_seconds=60)
    mgr_b = SweeperLeaseManager(engine, holder_id="worker-b", lease_ttl_seconds=60)

    assert mgr_a.try_acquire(now=t0) is True
    assert mgr_b.try_acquire(now=t0 + timedelta(seconds=10)) is False

    bundle = load_radar_schedule_bundle(Path("data/phase2/dual-corridor-schedules.v1.json"))
    radar = RadarEngine(bundle)
    sweeper = JunctionSweeper(radar, ReplayJunctionBoardProvider(), db_engine=engine)
    svc_b = BackgroundSweeperService(sweeper, mgr_b, ["NDLS"])
    # Worker B must skip sweep while Worker A holds an active lease
    assert svc_b.run_once(now=t0 + timedelta(seconds=15)) is None
    assert len(sweeper.audit_log) == 0

    # Once lease expires, Worker B acquires and runs sweep
    assert svc_b.run_once(now=t0 + timedelta(seconds=90)) is not None
    assert len(sweeper.audit_log) == 1

    mgr_b.release()
    assert mgr_a.try_acquire(now=t0 + timedelta(seconds=95)) is True

    # Verify downgrade and re-upgrade on 0005
    engine.dispose()
    command.downgrade(config, "0004_phase4_national_scale")
    re_engine = create_database_engine(db_url)
    assert "sweeper_leases" not in inspect(re_engine).get_table_names()
    re_engine.dispose()
    command.upgrade(config, "head")

    pg_kwargs = database_engine_kwargs("postgresql+psycopg://user:pass@db:5432/railify")
    assert pg_kwargs["pool_pre_ping"] is True
    assert pg_kwargs["pool_size"] >= 1
    assert pg_kwargs["max_overflow"] >= 0


def test_lazy_sqlite_runtime_parity_and_national_startup(tmp_path: Path) -> None:
    # Deterministic synthetic SQLite parity check (always runs in CI)
    db_path = (tmp_path / "mini_national.sqlite").resolve()
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    config = Config(str(Path("alembic.ini").resolve()))
    config.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(config, "head")

    bundle = load_radar_schedule_bundle(Path("data/phase2/dual-corridor-schedules.v1.json"))
    con = sqlite3.connect(db_path)
    con.execute("INSERT INTO datasets (id, name) VALUES ('mini-nat', 'Mini National')")
    con.execute(
        "INSERT INTO dataset_versions (id, dataset_id, version, classification, synthetic, "
        "content_hash, source_name, source_url, license, retrieved_at, confidence) VALUES "
        "('mini-nat@1.0.0', 'mini-nat', '1.0.0', 'open', 0, ?, 'OSM', "
        "'https://download.geofabrik.de/asia/india.html', 'ODbL-1.0', "
        "'2026-07-01T00:00:00Z', 'test')",
        ("a" * 64,),
    )
    net = json.loads(Path("data/phase2/dual-corridor.v1.json").read_text(encoding="utf-8"))
    for idx, st in enumerate(net["stations"]):
        con.execute(
            "INSERT INTO stations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "mini-nat@1.0.0",
                st["code"],
                st["id"],
                idx,
                st["name"],
                st["state"]["code"],
                st["state"]["name"],
                st["zone"]["code"],
                st["zone"]["name"],
                st["latitude"],
                st["longitude"],
                f"SRID=4326;POINT({st['longitude']} {st['latitude']})",
                "OSM",
                "https://download.geofabrik.de/asia/india.html",
                "ODbL-1.0",
                "2026-07-01T00:00:00Z",
                "test",
            ),
        )
    for idx, sec in enumerate(net["sections"]):
        pts = ", ".join(f"{p[0]} {p[1]}" for p in sec["geometry"]["coordinates"])
        con.execute(
            "INSERT INTO sections VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "mini-nat@1.0.0",
                sec["id"],
                idx,
                sec["from_code"],
                sec["to_code"],
                sec["gauge"],
                sec["direction"],
                sec["distance_km"],
                f"SRID=4326;LINESTRING({pts})",
                json.dumps(sec["geometry"]["coordinates"]),
                "OSM",
                "https://download.geofabrik.de/asia/india.html",
                "ODbL-1.0",
                "2026-07-01T00:00:00Z",
                "test",
            ),
        )
    for tpl in bundle.templates:
        con.execute(
            "INSERT INTO train_templates (train_number, name, category, rake_type, livery, "
            "run_days_bitmask, origin_code, destination_code, corridor_3d_ready, valid_from, "
            "valid_to, source_dataset_version_id, data_provenance, provenance_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tpl.train_number,
                tpl.name,
                tpl.category,
                tpl.rake_type,
                tpl.livery,
                tpl.run_days_bitmask,
                tpl.origin_code,
                tpl.destination_code,
                1 if tpl.corridor_3d_ready else 0,
                tpl.valid_from,
                tpl.valid_to,
                "mini-nat@1.0.0",
                tpl.data_provenance,
                "{}",
            ),
        )
    for st in bundle.stops:
        con.execute(
            "INSERT INTO train_template_stops VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                st.train_number,
                st.seq,
                st.station_code,
                1 if st.is_halt else 0,
                st.arr_offset_min,
                st.dep_offset_min,
                st.min_halt_min,
                st.dist_km,
            ),
        )
    for leg in bundle.route_legs:
        pts = ", ".join(f"{p[0]} {p[1]}" for p in leg.coordinates)
        con.execute(
            "INSERT INTO train_route_legs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                leg.train_number,
                leg.from_seq,
                leg.to_seq,
                leg.from_code,
                leg.to_code,
                json.dumps(leg.section_ids),
                leg.start_cum_km,
                leg.end_cum_km,
                f"SRID=4326;LINESTRING({pts})",
                json.dumps(leg.vertex_cum_km),
                leg.graph_checksum,
            ),
        )
    for run in bundle.run_instances:
        con.execute(
            "INSERT INTO train_run_instances VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run.train_number,
                run.start_date_ist,
                run.status,
                run.last_station_code,
                run.last_event_at,
                run.delay_min,
                run.confidence_tier,
                run.uncertainty_km,
                "{}",
                run.source,
                run.updated_at,
            ),
        )
    for ev in bundle.run_events:
        con.execute(
            "INSERT INTO run_events (id, train_number, start_date_ist, station_code, event_type, "
            "observed_at, delay_min, source, confidence, observed_bucket) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ev.id,
                ev.train_number,
                ev.start_date_ist,
                ev.station_code,
                ev.event_type,
                ev.observed_at,
                ev.delay_min,
                ev.source,
                ev.confidence,
                None,
            ),
        )
    con.commit()
    con.close()

    eager = RadarEngine(bundle)
    lazy_rt = load_national_sqlite_runtime(db_path)
    lazy_rt.radar_engine.delay_priors = eager.delay_priors
    ts = datetime(2026, 7, 2, 14, 30, 0, tzinfo=IST)
    eager_trains, eager_total = eager.active_trains_viewport(ts)
    lazy_trains, lazy_total = lazy_rt.radar_engine.active_trains_viewport(ts)
    assert lazy_total == eager_total
    assert [(t.run_id, t.lat, t.lon, t.delay_min) for t in lazy_trains] == [
        (t.run_id, t.lat, t.lon, t.delay_min) for t in eager_trains
    ]

    # If full national DB is present locally, verify < 4s boot and real_timetable provenance
    nat_db = Path("data/local/railify-national.db")
    if nat_db.is_file():
        t0 = time.perf_counter()
        full_rt = load_national_sqlite_runtime(nat_db)
        boot_s = time.perf_counter() - t0
        assert boot_s < 4.0
        assert len(full_rt.radar_engine.templates) >= 5_000
        assert full_rt.radar_engine.data_provenance == "real_timetable"
        assert all(
            t.data_provenance == "real_timetable"
            for t in full_rt.radar_engine.templates.values()
        )


def test_real_timetable_classifier_and_multihop_snapping(tmp_path: Path) -> None:
    from scripts.build_national_schedules import (
        classify_livery_and_category,
        import_real_timetable_dump,
    )

    assert classify_livery_and_category("26401", "Katra - Srinagar Vande Bharat", "SF") == (
        "vande_bharat",
        "EMU-8",
        "saffron_white",
    )
    assert classify_livery_and_category("13434", "Malda Town - Bengaluru Amrit Bharat", "Exp") == (
        "amrit_bharat",
        "LHB-22",
        "amrit_orange_grey",
    )
    assert classify_livery_and_category("12951", "Mumbai Tejas Rajdhani", "Raj") == (
        "rajdhani",
        "LHB-22",
        "crimson_rajdhani",
    )
    assert classify_livery_and_category("12004", "Lucknow Swarna Shatabdi", "Shtb") == (
        "shatabdi",
        "LHB-18",
        "shatabdi_blue_silver",
    )
    assert classify_livery_and_category("12259", "Sealdah Duronto Express", "Drnt") == (
        "duronto",
        "LHB-22",
        "duronto_vinyl",
    )
    assert classify_livery_and_category("12203", "Saharsa Garib Rath", "GR") == (
        "garib_rath",
        "LHB-18",
        "garib_rath_green",
    )
    assert classify_livery_and_category("52541", "Darjeeling Himalayan Toy", "Toy") == (
        "heritage",
        "NG-7",
        "heritage_hill",
    )

    # Verify multi-hop A* snapping, +1 day rollover, and audit report on a non-stop leg AAA -> CCC
    stations = {
        "AAA": (77.0, 28.0),
        "BBB": (77.15, 28.05),
        "CCC": (77.30, 28.10),
    }
    adj = {
        "AAA": [("BBB", "section:AAA-BBB", 16.0, [(77.0, 28.0), (77.15, 28.05)])],
        "BBB": [
            ("AAA", "section:AAA-BBB", 16.0, [(77.15, 28.05), (77.0, 28.0)]),
            ("CCC", "section:BBB-CCC", 16.0, [(77.15, 28.05), (77.30, 28.10)]),
        ],
        "CCC": [("BBB", "section:BBB-CCC", 16.0, [(77.30, 28.10), (77.15, 28.05)])],
    }
    dump_path = tmp_path / "sample_trains.json"
    dump_path.write_text(
        json.dumps(
            [
                {
                    "trainNumber": "20999",
                    "trainName": "Test Vande Bharat Express",
                    "type": "VB",
                    "overallDistanceKm": 32,
                    "runningDays": {
                        "MON": True,
                        "TUE": True,
                        "WED": True,
                        "THU": True,
                        "FRI": True,
                        "SAT": True,
                        "SUN": True,
                    },
                    "completeOrderedRoute": [
                        {
                            "sequence": 1,
                            "stationCode": "AAA",
                            "arrivalTime": None,
                            "departureTime": "23:30:00",
                            "journeyDay": 1,
                            "distance": 0,
                        },
                        {
                            "sequence": 2,
                            "stationCode": "CCC",
                            "arrivalTime": "00:15+1",
                            "departureTime": None,
                            "journeyDay": 2,
                            "distance": 32,
                        },
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    audit: dict[str, object] = {}
    tpls, stops, legs, runs, _evs = import_real_timetable_dump(
        dump_path,
        stations,
        adj,
        "a" * 64,
        section_gauges={"section:AAA-BBB": "broad", "section:BBB-CCC": "broad"},
        audit_report=audit,
    )
    assert len(tpls) == 1
    assert tpls[0].data_provenance == "real_timetable"
    assert tpls[0].livery == "saffron_white"
    assert stops[-1].arr_offset_min == 1455
    assert legs[0].section_ids == ["section:AAA-BBB", "section:BBB-CCC"]
    assert len(legs[0].coordinates) == len(legs[0].vertex_cum_km) == 3
    assert audit["snapped_legs_osm"] == 1
    assert audit["fallback_direct_legs"] == 0
    assert len(runs) >= 1
