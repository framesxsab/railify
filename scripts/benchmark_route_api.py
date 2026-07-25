"""Measure bounded demo-route API latency on the current local hardware."""

from __future__ import annotations

import argparse
import json
import math
import platform
import sys
import time

from fastapi.testclient import TestClient

from app.main import RATE_LIMIT_MAX_REQUESTS, app, request_times


def percentile(values: list[float], quantile: float) -> float:
    """Return the nearest-rank percentile for a non-empty sequence in milliseconds."""

    ordered = sorted(values)
    index = max(0, math.ceil(quantile * len(ordered)) - 1)
    return ordered[index]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs",
        type=int,
        default=100,
        help=f"Number of route requests to time (1-{RATE_LIMIT_MAX_REQUESTS - 1}).",
    )
    args = parser.parse_args()
    if not 1 <= args.runs < RATE_LIMIT_MAX_REQUESTS:
        raise SystemExit(f"--runs must be between 1 and {RATE_LIMIT_MAX_REQUESTS - 1}")

    request_times.clear()
    timings_ms: list[float] = []
    with TestClient(app) as client:
        warmup = client.get("/api/routes", params={"from_code": "NDLS", "to_code": "CSB"})
        if warmup.status_code != 200:
            raise SystemExit(f"warmup route request failed: {warmup.status_code}")
        for _ in range(args.runs):
            started = time.perf_counter_ns()
            response = client.get("/api/routes", params={"from_code": "NDLS", "to_code": "CSB"})
            elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
            if response.status_code != 200:
                raise SystemExit(f"route request failed: {response.status_code}")
            timings_ms.append(elapsed_ms)

    print(
        json.dumps(
            {
                "dataset": "north-central-demo.v1",
                "runs": args.runs,
                "p50_ms": round(percentile(timings_ms, 0.5), 3),
                "p95_ms": round(percentile(timings_ms, 0.95), 3),
                "python": sys.version.split()[0],
                "platform": platform.platform(),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
