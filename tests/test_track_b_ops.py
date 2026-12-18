from __future__ import annotations

import ipaddress
import json
import sqlite3
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect

import app.main as main_module
from app.connectors import (
    CircuitBreaker,
    CircuitState,
    ConnectorPayloadError,
    ConnectorUpstreamError,
    HttpJunctionBoardProvider,
    RetryPolicy,
    redact_secrets,
)
from app.persistence import create_database_engine
from app.radar_contracts import RunEvent, load_radar_schedule_bundle
from app.radar_engine import RadarEngine
from app.release_verification import ProbeResponse, verify_operational_smoke
from app.runtime import _parse_linestring_wkt, load_postgres_runtime
from app.sweeper import (
    DEFAULT_JUNCTION_HUBS,
    BackgroundSweeperService,
    JunctionSweeper,
    SweeperLeaseManager,
)
from app.tiles import write_pmtiles_v3
from scripts.load_national_to_postgres import load_national_to_postgres


def _make_sample_pmtiles(path: Path) -> None:
    write_pmtiles_v3(
        path,
        {(4, 11, 7): b"\x1a\x02\x08\x01"},
        bounds=(68.0, 6.0, 97.0, 36.0),
        center=(78.9, 22.6, 4),
        metadata={"name": "railify-test", "format": "pbf"},
    )


def test_http_junction_provider_mock_transport_auth_redaction_and_failover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = load_radar_schedule_bundle(Path("data/phase2/dual-corridor-schedules.v1.json"))
    radar = RadarEngine(bundle)
    ref_ts = radar.reference_time_ist
    secret_token = "super-secret-ir-api-key-987654"

    # Find an active train at ref_ts and its next stop for realistic live_anchored promotion
    active = radar.active_trains(ref_ts)
    assert len(active) >= 1
    target_train = active[0]
    target_station = target_train.from_code

    captured_headers: list[dict[str, str]] = []
    mode = ["ok"]
    fake_clock = [100.0]
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers.append(dict(request.headers))
        if mode[0] == "ok":
            body = {
                "station_code": target_station,
                "swept_at": ref_ts.isoformat(),
                "provider": "ir-live-mock",
                "entries": [
                    {
                        "train_number": target_train.train_number,
                        "station_code": target_station,
                        "event_type": "dep",
                        "observed_at": (ref_ts - timedelta(minutes=2)).isoformat(),
                        "delay_min": 7,
                        "source": "junction_board_http",
                        "confidence": "confirmed",
                    }
                ],
            }
            return httpx.Response(200, json=body)
        if mode[0] == "malformed_extra":
            return httpx.Response(
                200,
                json={
                    "station_code": target_station,
                    "swept_at": ref_ts.isoformat(),
                    "provider": "ir-live-mock",
                    "unexpected_field": "forbid-me",
                    "entries": [],
                },
            )
        if mode[0] == "auth_error_leak":
            return httpx.Response(
                500,
                text=(
                    f"Upstream rejected key {secret_token} "
                    f"on Authorization: Bearer {secret_token}"
                ),
            )
        raise httpx.ReadTimeout("upstream board timed out", request=request)

    breaker = CircuitBreaker(
        "mock_ir_http",
        failure_threshold=2,
        recovery_timeout_seconds=60.0,
        clock=lambda: fake_clock[0],
    )
    provider = HttpJunctionBoardProvider(
        enabled=True,
        base_url="https://junctions.example.test",
        timeout_seconds=2.0,
        adapter="railify_standard_v1",
        api_key=secret_token,
        auth_header="X-Railify-Key",
        retry_policy=RetryPolicy(max_attempts=2, initial_delay_seconds=1, max_delay_seconds=4),
        circuit_breaker=breaker,
        http_transport=httpx.MockTransport(handler),
        sleep_fn=sleeps.append,
    )
    assert secret_token not in repr(provider)

    sweeper = JunctionSweeper(radar, provider, circuit_breaker=breaker)

    # 1. Valid batch ingestion -> auth header sent + live_anchored promotion
    rec_ok = sweeper.sweep_station(target_station, as_of=ref_ts)
    assert rec_ok.status == "ok"
    assert rec_ok.trains_updated == 1
    assert captured_headers[0]["x-railify-key"] == secret_token

    promoted = radar.train_position(target_train.train_number, target_train.start_date_ist, ref_ts)
    assert promoted is not None
    assert promoted.position.confidence_tier == "live_anchored"
    assert promoted.position.delay_min == 7
    assert radar.live_anchored_count(as_of=ref_ts) >= 1

    # 2. Malformed payload rejected cleanly by railify_standard_v1 strict schema
    mode[0] = "malformed_extra"
    with pytest.raises(ConnectorPayloadError):
        provider.fetch_board(target_station, ref_ts)

    # Reset breaker after schema check and test auth secret redaction on upstream HTTP 500
    breaker.record_success()
    mode[0] = "auth_error_leak"
    with pytest.raises(ConnectorUpstreamError) as err_info:
        provider.fetch_board(target_station, ref_ts)
    assert secret_token not in str(err_info.value)
    assert "[REDACTED]" in str(err_info.value)
    assert secret_token not in redact_secrets(f"token={secret_token}", [secret_token])

    # 3. Timeouts -> RetryPolicy exponential backoff -> CircuitBreaker OPEN -> graceful fallback
    breaker.record_success()
    sleeps.clear()
    mode[0] = "timeout"

    rec_fail_1 = sweeper.sweep_station(target_station, as_of=ref_ts)
    assert rec_fail_1.status == "error"
    assert sleeps == [1.0]
    assert breaker.current_state() is CircuitState.CLOSED

    rec_fail_2 = sweeper.sweep_station(target_station, as_of=ref_ts)
    assert rec_fail_2.status == "error"
    assert breaker.current_state() is CircuitState.OPEN

    # Circuit is OPEN: sweeper telemetry reports degraded_circuit_open,
    # while /api/radar/active and /api/trains/nearby keep serving 200 cleanly.
    class _FakeLeaseMgr:
        lease_key = "test"

        def try_acquire(self, *, now: datetime | None = None) -> bool:
            return True

        def release(self) -> None:
            return None

    fake_svc = BackgroundSweeperService(
        sweeper,
        _FakeLeaseMgr(),  # type: ignore[arg-type]
        DEFAULT_JUNCTION_HUBS,
    )
    monkeypatch.setattr(main_module, "RADAR_ENGINE", radar)
    monkeypatch.setattr(main_module, "_SWEEPER_SERVICE", fake_svc)

    # After 48h eviction or baseline fallback, trains fall back to historical/schedule tiers
    radar.clear_runtime_mutations()
    with TestClient(main_module.app) as client:
        monkeypatch.setattr(main_module, "_SWEEPER_SERVICE", fake_svc)
        readyz = client.get("/readyz")
        assert readyz.status_code == 200
        readyz_json = readyz.json()
        assert readyz_json["sweeper_state"] == "degraded_circuit_open"
        assert readyz_json["last_sweep_age_sec"] is not None
        assert secret_token not in readyz.text

        pulse = client.get("/api/radar/pulse")
        assert pulse.status_code == 200
        assert pulse.json()["sweeper_state"] == "degraded_circuit_open"
        assert secret_token not in pulse.text

        active_resp = client.get("/api/radar/active")
        assert active_resp.status_code == 200
        active_trains = active_resp.json()["trains"]
        assert len(active_trains) > 0
        target_after = next(
            (t for t in active_trains if t["run_id"] == target_train.run_id),
            None,
        )
        assert target_after is not None
        assert target_after["confidence_tier"] in {
            "historical_estimated",
            "schedule_estimated",
            "delay_adjusted",
        }
        assert target_after["delay_min"] != 7

        nearby_resp = client.get("/api/trains/nearby?lat=26.4539&lon=80.3512&radius_km=5")
        assert nearby_resp.status_code == 200


