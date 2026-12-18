"""Single reproducible release-preflight gate for Railify v1.0.0-rc.1."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = PROJECT_ROOT / "frontend"
NATIONAL_DB = PROJECT_ROOT / "data" / "local" / "railify-national.db"


def _run_step(name: str, cmd: list[str], *, cwd: Path = PROJECT_ROOT) -> float:
    print(f"\n==> [{name}] {' '.join(cmd)}", flush=True)
    t0 = time.perf_counter()
    shell_needed = os.name == "nt" and cmd[0] in {"npm", "npx"}
    proc = subprocess.run(cmd, cwd=cwd, shell=shell_needed)
    elapsed = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"Preflight step '{name}' failed with exit code {proc.returncode}")
    print(f"    PASS ({elapsed:.2f}s)", flush=True)
    return elapsed


def _check_national_sqlite_latency() -> dict[str, object]:
    print(
        "\n==> [national_sqlite_check] Booting lazy national runtime & probing endpoints",
        flush=True,
    )
    code = """
import json, os, subprocess, time
from fastapi.testclient import TestClient

os.environ["RAILIFY_RUNTIME_BACKEND"] = "national_sqlite"
t0 = time.perf_counter()
import app.main as m
boot_s = time.perf_counter() - t0

def p95(samples):
    s = sorted(samples)
    return s[min(len(s)-1, int(0.95 * len(s)))]

with TestClient(m.app) as client:
    readyz = client.get("/readyz")
    assert readyz.status_code == 200, readyz.text
    assert readyz.json()["backend_mode"] == "national_sqlite"
    assert readyz.json()["data_provenance"] == "real_timetable"
    assert all(
        t.data_provenance == "real_timetable"
        for t in m.RADAR_ENGINE.templates.values()
    ), "Found non-real_timetable train in national_sqlite runtime"

    # Warm once
    assert client.get("/api/radar/active?bbox=68,6,97,36&zoom=5").status_code == 200
    assert client.get("/api/radar/pulse?data_provenance=real_timetable").status_code == 200
    assert client.get("/api/trains/nearby?lat=26.4539&lon=80.3512&radius_km=5").status_code == 200

    radar_ms = []
    nearby_ms = []
    for _ in range(25):
        m.request_times.clear()
        s0 = time.perf_counter()
        r = client.get("/api/radar/active?bbox=68,6,97,36&zoom=5")
        assert r.status_code == 200
        radar_ms.append((time.perf_counter() - s0) * 1000.0)

        s1 = time.perf_counter()
        n = client.get("/api/trains/nearby?lat=26.4539&lon=80.3512&radius_km=5")
        assert n.status_code == 200
        nearby_ms.append((time.perf_counter() - s1) * 1000.0)

rss_mb = None
if os.name == "nt":
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {os.getpid()}).WorkingSet64"]
    )
    rss_mb = round(int(out.strip()) / (1024 * 1024), 1)

print(json.dumps({
    "boot_seconds": round(boot_s, 3),
    "rss_mb": rss_mb,
    "radar_z5_p95_ms": round(p95(radar_ms), 2),
    "trackside_kanpur_p95_ms": round(p95(nearby_ms), 2),
    "readyz": readyz.json(),
}))
assert boot_s < 4.0, f"National SQLite boot too slow: {boot_s:.2f}s"
if rss_mb is not None:
    assert rss_mb < 300.0, f"National SQLite RSS exceeded 300 MB: {rss_mb} MB"
"""
    t0 = time.perf_counter()
    res = subprocess.run(
        ["uv", "run", "python", "-c", code],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    elapsed = time.perf_counter() - t0
    if res.returncode != 0:
        print(res.stdout)
        print(res.stderr, file=sys.stderr)
        raise RuntimeError(f"national_sqlite_check failed ({res.returncode})")
    payload = json.loads(res.stdout.strip().splitlines()[-1])
    print(f"    PASS ({elapsed:.2f}s): {json.dumps(payload)}", flush=True)
    return dict(payload)


def main() -> None:
    timings: dict[str, float] = {}
    timings["ruff"] = _run_step("ruff", ["uv", "run", "ruff", "check", "."])
    timings["mypy"] = _run_step("mypy", ["uv", "run", "mypy", "app"])
    timings["alembic_check"] = _run_step("alembic_check", ["uv", "run", "alembic", "check"])
    timings["pytest"] = _run_step(
        "pytest",
        ["uv", "run", "pytest", "-q", "--basetemp=.test-runtime/pytest-tmp"],
    )
    timings["frontend_lint"] = _run_step("frontend_lint", ["npm", "run", "lint"], cwd=FRONTEND_DIR)
    timings["frontend_build"] = _run_step(
        "frontend_build", ["npm", "run", "build"], cwd=FRONTEND_DIR
    )

    national_metrics: dict[str, object] | None = None
    if NATIONAL_DB.is_file():
        t0 = time.perf_counter()
        national_metrics = _check_national_sqlite_latency()
        timings["national_sqlite_check"] = round(time.perf_counter() - t0, 2)
    else:
        print("\n==> [national_sqlite_check] SKIPPED (data/local/railify-national.db absent)")

    timings["playwright_e2e"] = _run_step(
        "playwright_e2e", ["npm", "run", "test:e2e"], cwd=FRONTEND_DIR
    )

    print("\n=== RAILIFY RELEASE PREFLIGHT PASSED ===")
    print(
        json.dumps(
            {
                "status": "PASS",
                "timings_sec": {k: round(v, 2) for k, v in timings.items()},
                "national_sqlite": national_metrics,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
