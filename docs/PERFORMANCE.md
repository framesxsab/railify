# Performance evidence

Railify records local latency evidence against the exact bounded fixture it
ships. This is not a national-network or production-capacity benchmark.

Run the reproducible API measurement after the graph and dependencies are
installed:

```powershell
uv run python scripts/benchmark_route_api.py --runs 100
```

The command warms the bounded `NDLS` to `CSB` route once, then measures 100
in-process FastAPI route requests using `TestClient`. It prints fixture ID,
run count, p50/p95 milliseconds, Python version, and operating-system details.
The run count remains below the public rate-limit ceiling. Record the emitted
JSON in the implementation status only for the hardware on which it was run.

The Phase 3 target is p95 below two seconds on the declared fixture/hardware.
It does not establish a latency claim for a national graph, live data, or a
deployed service.

The 2026-09-15 static-only run on Windows 11 / Python 3.14.3 measured 100
requests at p50 1.192 ms and p95 1.874 ms. Disabling derived inputs did not
change the bounded route path; this is still fixture-only evidence.

## Frontend bundle

The production build lazy-loads MapLibre. The initial JavaScript bundle fell
from 1,269 KB to 209 KB (about 83%); the 1,056 KB map chunk loads only when the
map is rendered. These are local build artifact sizes, not network transfer or
deployed page-load measurements.
