"""Build offline-safe Terrarium RGB PNG DEM tileset for USBRL / Chenab Gorge."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from app.radar_contracts import load_radar_schedule_bundle
from app.terrain import (
    TERRAIN_MAX_ZOOM,
    TERRAIN_MIN_ZOOM,
    build_train_elevation_profile,
    build_usbrl_terrain_pack,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TERRAIN_PACK = PROJECT_ROOT / "data" / "phase5" / "usbrl-terrain.sqlite"
DEFAULT_SCHEDULES = PROJECT_ROOT / "data" / "phase2" / "dual-corridor-schedules.v1.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Build USBRL Terrarium DEM tile pack.")
    parser.add_argument("--output", type=Path, default=DEFAULT_TERRAIN_PACK)
    parser.add_argument("--min-zoom", type=int, default=TERRAIN_MIN_ZOOM)
    parser.add_argument("--max-zoom", type=int, default=TERRAIN_MAX_ZOOM)
    args = parser.parse_args()

    t0 = time.perf_counter()
    stats = build_usbrl_terrain_pack(
        args.output,
        min_zoom=args.min_zoom,
        max_zoom=args.max_zoom,
    )
    elapsed = time.perf_counter() - t0

    bundle = load_radar_schedule_bundle(DEFAULT_SCHEDULES)
    spans_summary: dict[str, list[dict[str, object]]] = {}
    for num in ("26401", "14612"):
        legs = sorted(
            (leg for leg in bundle.route_legs if leg.train_number == num),
            key=lambda item: item.from_seq,
        )
        if not legs:
            continue
        prof = build_train_elevation_profile(num, "2026-07-02", legs, corridor_3d_ready=True)
        spans_summary[num] = [
            {
                "id": span.id,
                "landmark": span.landmark_name,
                "kind": span.kind,
                "deck_m": span.deck_elevation_m,
                "min_ground_m": span.min_ground_elevation_m,
                "max_clearance_m": span.max_clearance_m,
                "km": f"{span.start_cum_km:.2f}-{span.end_cum_km:.2f}",
            }
            for span in prof.engineering_spans
        ]

    print(
        json.dumps(
            {
                "output": str(args.output),
                "elapsed_seconds": round(elapsed, 2),
                **stats,
                "elevation_spans": spans_summary,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
