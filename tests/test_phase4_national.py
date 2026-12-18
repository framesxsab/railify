from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.data_contracts import (
    Direction,
    Gauge,
    Geometry,
    Provenance,
    Section,
    State,
    Station,
    Zone,
)
from app.radar_contracts import (
    RadarScheduleBundle,
    TrainRouteLeg,
    TrainRunInstance,
    TrainTemplate,
    TrainTemplateStop,
)
from app.radar_engine import IST, RadarEngine
from app.tiles import PmTilesReader, decode_mvt_tile, lonlat_to_tile_xy
from scripts.build_national_corridors import evaluate_topology_gates
from scripts.build_national_tiles import build_pmtiles_from_network


def _prov() -> Provenance:
    return Provenance(
        source_name="Phase 4 test fixture",
        source_url="https://example.test/phase4",  # type: ignore[arg-type]
        license="CC0-1.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="deterministic test fixture",
    )


def test_topology_gates_detect_backbone_heritage_islands_and_orphans() -> None:
    prov = _prov()
    codes = ["AAA", "BBB", "CCC", "DDD", "EEE", "HER1", "HER2", "ORPH"]
    stations = [
        Station(
            id=f"station:{c}",
            code=c,
            name=c,
            state=State(code="IN", name="India"),
            zone=Zone(code="IR", name="Indian Railways"),
            latitude=26.0 + i * 0.1,
            longitude=80.0 + i * 0.1,
            provenance=prov,
        )
        for i, c in enumerate(codes)
    ]
    sections = [
        Section(
            id="section:AAA-BBB",
            from_code="AAA",
            to_code="BBB",
            gauge=Gauge.BROAD,
            direction=Direction.BIDIRECTIONAL,
            distance_km=12.0,
            geometry=Geometry(coordinates=[(80.0, 26.0), (80.1, 26.1)]),
            provenance=prov,
        ),
        Section(
            id="section:BBB-CCC",
            from_code="BBB",
            to_code="CCC",
            gauge=Gauge.BROAD,
            direction=Direction.BIDIRECTIONAL,
            distance_km=12.0,
            geometry=Geometry(coordinates=[(80.1, 26.1), (80.2, 26.2)]),
            provenance=prov,
        ),
        Section(
            id="section:CCC-DDD",
            from_code="CCC",
            to_code="DDD",
            gauge=Gauge.BROAD,
            direction=Direction.BIDIRECTIONAL,
            distance_km=12.0,
            geometry=Geometry(coordinates=[(80.2, 26.2), (80.3, 26.3)]),
            provenance=prov,
        ),
        Section(
            id="section:DDD-EEE",
            from_code="DDD",
            to_code="EEE",
            gauge=Gauge.BROAD,
            direction=Direction.BIDIRECTIONAL,
            distance_km=12.0,
            geometry=Geometry(coordinates=[(80.3, 26.3), (80.4, 26.4)]),
            provenance=prov,
        ),
        Section(
            id="section:HER1-HER2",
            from_code="HER1",
            to_code="HER2",
            gauge=Gauge.NARROW,
            direction=Direction.BIDIRECTIONAL,
            distance_km=8.0,
            geometry=Geometry(coordinates=[(80.5, 26.5), (80.6, 26.6)]),
            provenance=prov,
        ),
    ]

    report, comp_lookup = evaluate_topology_gates(
        dataset_id="test-nat",
        dataset_version="1.0.0",
        reconciled_count=10,
        stations=stations,
        sections=sections,
        unsnapped_count=2,
        railway_way_count=100,
        referenced_node_count=500,
        pass1_sec=0.1,
        pass2_sec=0.1,
        compress_sec=0.1,
        total_sec=0.3,
        min_snapped_stations=5,
        min_broad_gauge_coverage_pct=60.0,
    )
    assert report.topology_gate_passed is True
    assert report.largest_broad_gauge_stations == 5
    assert report.largest_broad_gauge_coverage_pct == pytest.approx(62.5)
    assert report.heritage_island_components == 1
    assert report.orphan_stations == 1
    assert comp_lookup["AAA"][2] is True
    assert comp_lookup["HER1"][2] is False