def test_multi_worker_lease_contention_and_hub_rotation(tmp_path: Path) -> None:
    db_path = (tmp_path / "lease_rotation.sqlite").resolve()
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    config = Config(str(Path("alembic.ini").resolve()))
    config.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(config, "head")
    db_engine = create_database_engine(db_url)

    bundle = load_radar_schedule_bundle(Path("data/phase2/dual-corridor-schedules.v1.json"))
    radar = RadarEngine(bundle)

    swept_stations: list[str] = []

    class _RecordingProvider:
        name = "recording"
        source = "recording_http"

        def fetch_board(self, station_code: str, as_of: datetime):  # type: ignore[no-untyped-def]
            from app.connectors import JunctionBoardPayload

            swept_stations.append(station_code)
            return JunctionBoardPayload(
                station_code=station_code,
                swept_at=as_of.isoformat(),
                provider=self.name,
                entries=[],
            )

    t0 = datetime(2026, 7, 2, 12, 0, 0, tzinfo=UTC)
    mgr_a = SweeperLeaseManager(db_engine, holder_id="worker-a", lease_ttl_seconds=60)
    mgr_b = SweeperLeaseManager(db_engine, holder_id="worker-b", lease_ttl_seconds=60)

    sweeper_a = JunctionSweeper(radar, _RecordingProvider(), db_engine=db_engine)
    sweeper_b = JunctionSweeper(radar, _RecordingProvider(), db_engine=db_engine)
    svc_a = BackgroundSweeperService(
        sweeper_a, mgr_a, DEFAULT_JUNCTION_HUBS, stations_per_tick=4
    )
    svc_b = BackgroundSweeperService(
        sweeper_b, mgr_b, DEFAULT_JUNCTION_HUBS, stations_per_tick=4
    )

    # Tick 1: Worker A acquires lease and sweeps first 4 hubs; Worker B skips
    res_a1 = svc_a.run_once(now=t0)
    res_b1 = svc_b.run_once(now=t0 + timedelta(seconds=10))
    assert res_a1 is not None and len(res_a1) == 4
    assert res_b1 is None
    assert swept_stations == list(DEFAULT_JUNCTION_HUBS[:4])

    # Tick 2: Worker A rotates to next 4 hubs while lease is active
    res_a2 = svc_a.run_once(now=t0 + timedelta(seconds=20))
    assert res_a2 is not None
    assert swept_stations == list(DEFAULT_JUNCTION_HUBS[:8])

    # Tick 3: Lease expires -> Worker B takes over cleanly and sweeps
    res_b2 = svc_b.run_once(now=t0 + timedelta(seconds=95))
    assert res_b2 is not None and len(res_b2) == 4
    assert swept_stations == list(DEFAULT_JUNCTION_HUBS[:8]) + list(DEFAULT_JUNCTION_HUBS[:4])

    # Tick 4 on Worker A wraps across remaining hubs (BZA, BRC, PUNE, LKO)
    mgr_b.release()
    res_a3 = svc_a.run_once(now=t0 + timedelta(seconds=100))
    assert res_a3 is not None
    assert swept_stations[-4:] == list(DEFAULT_JUNCTION_HUBS[8:12])
    db_engine.dispose()


