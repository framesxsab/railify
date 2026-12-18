"""Benchmark Phase 1 national-scale validation, indexing, viewport, and metrics latency."""

from __future__ import annotations

import csv
import math
import re
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

import app.main as main_module
from app.data_contracts import (
    DataClassification,
    Dataset,
    DatasetVersion,
    Direction,
    Gauge,
    Geometry,
    ImportBundle,
    Provenance,
    Section,
    State,
    Station,
    Zone,
    validate_bundle,
)
from app.graph_intelligence import GraphIntelligence
from app.graph_snapshots import build_graph_snapshot

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CANDIDATES_CSV = PROJECT_ROOT / "data" / "local" / "india-260701-station-candidates.csv"
CODE_RE = re.compile(r"^[A-Z0-9]{2,8}$")


def legacy_validate_bundle_count(bundle: ImportBundle) -> tuple[int, int]:
    """Inline copy of the pre-Phase-1 O(V^2 + E^2) list.count() duplicate check."""

    station_codes = [station.code for station in bundle.stations]
    dup_stations = sorted({code for code in station_codes if station_codes.count(code) > 1})
    section_ids = [section.id for section in bundle.sections]
    dup_sections = sorted({sid for sid in section_ids if section_ids.count(sid) > 1})
    return len(dup_stations), len(dup_sections)


