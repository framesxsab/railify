"""Benchmark Phase 2/3 radar and bidirectional trackside API latency and payload size."""

from __future__ import annotations

import math
import time

from fastapi.testclient import TestClient

import app.main as main_module


def percentile(samples: list[float], pct: float) -> float:
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    idx = min(len(ordered) - 1, max(0, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[idx]


def _benchmark_endpoint(
    client: TestClient, url: str, runs: int = 100
) -> tuple[float, float, float, dict[str, object]]:
    warm = client.get(url)
    assert warm.status_code == 200
    payload_kb = len(warm.content) / 1024.0
    body = warm.json()

    main_module.request_times.clear()
    latencies_ms: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        resp = client.get(url)
        assert resp.status_code == 200
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    main_module.request_times.clear()
    return payload_kb, percentile(latencies_ms, 50), percentile(latencies_ms, 95), body


def main() -> None:
    nearby_url = (
        "/api/trains/nearby?lat=26.023507&lon=80.679255&radius_km=5&from_min=-15&to_min=30"
    )
    with TestClient(main_module.app) as client:
        kb_active, p50_active, p95_active, active_body = _benchmark_endpoint(
            client, "/api/radar/active"
        )
        kb_nearby, p50_nearby, p95_nearby, nearby_body = _benchmark_endpoint(
            client, nearby_url
        )

    trains = active_body.get("trains", [])
    just_passed = nearby_body.get("just_passed", [])
    approaching = nearby_body.get("approaching", [])
    print(
        f"GET /api/radar/active (100 runs): {len(trains)} active trains, "
        f"payload={kb_active:.2f} KB, p50={p50_active:.3f} ms, p95={p95_active:.3f} ms"
    )
    print(
        f"GET /api/trains/nearby (100 runs): just_passed={len(just_passed)}, "
        f"approaching={len(approaching)}, payload={kb_nearby:.2f} KB, "
        f"p50={p50_nearby:.3f} ms, p95={p95_nearby:.3f} ms"
    )


if __name__ == "__main__":
    main()