def test_pmtiles_range_serving_and_mvt_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pmtiles_path = tmp_path / "test-india.pmtiles"
    stations = [
        ("NDLS", "New Delhi", 77.22, 28.64),
        ("GZB", "Ghaziabad", 77.43, 28.65),
        ("CNB", "Kanpur", 80.35, 26.45),
        ("PRYJ", "Prayagraj", 81.83, 25.45),
    ]
    sections = [
        ("section:NDLS-GZB", "NDLS", "GZB", "broad", [(77.22, 28.64), (77.43, 28.65)]),
        ("section:GZB-CNB", "GZB", "CNB", "broad", [(77.43, 28.65), (80.35, 26.45)]),
        ("section:CNB-PRYJ", "CNB", "PRYJ", "broad", [(80.35, 26.45), (81.83, 25.45)]),
        ("section:NDLS-CNB", "NDLS", "CNB", "broad", [(77.22, 28.64), (80.35, 26.45)]),
    ]
    info = build_pmtiles_from_network(stations, sections, pmtiles_path, min_zoom=4, max_zoom=10)
    assert info["size_bytes"] > 127
    assert info["total_tiles"] > 0

    reader = PmTilesReader(pmtiles_path)
    tx, ty = lonlat_to_tile_xy(77.22, 28.64, 10)
    raw_mvt = reader.get_tile_mvt(10, tx, ty)
    assert raw_mvt is not None
    decoded = decode_mvt_tile(raw_mvt)
    assert "sections" in decoded
    assert "stations" in decoded
    assert any(f["properties"]["code"] == "NDLS" for f in decoded["stations"])

    monkeypatch.setattr(main_module, "PMTILES_PATH", pmtiles_path)
    monkeypatch.setattr(main_module, "_PMTILES_READER_CACHE", None)

    with TestClient(main_module.app) as client:
        hdr_resp = client.get(
            "/api/tiles/india-rail.pmtiles",
            headers={"Range": "bytes=0-126"},
        )
        assert hdr_resp.status_code == 206
        assert hdr_resp.headers["accept-ranges"] == "bytes"
        assert hdr_resp.headers["content-range"].startswith("bytes 0-126/")
        assert hdr_resp.content[:8] == b"PMTiles\x03"

        bad_range = client.get(
            "/api/tiles/india-rail.pmtiles",
            headers={"Range": "bytes=999999999-"},
        )
        assert bad_range.status_code == 416

        tile_resp = client.get(f"/api/tiles/10/{tx}/{ty}.mvt")
        assert tile_resp.status_code == 200
        assert tile_resp.headers["content-type"].startswith("application/vnd.mapbox-vector-tile")
        assert "stations" in decode_mvt_tile(tile_resp.content)

        empty_resp = client.get("/api/tiles/10/0/0.mvt")
        assert empty_resp.status_code == 204