def percentile_ms(samples_ms: list[float], pct: float) -> float:
    ordered = sorted(samples_ms)
    if not ordered:
        return 0.0
    idx = min(len(ordered) - 1, max(0, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[idx]


def load_national_benchmark_bundle() -> ImportBundle:
    if not CANDIDATES_CSV.is_file():
        print(
            f"Missing candidate CSV at {CANDIDATES_CSV}. "
            "Run scripts/extract_osm_station_candidates.py first.",
            file=sys.stderr,
        )
        sys.exit(1)

    prov = Provenance(
        source_name="OSM Geofabrik India station candidates (benchmark)",
        source_url="https://download.geofabrik.de/asia/india.html",
        license="ODbL-1.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="synthetic nearest-neighbour benchmark topology",
    )
    stations: list[Station] = []
    seen_codes: set[str] = set()
    with CANDIDATES_CSV.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            code = (row.get("code") or "").strip().upper()
            if not CODE_RE.match(code) or code in seen_codes:
                continue
            lon = float(row["longitude"])
            lat = float(row["latitude"])
            name = (row.get("name") or "").strip() or code
            seen_codes.add(code)
            stations.append(
                Station(
                    id=f"station:{code}",
                    code=code,
                    name=name,
                    state=State(code="XX", name="Unknown"),
                    zone=Zone(code="UNKN", name="Unknown"),
                    latitude=lat,
                    longitude=lon,
                    provenance=prov,
                )
            )

    # Grid-indexed 2-nearest-neighbour synthetic links
    cell_deg = 0.5
    grid: dict[tuple[int, int], list[Station]] = {}
    for st in stations:
        cell = (math.floor(st.latitude / cell_deg), math.floor(st.longitude / cell_deg))
        grid.setdefault(cell, []).append(st)

    sections_by_pair: dict[tuple[str, str], Section] = {}
    for st in stations:
        cx = math.floor(st.longitude / cell_deg)
        cy = math.floor(st.latitude / cell_deg)
        candidates: list[tuple[float, Station]] = []
        radius = 1
        while len(candidates) < 3 and radius <= 12:
            candidates = []
            for dy in range(-radius, radius + 1):
                for dx in range(-radius, radius + 1):
                    for other in grid.get((cy + dy, cx + dx), ()):
                        if other.code == st.code:
                            continue
                        dist_deg = math.hypot(
                            other.longitude - st.longitude, other.latitude - st.latitude
                        )
                        candidates.append((dist_deg, other))
            radius += 2
        candidates.sort(key=lambda item: (item[0], item[1].code))
        for dist_deg, other in candidates[:2]:
            left, right = (st, other) if st.code < other.code else (other, st)
            pair = (left.code, right.code)
            if pair in sections_by_pair:
                continue
            dist_km = max(round(dist_deg * 111.0, 3), 0.1)
            sections_by_pair[pair] = Section(
                id=f"section:{left.code}-{right.code}",
                from_code=left.code,
                to_code=right.code,
                gauge=Gauge.BROAD,
                direction=Direction.BIDIRECTIONAL,
                distance_km=dist_km,
                geometry=Geometry(
                    coordinates=[
                        (left.longitude, left.latitude),
                        (right.longitude, right.latitude),
                    ]
                ),
                provenance=prov,
            )

    return ImportBundle(
        dataset=DatasetVersion(
            dataset=Dataset(
                id="india-national-benchmark",
                name="India national scale synthetic benchmark",
            ),
            version="1.0.0",
            classification=DataClassification.OPEN,
            synthetic=True,
            provenance=prov,
        ),
        stations=stations,
        sections=sorted(sections_by_pair.values(), key=lambda sec: sec.id),
    )


def main() -> None:
    bundle = load_national_benchmark_bundle()
    station_count = len(bundle.stations)
    section_count = len(bundle.sections)
    print(f"Loaded benchmark bundle: {station_count} stations, {section_count} sections")

    t0 = time.perf_counter()
    legacy_validate_bundle_count(bundle)
    old_validate_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    report = validate_bundle(bundle)
    new_validate_ms = (time.perf_counter() - t0) * 1000.0
    assert report.is_valid

    t0 = time.perf_counter()
    snapshot = build_graph_snapshot(bundle)
    snapshot_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    gi = GraphIntelligence(snapshot, "national benchmark", "Synthetic benchmark graph.")
    init_ms = (time.perf_counter() - t0) * 1000.0

    sample_queries = [st.code[:3] for st in bundle.stations[:100]] + [
        st.name.split()[0] for st in bundle.stations[100:200]
    ]
    search_times: list[float] = []
    for query in sample_queries:
        s0 = time.perf_counter()
        gi.search_stations(query, limit=20)
        search_times.append((time.perf_counter() - s0) * 1000.0)

    nearby_times: list[float] = []
    for st in bundle.stations[:200]:
        n0 = time.perf_counter()
        gi.nearby_stations(st.latitude, st.longitude, radius_km=25.0, limit=20)
        nearby_times.append((time.perf_counter() - n0) * 1000.0)

    # Swap DEMO_BUNDLE / DEMO_GRAPH in memory to benchmark FastAPI viewport & metrics endpoint
    orig_bundle = main_module.DEMO_BUNDLE
    orig_graph = main_module.DEMO_GRAPH
    try:
        main_module.DEMO_BUNDLE = bundle
        main_module.DEMO_GRAPH = gi
        main_module._ensure_network_cache()
        main_module._ensure_section_index()

        client = TestClient(main_module.app)
        assert client.get("/api/health").status_code == 200
        main_module.request_times.clear()

        vp_z5_times: list[float] = []
        for i in range(100):
            lon = 72.0 + (i % 10) * 1.5
            lat = 12.0 + (i // 10) * 1.5
            bbox = f"{lon},{lat},{lon + 18},{lat + 18}"
            v0 = time.perf_counter()
            resp = client.get("/api/network/viewport", params={"bbox": bbox, "zoom": 5})
            assert resp.status_code == 200
            vp_z5_times.append((time.perf_counter() - v0) * 1000.0)

        main_module.request_times.clear()
        vp_z10_times: list[float] = []
        for i in range(100):
            lon = 75.0 + (i % 10) * 0.6
            lat = 20.0 + (i // 10) * 0.6
            bbox = f"{lon},{lat},{lon + 2},{lat + 2}"
            v0 = time.perf_counter()
            resp = client.get("/api/network/viewport", params={"bbox": bbox, "zoom": 10})
            assert resp.status_code == 200
            vp_z10_times.append((time.perf_counter() - v0) * 1000.0)

        main_module.request_times.clear()
        t_warm_start = time.perf_counter()
        worker = gi.start_warm_metrics_background()
        p0 = time.perf_counter()
        profile_resp = client.get(f"/api/stations/{bundle.stations[0].code}")
        profile_while_warming_ms = (time.perf_counter() - p0) * 1000.0
        assert profile_resp.status_code == 200
        profile_status = profile_resp.json()["metrics"]["metrics_status"]
        assert profile_status in {"computing", "ready"}
        if worker is not None:
            worker.join(timeout=120.0)
        warmup_ms = (time.perf_counter() - t_warm_start) * 1000.0
        assert profile_while_warming_ms < 100.0, (
            f"profile request during warm-up took {profile_while_warming_ms:.2f} ms"
        )
    finally:
        main_module.DEMO_BUNDLE = orig_bundle
        main_module.DEMO_GRAPH = orig_graph
        main_module._ensure_network_cache()
        main_module._ensure_section_index()
        main_module.request_times.clear()

    print("\n| Benchmark | Metric | Result |")
    print("|---|---|---|")
    print(f"| Dataset size | Stations / Sections | {station_count} / {section_count} |")
    print(f"| `validate_bundle` (old `list.count`) | Wall time | {old_validate_ms:.2f} ms |")
    print(f"| `validate_bundle` (new `Counter`) | Wall time | {new_validate_ms:.2f} ms |")
    print(f"| `build_graph_snapshot` | Wall time | {snapshot_ms:.2f} ms |")
    print(f"| `GraphIntelligence.__init__` | Wall time | {init_ms:.2f} ms |")
    print(
        f"| `search_stations` (200 queries) | p50 / p95 | "
        f"{percentile_ms(search_times, 50):.3f} ms / {percentile_ms(search_times, 95):.3f} ms |"
    )
    print(
        f"| `nearby_stations` (200 queries) | p50 / p95 | "
        f"{percentile_ms(nearby_times, 50):.3f} ms / {percentile_ms(nearby_times, 95):.3f} ms |"
    )
    print(
        f"| `GET /api/network/viewport` z5 (100x) | p50 / p95 | "
        f"{percentile_ms(vp_z5_times, 50):.2f} ms / {percentile_ms(vp_z5_times, 95):.2f} ms |"
    )
    print(
        f"| `GET /api/network/viewport` z10 (100x) | p50 / p95 | "
        f"{percentile_ms(vp_z10_times, 50):.2f} ms / {percentile_ms(vp_z10_times, 95):.2f} ms |"
    )
    print(f"| Sampled betweenness (256 pivots) | Background warm-up | {warmup_ms:.1f} ms |")
    print(
        f"| `GET /api/stations/{{code}}` during warm-up | Latency / status | "
        f"{profile_while_warming_ms:.2f} ms (`{profile_status}`) |"
    )


if __name__ == "__main__":
    main()
