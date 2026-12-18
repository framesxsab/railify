"""Pure-Python geometry utilities for bounding boxes, simplification, and polyline projection."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

EARTH_RADIUS_KM = 6371.0088
KM_PER_DEG_LAT = 111.32


def haversine_km(
    latitude_a: float,
    longitude_a: float,
    latitude_b: float,
    longitude_b: float,
) -> float:
    """Return great-circle distance in kilometres between two WGS84 coordinates."""

    lat_a, lat_b = math.radians(latitude_a), math.radians(latitude_b)
    delta_lat = lat_b - lat_a
    delta_lon = math.radians(longitude_b - longitude_a)
    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
    )
    return EARTH_RADIUS_KM * 2 * math.atan2(math.sqrt(value), math.sqrt(max(0.0, 1 - value)))


@dataclass(frozen=True)
class PolylineProjection:
    """Closest-point projection of a WGS84 coordinate onto a polyline."""

    distance_m: float
    fraction: float
    along_km: float
    total_km: float
    closest_lon: float
    closest_lat: float
    segment_heading_deg: float


def bearing_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Return great-circle forward azimuth from a=(lon, lat) to b=(lon, lat) in [0, 360)."""

    lon1, lat1 = math.radians(a[0]), math.radians(a[1])
    lon2, lat2 = math.radians(b[0]), math.radians(b[1])
    dlon = lon2 - lon1
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    if x == 0.0 and y == 0.0:
        return 0.0
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def _segment_length_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    mid_lat_rad = math.radians(0.5 * (a[1] + b[1]))
    dx_km = (b[0] - a[0]) * KM_PER_DEG_LAT * math.cos(mid_lat_rad)
    dy_km = (b[1] - a[1]) * KM_PER_DEG_LAT
    return math.hypot(dx_km, dy_km)


def project_point_onto_polyline(
    lon: float,
    lat: float,
    coords: Sequence[tuple[float, float]],
    vertex_cum_km: Sequence[float] | None = None,
) -> PolylineProjection:
    """Project (lon, lat) onto a WGS84 polyline using local metric planar coordinates."""

    if len(coords) < 2:
        raise ValueError("polyline must have at least two coordinates")
    if vertex_cum_km is not None and len(vertex_cum_km) != len(coords):
        raise ValueError("vertex_cum_km must match coordinates length")

    if vertex_cum_km is not None:
        base_km = float(vertex_cum_km[0])
        cum_km = [float(v) - base_km for v in vertex_cum_km]
    else:
        cum_km = [0.0]
        for prev_pt, curr_pt in zip(coords, coords[1:], strict=False):
            cum_km.append(cum_km[-1] + _segment_length_km(prev_pt, curr_pt))

    total_km = cum_km[-1]
    cos_lat = math.cos(math.radians(lat))
    km_per_deg_lon = max(1e-6, KM_PER_DEG_LAT * cos_lat)

    best_dist_km = float("inf")
    best_along_km = 0.0
    best_lon = coords[0][0]
    best_lat = coords[0][1]
    best_heading = bearing_deg(coords[0], coords[1])

    for idx in range(len(coords) - 1):
        ax, ay = coords[idx]
        bx, by = coords[idx + 1]
        abx = (bx - ax) * km_per_deg_lon
        aby = (by - ay) * KM_PER_DEG_LAT
        apx = (lon - ax) * km_per_deg_lon
        apy = (lat - ay) * KM_PER_DEG_LAT
        ab_len2 = abx * abx + aby * aby
        if ab_len2 <= 1e-18:
            t = 0.0
        else:
            t = max(0.0, min(1.0, (apx * abx + apy * aby) / ab_len2))
        cx_km = t * abx
        cy_km = t * aby
        dist_km = math.hypot(apx - cx_km, apy - cy_km)
        if dist_km < best_dist_km:
            best_dist_km = dist_km
            seg_start_km = cum_km[idx]
            seg_end_km = cum_km[idx + 1]
            best_along_km = seg_start_km + t * (seg_end_km - seg_start_km)
            best_lon = ax + t * (bx - ax)
            best_lat = ay + t * (by - ay)
            best_heading = bearing_deg(coords[idx], coords[idx + 1])

    fraction = 0.0 if total_km <= 0.0 else max(0.0, min(1.0, best_along_km / total_km))
    return PolylineProjection(
        distance_m=best_dist_km * 1000.0,
        fraction=fraction,
        along_km=best_along_km,
        total_km=total_km,
        closest_lon=best_lon,
        closest_lat=best_lat,
        segment_heading_deg=best_heading,
    )


def project_point_onto_section(
    lon: float,
    lat: float,
    section_coords: Sequence[tuple[float, float]],
    section_from_code: str,
    section_to_code: str,
    traverse_from_code: str,
    traverse_to_code: str,
) -> tuple[PolylineProjection, bool]:
    """Project (lon, lat) onto a canonical section, inverting fraction when traversed in reverse."""

    raw = project_point_onto_polyline(lon, lat, section_coords)
    if traverse_from_code == section_from_code and traverse_to_code == section_to_code:
        return raw, False
    if traverse_from_code == section_to_code and traverse_to_code == section_from_code:
        inverted = PolylineProjection(
            distance_m=raw.distance_m,
            fraction=1.0 - raw.fraction,
            along_km=max(0.0, raw.total_km - raw.along_km),
            total_km=raw.total_km,
            closest_lon=raw.closest_lon,
            closest_lat=raw.closest_lat,
            segment_heading_deg=(raw.segment_heading_deg + 180.0) % 360.0,
        )
        return inverted, True
    raise ValueError(
        f"traversal {traverse_from_code}->{traverse_to_code} does not match "
        f"section {section_from_code}->{section_to_code}"
    )


def _perpendicular_distance(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    px, py = point
    sx, sy = start
    ex, ey = end
    dx = ex - sx
    dy = ey - sy
    if dx == 0.0 and dy == 0.0:
        return math.hypot(px - sx, py - sy)
    return abs(dy * px - dx * py + ex * sy - ey * sx) / math.hypot(dx, dy)


def douglas_peucker(
    coords: list[tuple[float, float]],
    tolerance: float,
) -> list[tuple[float, float]]:
    """Simplify a 2D polyline while preserving its first and last coordinates."""

    if tolerance <= 0.0 or len(coords) <= 2:
        return list(coords)

    keep = [False] * len(coords)
    keep[0] = True
    keep[-1] = True
    stack: list[tuple[int, int]] = [(0, len(coords) - 1)]

    while stack:
        start_idx, end_idx = stack.pop()
        if end_idx - start_idx <= 1:
            continue
        start_pt = coords[start_idx]
        end_pt = coords[end_idx]
        max_dist = -1.0
        max_idx = -1
        for idx in range(start_idx + 1, end_idx):
            dist = _perpendicular_distance(coords[idx], start_pt, end_pt)
            if dist > max_dist:
                max_dist = dist
                max_idx = idx
        if max_dist > tolerance and max_idx != -1:
            keep[max_idx] = True
            stack.append((start_idx, max_idx))
            stack.append((max_idx, end_idx))

    return [coord for coord, flag in zip(coords, keep, strict=True) if flag]


def line_bbox(coords: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    """Return (min_lon, min_lat, max_lon, max_lat) for a coordinate sequence."""

    lons = [coord[0] for coord in coords]
    lats = [coord[1] for coord in coords]
    return (min(lons), min(lats), max(lons), max(lats))


def bboxes_intersect(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    """Return True if two (min_x, min_y, max_x, max_y) bounding boxes overlap."""

    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]