def test_zoom_decluttering_compact_wire_pulse_and_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prov = _prov()
    chk = "d" * 64
    templates: list[TrainTemplate] = []
    stops: list[TrainTemplateStop] = []
    legs: list[TrainRouteLeg] = []
    runs: list[TrainRunInstance] = []

    for i in range(320):
        num = f"{30000 + i:05d}"
        cat = "vande_bharat" if i < 20 else ("rajdhani" if i < 40 else "express")
        livery = "saffron_white" if cat == "vande_bharat" else "utkrisht_blue"
        lon_a = 77.0 + (i % 20) * 0.15
        lat_a = 25.0 + (i // 20) * 0.25
        lon_b = lon_a + 0.12
        lat_b = lat_a + 0.10
        sec_id = f"section:S{i:03d}A-S{i:03d}B"
        # Group several trains onto a shared bottleneck section for pulse ranking
        if i in {5, 6, 7, 8}:
            sec_id = "section:NDLS-CNB"
            lon_a, lat_a, lon_b, lat_b = 77.22, 28.64, 80.35, 26.45
        templates.append(
            TrainTemplate(
                train_number=num,
                name=f"Train {num}",
                category=cat,
                rake_type="LHB-18",
                livery=livery,
                run_days_bitmask=127,
                origin_code=f"A{i:03d}",
                destination_code=f"B{i:03d}",
                corridor_3d_ready=False,
                valid_from="2026-01-01",
                data_provenance="synthetic_scale_fixture",
                provenance=prov,
            )
        )
        stops.extend(
            [
                TrainTemplateStop(
                    train_number=num,
                    seq=1,
                    station_code=f"A{i:03d}",
                    is_halt=True,
                    arr_offset_min=None,
                    dep_offset_min=800,
                    min_halt_min=0,
                    dist_km=0.0,
                ),
                TrainTemplateStop(
                    train_number=num,
                    seq=2,
                    station_code=f"B{i:03d}",
                    is_halt=True,
                    arr_offset_min=950,
                    dep_offset_min=None,
                    min_halt_min=0,
                    dist_km=50.0,
                ),
            ]
        )
        legs.append(
            TrainRouteLeg(
                train_number=num,
                from_seq=1,
                to_seq=2,
                from_code=f"A{i:03d}",
                to_code=f"B{i:03d}",
                section_ids=[sec_id],
                start_cum_km=0.0,
                end_cum_km=50.0,
                coordinates=[(lon_a, lat_a), (lon_b, lat_b)],
                vertex_cum_km=[0.0, 50.0],
                graph_checksum=chk,
            )
        )
        runs.append(
            TrainRunInstance(
                train_number=num,
                start_date_ist="2026-07-02",
                status="running",
                delay_min=25 if i < 60 else 0,
                confidence_tier="delay_adjusted" if i < 60 else "schedule_estimated",
                uncertainty_km=1.5,
                source="synthetic_scale_benchmark",
                updated_at="2026-07-02T14:30:00+05:30",
            )
        )

    bundle = RadarScheduleBundle(
        dataset_id="phase4-scale-test",
        dataset_version="1.0.0",
        graph_checksum=chk,
        reference_time_ist="2026-07-02T14:30:00+05:30",
        data_provenance="synthetic_scale_fixture",
        templates=templates,
        stops=stops,
        route_legs=legs,
        run_instances=runs,
        run_events=[],
    )
    engine = RadarEngine(bundle)
    monkeypatch.setattr(main_module, "RADAR_ENGINE", engine)

    with TestClient(main_module.app) as client:
        z5 = client.get("/api/radar/active?bbox=68,6,97,36&zoom=5")
        assert z5.status_code == 200
        z5_body = z5.json()
        assert z5_body["data_provenance"] == "synthetic_scale_fixture"
        assert z5_body["total_active_in_bbox"] == 320
        assert len(z5_body["trains"]) == 250
        # Flagships must be prioritized in z5 decluttered slice
        flagships = [
            t for t in z5_body["trains"] if t["category"] in {"vande_bharat", "rajdhani"}
        ]
        assert len(flagships) == 40
        # Compact payload check (no leg_coords / position_basis)
        first_serialized = json.dumps(z5_body["trains"][0], separators=(",", ":"))
        assert "leg_coords" not in z5_body["trains"][0]
        assert "position_basis" not in z5_body["trains"][0]
        assert len(first_serialized.encode("utf-8")) < 420

        z10 = client.get("/api/radar/active?bbox=68,6,97,36&zoom=10")
        assert z10.status_code == 200
        assert len(z10.json()["trains"]) == 320

        pulse = client.get("/api/radar/pulse")
        assert pulse.status_code == 200
        p_body = pulse.json()
        assert p_body["active_trains"] == 320
        assert p_body["data_provenance"] == "synthetic_scale_fixture"
        assert p_body["top_bottlenecks"][0]["section_id"] == "section:NDLS-CNB"
        assert p_body["top_bottlenecks"][0]["active_train_count"] == 4
        assert datetime.fromisoformat(p_body["query_time_ist"]).tzinfo == IST
