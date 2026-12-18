"""Build Windows-native PMTiles v3 vector tile archive for India railway tracks & stations."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geometry import douglas_peucker
from app.persistence import DatasetVersionRow, SectionRow, StationRow, create_database_engine
from app.tiles import (
    GEOM_LINESTRING,
    GEOM_POINT,
    MvtFeatureInput,
    encode_mvt_tile,
    group_tiles_for_linestring,
    lonlat_to_tile_px,
    lonlat_to_tile_xy,
    write_pmtiles_v3,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "local" / "railify-national.db"
DEFAULT_PMTILES_PATH = PROJECT_ROOT / "data" / "local" / "india-rail.pmtiles"


def build_pmtiles_from_network(
    stations: list[tuple[str, str, float, float]],
    sections: list[tuple[str, str, str, str, list[tuple[float, float]]]],
    output_path: Path,
    *,
    min_zoom: int = 4,
    max_zoom: int = 10,
) -> dict[str, Any]:
    """Build zoom-layered MVT v2 + PMTiles v3 archive without tippecanoe or WSL.

    stations: [(code, name, longitude, latitude)]
    sections: [(id, from_code, to_code, gauge, [(lon, lat), ...])]
    """

    t0 = time.perf_counter()
    degree: Counter[str] = Counter()
    for _sid, u, v, _g, _coords in sections:
        degree[u] += 1
        degree[v] += 1

    station_rows = [
        (idx + 1, code, name, lon, lat, degree[code])
        for idx, (code, name, lon, lat) in enumerate(stations)
    ]

    # Pre-tier sections:
    # trunk (tier=1): connects hubs (deg>=3) or broad gauge major chord
    # secondary (tier=2): connects deg>=2 or non-narrow
    # local (tier=3): all remaining chords & sidings
    section_rows: list[tuple[int, str, str, str, str, int, list[tuple[float, float]]]] = []
    for idx, (sid, u, v, gauge, coords) in enumerate(sections, start=1):
        du, dv = degree[u], degree[v]
        if (du >= 3 and dv >= 3) or (max(du, dv) >= 4 and gauge in {"broad", "unknown"}):
            tier = 1
        elif du >= 2 or dv >= 2 or gauge == "broad":
            tier = 2
        else:
            tier = 3
        section_rows.append((idx, sid, u, v, gauge, tier, coords))

    tiles_mvt: dict[tuple[int, int, int], bytes] = {}
    tiles_per_zoom: dict[int, int] = {}

    for z in range(min_zoom, max_zoom + 1):
        sec_buckets: dict[tuple[int, int], list[MvtFeatureInput]] = defaultdict(list)
        st_buckets: dict[tuple[int, int], list[MvtFeatureInput]] = defaultdict(list)

        if z <= 6:
            # z4-z6: trunk mainline corridors + major junctions
            min_deg = 3
            max_tier = 1
            dp_tol = 0.015 / (2 ** (z - 4))
        elif z <= 9:
            # z7-z9: secondary corridors + regional hubs
            min_deg = 2
            max_tier = 2
            dp_tol = 0.0025 / (2 ** (z - 7))
        else:
            # z10+: full curved track geometry, chords, stations & labels
            min_deg = 0
            max_tier = 3
            dp_tol = 0.0

        for fid, sid, u, v, gauge, tier, raw_coords in section_rows:
            if tier > max_tier:
                continue
            coords = (
                douglas_peucker(raw_coords, dp_tol)
                if dp_tol > 0.0 and len(raw_coords) > 2
                else raw_coords
            )
            if len(coords) < 2:
                coords = [raw_coords[0], raw_coords[-1]]
            touched = group_tiles_for_linestring(coords, z)
            props = {
                "id": sid,
                "from_code": u,
                "to_code": v,
                "gauge": gauge,
                "tier": tier,
            }
            for tx, ty in touched:
                px_pts = [lonlat_to_tile_px(lon, lat, z, tx, ty) for lon, lat in coords]
                sec_buckets[(tx, ty)].append(
                    MvtFeatureInput(
                        feature_id=fid,
                        geom_type=GEOM_LINESTRING,
                        geometry=px_pts,
                        properties=props,
                    )
                )

        for fid, code, name, lon, lat, deg in station_rows:
            if deg < min_deg:
                continue
            tx, ty = lonlat_to_tile_xy(lon, lat, z)
            px, py = lonlat_to_tile_px(lon, lat, z, tx, ty)
            st_buckets[(tx, ty)].append(
                MvtFeatureInput(
                    feature_id=fid,
                    geom_type=GEOM_POINT,
                    geometry=[(px, py)],
                    properties={
                        "code": code,
                        "name": name,
                        "degree": deg,
                    },
                )
            )

        all_coords = set(sec_buckets) | set(st_buckets)
        tiles_per_zoom[z] = len(all_coords)
        for tx, ty in all_coords:
            layers: dict[str, list[MvtFeatureInput]] = {}
            if sec_buckets[(tx, ty)]:
                layers["sections"] = sec_buckets[(tx, ty)]
            if st_buckets[(tx, ty)]:
                layers["stations"] = st_buckets[(tx, ty)]
            mvt = encode_mvt_tile(layers)
            if mvt:
                tiles_mvt[(z, tx, ty)] = mvt

    lons = [s[2] for s in stations]
    lats = [s[3] for s in stations]
    bounds = (min(lons), min(lats), max(lons), max(lats))
    center = (78.9, 22.6, min(max(min_zoom, 5), max_zoom))

    meta = {
        "name": "Railify India Railway Network",
        "format": "pbf",
        "minzoom": str(min_zoom),
        "maxzoom": str(max_zoom),
        "vector_layers": [
            {"id": "sections", "fields": {"id": "String", "gauge": "String", "tier": "Number"}},
            {"id": "stations", "fields": {"code": "String", "name": "String", "degree": "Number"}},
        ],
    }

    size_bytes = write_pmtiles_v3(
        output_path,
        tiles_mvt,
        bounds=bounds,
        center=center,
        metadata=meta,
    )
    return {
        "output_path": str(output_path),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 3),
        "total_tiles": len(tiles_mvt),
        "tiles_per_zoom": tiles_per_zoom,
        "min_zoom": min_zoom,
        "max_zoom": max_zoom,
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
    }


def build_national_tiles(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    output_path: Path = DEFAULT_PMTILES_PATH,
    min_zoom: int = 4,
    max_zoom: int = 10,
) -> dict[str, Any]:
    engine = create_database_engine(f"sqlite:///{db_path}")
    stations: list[tuple[str, str, float, float]] = []
    sections: list[tuple[str, str, str, str, list[tuple[float, float]]]] = []

    with Session(engine) as session:
        ver_row = session.scalars(
            select(DatasetVersionRow).where(
                DatasetVersionRow.dataset_id == "railify-india-national-v1"
            )
        ).first()
        if ver_row is None:
            raise RuntimeError(
                "National network not found in DB; run build_national_corridors.py first"
            )
        for st in session.scalars(
            select(StationRow).where(StationRow.dataset_version_id == ver_row.id)
        ):
            stations.append((st.code, st.name, st.longitude, st.latitude))
        for sec in session.scalars(
            select(SectionRow).where(SectionRow.dataset_version_id == ver_row.id)
        ):
            coords = [(float(pt[0]), float(pt[1])) for pt in json.loads(sec.coordinates_json)]
            sections.append((sec.section_id, sec.from_code, sec.to_code, sec.gauge, coords))
    engine.dispose()

    return build_pmtiles_from_network(
        stations,
        sections,
        output_path,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_PMTILES_PATH)
    parser.add_argument("--min-zoom", type=int, default=4)
    parser.add_argument("--max-zoom", type=int, default=10)
    args = parser.parse_args()

    result = build_national_tiles(
        db_path=args.db,
        output_path=args.output,
        min_zoom=args.min_zoom,
        max_zoom=args.max_zoom,
    )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