def test_run_events_48h_eviction_keeps_memory_bounded() -> None:
    bundle = load_radar_schedule_bundle(Path("data/phase2/dual-corridor-schedules.v1.json"))
    radar = RadarEngine(bundle)
    now_ist = radar.reference_time_ist
    train = bundle.run_instances[0]
    station = bundle.templates[0].origin_code

    # Seed 200 stale events (>48h old) and 2 fresh events (<=48h)
    for i in range(200):
        stale_ts = now_ist - timedelta(hours=49, minutes=i)
        ev = RunEvent(
            id=f"stale-{i}",
            train_number=train.train_number,
            start_date_ist=train.start_date_ist,
            station_code=station,
            event_type="dep",
            observed_at=stale_ts.isoformat(),
            delay_min=3,
            source="junction_board_http",
            confidence="confirmed",
        )
        radar.ingest_run_event(
            ev,
            idempotency_key=(
                f"{train.train_number}:{train.start_date_ist}",
                station,
                "dep",
                "junction_board_http",
                f"bucket-stale-{i}",
            ),
        )

    for j in range(2):
        fresh_ts = now_ist - timedelta(hours=j * 2)
        ev = RunEvent(
            id=f"fresh-{j}",
            train_number=train.train_number,
            start_date_ist=train.start_date_ist,
            station_code=station,
            event_type="dep",
            observed_at=fresh_ts.isoformat(),
            delay_min=1,
            source="junction_board_http",
            confidence="confirmed",
        )
        radar.ingest_run_event(
            ev,
            idempotency_key=(
                f"{train.train_number}:{train.start_date_ist}",
                station,
                "dep",
                "junction_board_http",
                f"bucket-fresh-{j}",
            ),
        )

    evicted = radar.evict_stale_events(as_of=now_ist, max_age_hours=48.0)
    assert evicted == 200
    remaining_ids = {
        ev.id
        for ev_list in radar.events.values()
        for ev in ev_list
        if ev.id.startswith(("stale-", "fresh-"))
    }
    assert remaining_ids == {"fresh-0", "fresh-1"}
    assert len(radar._event_idempotency_keys) == 2


def test_reverse_proxy_security_metrics_block_xff_and_pmtiles_range(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pmtiles_file = tmp_path / "test.pmtiles"
    _make_sample_pmtiles(pmtiles_file)
    monkeypatch.setattr(main_module, "PMTILES_PATH", pmtiles_file)
    monkeypatch.setattr(
        main_module,
        "TRUSTED_PROXIES",
        (ipaddress.ip_network("172.29.0.0/24"),),
    )

    # Trusted proxy X-Forwarded-For extraction vs untrusted peer spoofing
    with TestClient(main_module.app, client=("172.29.0.2", 50000)) as proxy_client:
        external_metrics = proxy_client.get(
            "/api/metrics",
            headers={"X-Forwarded-For": "203.0.113.42"},
        )
        assert external_metrics.status_code == 403

        internal_metrics = proxy_client.get(
            "/api/metrics",
            headers={"X-Forwarded-For": "172.29.0.10"},
        )
        assert internal_metrics.status_code == 200

        # Range: bytes=0-4095 returns 206 Partial Content without proxy gzip
        range_resp = proxy_client.get(
            "/api/tiles/india-rail.pmtiles",
            headers={"Range": "bytes=0-127", "Accept-Encoding": "gzip"},
        )
        assert range_resp.status_code == 206
        assert range_resp.headers["content-range"].startswith("bytes 0-127/")
        assert "gzip" not in range_resp.headers.get("content-encoding", "").lower()
        assert "content-security-policy" in range_resp.headers

        # verify_operational_smoke against TestClient adapter
        def testclient_fetcher(url: str, headers=None) -> ProbeResponse:  # type: ignore[no-untyped-def]
            from urllib.parse import urlparse

            parsed = urlparse(url)
            target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            req_headers = dict(headers or {})
            req_headers.setdefault("X-Forwarded-For", "203.0.113.42")
            resp = proxy_client.get(target, headers=req_headers)
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            resp_headers.setdefault(
                "strict-transport-security", "max-age=31536000; includeSubDomains"
            )
            return ProbeResponse(
                status=resp.status_code, headers=resp_headers, body=resp.content
            )

        smoke = verify_operational_smoke(
            "https://railify.example",
            allow_local=False,
            expected_provenance="real_timetable",
            require_pmtiles=True,
            verify_metrics_blocked=True,
            fetcher=testclient_fetcher,
        )
        assert smoke.data_provenance == "real_timetable"
        assert smoke.metrics_blocked is True
        assert smoke.statuses["/api/tiles/india-rail.pmtiles"] == 206


def test_load_national_to_postgres_idempotent_and_ewkb_parsing(tmp_path: Path) -> None:
    # Build source SQLite DB populated from dual-corridor fixtures
    src_db = (tmp_path / "src_national.sqlite").resolve()
    src_url = f"sqlite+pysqlite:///{src_db.as_posix()}"
    cfg = Config(str(Path("alembic.ini").resolve()))
    cfg.set_main_option("sqlalchemy.url", src_url)
    command.upgrade(cfg, "head")

    bundle = load_radar_schedule_bundle(Path("data/phase2/dual-corridor-schedules.v1.json"))
    net = json.loads(Path("data/phase2/dual-corridor.v1.json").read_text(encoding="utf-8"))
    con = sqlite3.connect(src_db)
    con.execute("INSERT INTO datasets (id, name) VALUES ('nat-test', 'National Test')")
    con.execute(
        "INSERT INTO dataset_versions VALUES "
        "('nat-test@1.0.0', 'nat-test', '1.0.0', 'open', 0, ?, 'OSM', "
        "'https://download.geofabrik.de/asia/india.html', 'ODbL-1.0', "
        "'2026-07-01T00:00:00Z', 'test')",
        ("a" * 64,),
    )
    for idx, st in enumerate(net["stations"]):
        con.execute(
            "INSERT INTO stations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "nat-test@1.0.0",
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
                "nat-test@1.0.0",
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
            "INSERT INTO train_templates ("
            "train_number, name, category, rake_type, livery, run_days_bitmask, "
            "origin_code, destination_code, corridor_3d_ready, valid_from, valid_to, "
            "source_dataset_version_id, provenance_json, data_provenance"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                "nat-test@1.0.0",
                "{}",
                "real_timetable",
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
    con.commit()
    con.close()

    # Load into fresh target DB and verify idempotency on second invocation
    dst_db = (tmp_path / "dst_postgres_sim.sqlite").resolve()
    dst_url = f"sqlite+pysqlite:///{dst_db.as_posix()}"

    res1 = load_national_to_postgres(
        sqlite_path=src_db,
        database_url=dst_url,
        run_migrations=True,
    )
    assert res1["data_provenance"] == "real_timetable"
    assert res1["inserted_counts"]["stations"] == len(net["stations"])
    assert res1["inserted_counts"]["train_templates"] == len(bundle.templates)

    res2 = load_national_to_postgres(
        sqlite_path=src_db,
        database_url=dst_url,
        run_migrations=False,
    )
    assert all(count == 0 for count in res2["inserted_counts"].values())

    dst_engine = create_database_engine(dst_url)
    assert "sweeper_leases" in inspect(dst_engine).get_table_names()
    dst_engine.dispose()

    pg_rt = load_postgres_runtime(dst_url)
    assert pg_rt.radar_engine.data_provenance == "real_timetable"
    assert len(pg_rt.radar_engine.templates) == len(bundle.templates)

    # Verify PostGIS EWKB hex LineString decoding
    ewkb = (
        struct.pack("<BIII", 1, 0x20000002, 4326, 2)
        + struct.pack("<dd", 77.22, 28.64)
        + struct.pack("<dd", 80.35, 26.45)
    ).hex()
    parsed_pts = _parse_linestring_wkt(ewkb)
    assert len(parsed_pts) == 2
    assert parsed_pts[0] == pytest.approx((77.22, 28.64))
    assert parsed_pts[1] == pytest.approx((80.35, 26.45))
