"""USBRL 3D terrain DEM tiles (Terrarium RGB PNG) and rail elevation/clearance profiles."""

from __future__ import annotations

import hashlib
import math
import sqlite3
import struct
import threading
import zlib
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from app.osm_import import haversine_km
from app.radar_contracts import TrainRouteLeg

USBRL_BBOX: tuple[float, float, float, float] = (74.70, 32.85, 75.35, 34.15)
TERRAIN_MIN_ZOOM = 8
TERRAIN_MAX_ZOOM = 12
TERRAIN_TILE_SIZE = 256
TERRAIN_TILE_CACHE_MAX = 256
TERRAIN_PROVENANCE = "railify_usbrl_topographic_contour_v1"


def encode_terrarium_rgb(elevation_m: float) -> tuple[int, int, int]:
    """Encode elevation in meters to Mapzen/MapLibre Terrarium (R, G, B) bytes."""

    clamped = max(-32768.0, min(32767.996, elevation_m))
    val = clamped + 32768.0
    r = int(val // 256.0)
    rem = val - r * 256.0
    g = int(rem)
    b = max(0, min(255, int(round((rem - g) * 256.0))))
    if b == 256:
        b = 255
    return max(0, min(255, r)), max(0, min(255, g)), b


def decode_terrarium_rgb(r: int, g: int, b: int) -> float:
    """Decode Mapzen/MapLibre Terrarium (R, G, B) values back into meters."""

    return (r * 256.0 + g + b / 256.0) - 32768.0


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    body = tag + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def encode_rgb_png(width: int, height: int, rgb_bytes: bytes) -> bytes:
    """Pure-Python 8-bit RGB PNG encoder using Sub (filter=1) scanlines."""

    expected = width * height * 3
    if len(rgb_bytes) != expected:
        raise ValueError(f"expected {expected} RGB bytes, got {len(rgb_bytes)}")

    stride = width * 3
    raw = bytearray()
    for y in range(height):
        row_start = y * stride
        row = rgb_bytes[row_start : row_start + stride]
        raw.append(1)  # PNG filter type 1: Sub
        raw.extend(row[:3])
        for i in range(3, stride):
            raw.append((row[i] - row[i - 3]) & 0xFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def decode_rgb_png(png_bytes: bytes) -> tuple[int, int, bytes]:
    """Decode an 8-bit RGB PNG (filter 0 or 1) back into (width, height, rgb_bytes)."""

    if png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("invalid PNG signature")
    pos = 8
    width = height = 0
    idat_parts: list[bytes] = []
    while pos + 8 <= len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        tag = png_bytes[pos + 4 : pos + 8]
        data = png_bytes[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", data)
            if bit_depth != 8 or color_type != 2:
                raise ValueError(f"unsupported PNG format bit={bit_depth} color={color_type}")
        elif tag == b"IDAT":
            idat_parts.append(data)
        elif tag == b"IEND":
            break

    raw = zlib.decompress(b"".join(idat_parts))
    stride = width * 3
    out = bytearray(height * stride)
    rpos = 0
    for y in range(height):
        ftype = raw[rpos]
        rpos += 1
        row_out = y * stride
        if ftype == 0:
            out[row_out : row_out + stride] = raw[rpos : rpos + stride]
        elif ftype == 1:
            for i in range(stride):
                left = out[row_out + i - 3] if i >= 3 else 0
                out[row_out + i] = (raw[rpos + i] + left) & 0xFF
        else:
            raise ValueError(f"unsupported PNG filter type {ftype}")
        rpos += stride
    return width, height, bytes(out)


def _dist_point_to_segment_km(
    lon: float,
    lat: float,
    a: tuple[float, float],
    b: tuple[float, float],
) -> tuple[float, float]:
    """Return (perpendicular_distance_km, segment_t in [0, 1]) in local equirectangular space."""

    cos_lat = math.cos(math.radians(0.5 * (a[1] + b[1])))
    ax, ay = a[0] * 111.32 * cos_lat, a[1] * 110.57
    bx, by = b[0] * 111.32 * cos_lat, b[1] * 110.57
    px, py = lon * 111.32 * cos_lat, lat * 110.57
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-12:
        return math.hypot(px - ax, py - ay), 0.0
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
    qx, qy = ax + t * dx, ay + t * dy
    return math.hypot(px - qx, py - qy), t


# Engineering landmark anchors along the OSM USBRL alignment
CHENAB_BRIDGE_A: tuple[float, float] = (74.89246, 33.14507)
CHENAB_BRIDGE_B: tuple[float, float] = (74.87633, 33.15464)
CHENAB_CENTER: tuple[float, float] = (0.5 * (74.89246 + 74.87633), 0.5 * (33.14507 + 33.15464))
CHENAB_DECK_M = 689.0
CHENAB_RIVER_M = 330.0  # 689 - 330 = 359.0 m clearance

ANJI_BRIDGE_A: tuple[float, float] = (74.91821, 33.07653)
ANJI_BRIDGE_B: tuple[float, float] = (74.91015, 33.08379)
ANJI_CENTER: tuple[float, float] = (0.5 * (74.91821 + 74.91015), 0.5 * (33.07653 + 33.08379))
ANJI_DECK_M = 836.0
ANJI_RIVER_M = 505.0  # 836 - 505 = 331.0 m clearance

PIR_PANJAL_A: tuple[float, float] = (75.19390, 33.46149)
PIR_PANJAL_B: tuple[float, float] = (75.19887, 33.56240)
PIR_PANJAL_DECK_M = 1735.0
PIR_PANJAL_CREST_M = 2480.0


def usbrl_ground_elevation_m(lon: float, lat: float) -> float:
    """Deterministic Himalayan topographic model for the USBRL / Chenab Gorge corridor.

    Encodes:
    - Katra foothills (~850 m) rising into the Pir Panjal range (~2,480 m) and descending into
      the Kashmir Valley (~1,585 m).
    - Deep Chenab River gorge (330 m river bed) directly beneath the 689 m Chenab Rail Bridge
      (359 m clearance).
    - Deep Anji Khad gorge (505 m bed) beneath the 836 m Anji Khad Bridge (331 m clearance).
    """

    # Regional macro-relief: foothills -> Pir Panjal massif -> Kashmir Valley
    # Smoothly blended sigmoid transitions by latitude
    pir_panjal_bump = 1620.0 * math.exp(-(((lat - 33.51) / 0.085) ** 2))
    valley_plateau = 735.0 / (1.0 + math.exp(-(lat - 33.56) * 18.0))
    foothill_base = 855.0 + 380.0 / (1.0 + math.exp(-(lat - 33.24) * 12.0))
    base = foothill_base + valley_plateau + pir_panjal_bump

    # Mountain ridge/valley harmonic texture (suppressed inside flat Kashmir Valley)
    valley_damping = 1.0 - 0.72 / (1.0 + math.exp(-(lat - 33.65) * 16.0))
    ridges = valley_damping * (
        180.0 * math.sin((lon - 74.80) * 28.0) * math.cos((lat - 33.10) * 24.0)
        + 95.0 * math.sin((lon + lat) * 46.0)
        + 55.0 * math.cos((lon * 1.4 - lat) * 62.0)
    )
    elev = base + ridges

    # Carve deep Chenab River gorge crossing perpendicular to the bridge at CHENAB_CENTER
    # River axis runs roughly WNW-ESE around lat ~ 33.150
    d_chenab_bridge, _ = _dist_point_to_segment_km(lon, lat, CHENAB_BRIDGE_A, CHENAB_BRIDGE_B)
    # River channel direction (~perpendicular to bridge)
    river_axis_dist = abs(
        (lon - CHENAB_CENTER[0]) * 111.32 * math.cos(math.radians(CHENAB_CENTER[1])) * 0.50
        + (lat - CHENAB_CENTER[1]) * 110.57 * 0.866
    )
    if d_chenab_bridge < 2.2 or river_axis_dist < 1.6:
        gorge_w = math.exp(-((river_axis_dist / 0.42) ** 2))
        span_w = math.exp(-((d_chenab_bridge / 1.45) ** 2))
        # Blend surrounding cliffs to ~740m at abutments and drop sharply to 330m in river center
        cliff_target = 730.0
        elev = elev * (1.0 - 0.65 * span_w) + cliff_target * (0.65 * span_w)
        gorge_drop = (elev - CHENAB_RIVER_M) * gorge_w * max(span_w, 0.35)
        elev -= max(0.0, gorge_drop)

    # Carve Anji Khad gorge crossing under ANJI_BRIDGE_A..B
    d_anji_bridge, _ = _dist_point_to_segment_km(lon, lat, ANJI_BRIDGE_A, ANJI_BRIDGE_B)
    anji_axis_dist = abs(
        (lon - ANJI_CENTER[0]) * 111.32 * math.cos(math.radians(ANJI_CENTER[1])) * 0.67
        + (lat - ANJI_CENTER[1]) * 110.57 * 0.74
    )
    if d_anji_bridge < 1.8 or anji_axis_dist < 1.3:
        gorge_w = math.exp(-((anji_axis_dist / 0.34) ** 2))
        span_w = math.exp(-((d_anji_bridge / 1.15) ** 2))
        cliff_target = 845.0
        elev = elev * (1.0 - 0.60 * span_w) + cliff_target * (0.60 * span_w)
        gorge_drop = (elev - ANJI_RIVER_M) * gorge_w * max(span_w, 0.35)
        elev -= max(0.0, gorge_drop)

    # Enforce Pir Panjal crest ridge directly above T-80 tunnel alignment
    d_pir, t_pir = _dist_point_to_segment_km(lon, lat, PIR_PANJAL_A, PIR_PANJAL_B)
    if d_pir < 3.5:
        ridge_bell = math.sin(math.pi * t_pir) ** 1.2
        ridge_w = math.exp(-((d_pir / 1.8) ** 2)) * ridge_bell
        elev = elev * (1.0 - 0.75 * ridge_w) + PIR_PANJAL_CREST_M * (0.75 * ridge_w)

    return round(max(240.0, min(4200.0, elev)), 1)


def tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Return (min_lon, min_lat, max_lon, max_lat) of Web Mercator tile (z, x, y)."""

    n = float(1 << z)
    min_lon = x / n * 360.0 - 180.0
    max_lon = (x + 1) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return min_lon, min_lat, max_lon, max_lat


def tile_intersects_usbrl(z: int, x: int, y: int) -> bool:
    min_lon, min_lat, max_lon, max_lat = tile_bounds(z, x, y)
    u_min_lon, u_min_lat, u_max_lon, u_max_lat = USBRL_BBOX
    return not (
        max_lon < u_min_lon
        or min_lon > u_max_lon
        or max_lat < u_min_lat
        or min_lat > u_max_lat
    )


def render_usbrl_terrarium_png(z: int, x: int, y: int, *, size: int = TERRAIN_TILE_SIZE) -> bytes:
    """Render a deterministic 256x256 Terrarium RGB PNG DEM tile for Web Mercator (z, x, y)."""

    n = float(1 << z)
    rgb = bytearray(size * size * 3)
    # Precompute row latitudes in Web Mercator
    row_lats: list[float] = []
    for py in range(size):
        ty = y + (py + 0.5) / size
        lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * ty / n)))
        row_lats.append(math.degrees(lat_rad))

    col_lons = [((x + (px + 0.5) / size) / n) * 360.0 - 180.0 for px in range(size)]

    idx = 0
    for lat in row_lats:
        for lon in col_lons:
            elev = usbrl_ground_elevation_m(lon, lat)
            r, g, b = encode_terrarium_rgb(elev)
            rgb[idx] = r
            rgb[idx + 1] = g
            rgb[idx + 2] = b
            idx += 3

    return encode_rgb_png(size, size, bytes(rgb))


def build_usbrl_terrain_pack(
    output_path: Path,
    *,
    min_zoom: int = TERRAIN_MIN_ZOOM,
    max_zoom: int = TERRAIN_MAX_ZOOM,
) -> dict[str, int | str]:
    """Build a compact SQLite pack of pre-rendered Terrarium PNG tiles for USBRL."""

    from app.tiles import lonlat_to_tile_xy

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    con = sqlite3.connect(output_path)
    con.execute(
        "CREATE TABLE terrain_tiles ("
        "z INTEGER NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL, "
        "etag TEXT NOT NULL, png_bytes BLOB NOT NULL, PRIMARY KEY (z, x, y))"
    )
    con.execute(
        "CREATE TABLE terrain_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )

    total = 0
    u_min_lon, u_min_lat, u_max_lon, u_max_lat = USBRL_BBOX
    for z in range(min_zoom, max_zoom + 1):
        x0, y1 = lonlat_to_tile_xy(u_min_lon, u_min_lat, z)
        x1, y0 = lonlat_to_tile_xy(u_max_lon, u_max_lat, z)
        for tx in range(min(x0, x1), max(x0, x1) + 1):
            for ty in range(min(y0, y1), max(y0, y1) + 1):
                png = render_usbrl_terrarium_png(z, tx, ty)
                etag = f'"{hashlib.sha256(png).hexdigest()[:16]}"'
                con.execute(
                    "INSERT INTO terrain_tiles (z, x, y, etag, png_bytes) VALUES (?, ?, ?, ?, ?)",
                    (z, tx, ty, etag, png),
                )
                total += 1

    con.execute(
        "INSERT INTO terrain_meta (key, value) VALUES (?, ?)",
        ("provenance", TERRAIN_PROVENANCE),
    )
    con.execute(
        "INSERT INTO terrain_meta (key, value) VALUES (?, ?)",
        ("bbox", ",".join(str(v) for v in USBRL_BBOX)),
    )
    con.commit()
    con.close()
    return {
        "tile_count": total,
        "size_bytes": output_path.stat().st_size,
        "min_zoom": min_zoom,
        "max_zoom": max_zoom,
        "provenance": TERRAIN_PROVENANCE,
    }


class TerrainTileStore:
    """Thread-safe reader for prebuilt SQLite terrain pack with bounded LRU fallback."""

    def __init__(self, pack_path: Path | None) -> None:
        self.pack_path = pack_path
        self._lock = threading.Lock()
        self._lru: OrderedDict[tuple[int, int, int], tuple[bytes, str]] = OrderedDict()

    def get_tile(self, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        if z < TERRAIN_MIN_ZOOM or z > 14:
            return None
        n = 1 << z
        if x < 0 or x >= n or y < 0 or y >= n:
            return None
        if not tile_intersects_usbrl(z, x, y):
            return None

        key = (z, x, y)
        with self._lock:
            cached = self._lru.get(key)
            if cached is not None:
                self._lru.move_to_end(key)
                return cached

        if self.pack_path is not None and self.pack_path.is_file():
            con = sqlite3.connect(f"file:{self.pack_path}?mode=ro", uri=True)
            try:
                row = con.execute(
                    "SELECT png_bytes, etag FROM terrain_tiles WHERE z = ? AND x = ? AND y = ?",
                    (z, x, y),
                ).fetchone()
            finally:
                con.close()
            if row is not None:
                val = (bytes(row[0]), str(row[1]))
                with self._lock:
                    self._lru[key] = val
                    if len(self._lru) > TERRAIN_TILE_CACHE_MAX:
                        self._lru.popitem(last=False)
                return val

        # Fallback: deterministic bounded on-demand rendering inside USBRL bbox
        png = render_usbrl_terrarium_png(z, x, y)
        etag = f'"{hashlib.sha256(png).hexdigest()[:16]}"'
        val = (png, etag)
        with self._lock:
            self._lru[key] = val
            if len(self._lru) > TERRAIN_TILE_CACHE_MAX:
                self._lru.popitem(last=False)
        return val


class ElevationPoint(BaseModel):
    cum_km: float = Field(ge=0.0)
    lon: float
    lat: float
    z_m: float
    ground_elevation_m: float
    clearance_m: float
    gradient_pct: float
    is_bridge: bool = False
    is_tunnel: bool = False
    landmark_name: str | None = None


class EngineeringSpan(BaseModel):
    id: str
    landmark_name: str
    kind: Literal["bridge", "tunnel"]
    start_cum_km: float
    end_cum_km: float
    deck_elevation_m: float
    min_ground_elevation_m: float
    max_clearance_m: float
    coordinates: list[tuple[float, float, float]]
    ground_elevations_m: list[float]


class TrainElevationProfileResponse(BaseModel):
    train_number: str
    start_date_ist: str
    corridor_3d_ready: bool
    total_km: float
    min_elevation_m: float
    max_elevation_m: float
    elevation_provenance: str
    points: list[ElevationPoint]
    engineering_spans: list[EngineeringSpan]


@dataclass(frozen=True)
class _LandmarkSpec:
    span_id: str
    name: str
    kind: Literal["bridge", "tunnel"]
    pt_a: tuple[float, float]
    pt_b: tuple[float, float]
    deck_m: float
    threshold_km: float = 0.25


USBRL_LANDMARKS: tuple[_LandmarkSpec, ...] = (
    _LandmarkSpec(
        span_id="anji-khad-bridge",
        name="Anji Khad Bridge",
        kind="bridge",
        pt_a=ANJI_BRIDGE_A,
        pt_b=ANJI_BRIDGE_B,
        deck_m=ANJI_DECK_M,
    ),
    _LandmarkSpec(
        span_id="chenab-rail-bridge",
        name="Chenab Rail Bridge",
        kind="bridge",
        pt_a=CHENAB_BRIDGE_A,
        pt_b=CHENAB_BRIDGE_B,
        deck_m=CHENAB_DECK_M,
    ),
    _LandmarkSpec(
        span_id="pir-panjal-tunnel",
        name="Pir Panjal Tunnel (T-80)",
        kind="tunnel",
        pt_a=PIR_PANJAL_A,
        pt_b=PIR_PANJAL_B,
        deck_m=PIR_PANJAL_DECK_M,
    ),
)


def _match_landmark(a: tuple[float, float], b: tuple[float, float]) -> _LandmarkSpec | None:
    for spec in USBRL_LANDMARKS:
        da1 = haversine_km(a[1], a[0], spec.pt_a[1], spec.pt_a[0])
        db1 = haversine_km(b[1], b[0], spec.pt_b[1], spec.pt_b[0])
        da2 = haversine_km(a[1], a[0], spec.pt_b[1], spec.pt_b[0])
        db2 = haversine_km(b[1], b[0], spec.pt_a[1], spec.pt_a[0])
        if (da1 <= spec.threshold_km and db1 <= spec.threshold_km) or (
            da2 <= spec.threshold_km and db2 <= spec.threshold_km
        ):
            return spec
    return None


def _smooth_track_elevations(raw_z: list[float], is_fixed: list[bool]) -> list[float]:
    """Smooth non-bridge/non-tunnel alignment elevations while anchoring bridge/tunnel decks."""

    out = list(raw_z)
    for _ in range(4):
        nxt = list(out)
        for i in range(1, len(out) - 1):
            if is_fixed[i]:
                continue
            nxt[i] = 0.25 * out[i - 1] + 0.5 * out[i] + 0.25 * out[i + 1]
        out = nxt
    return [round(v, 1) for v in out]


def build_train_elevation_profile(
    train_number: str,
    start_date_ist: str,
    ordered_legs: Sequence[TrainRouteLeg],
    *,
    corridor_3d_ready: bool = True,
) -> TrainElevationProfileResponse:
    """Compute per-vertex deck/ground elevations, clearances, gradients & 3D spans for a run."""

    if not ordered_legs:
        raise ValueError("ordered_legs cannot be empty")

    # Collect ordered vertices and densify bridge/tunnel spans for crisp 3D & SVG profiles
    samples: list[tuple[float, float, float, _LandmarkSpec | None]] = []
    span_buckets: dict[str, list[tuple[float, float, float, float, float]]] = {}

    for leg in ordered_legs:
        coords = leg.coordinates
        v_km = leg.vertex_cum_km
        for idx in range(len(coords) - 1):
            a = coords[idx]
            b = coords[idx + 1]
            km_a = v_km[idx]
            km_b = v_km[idx + 1]
            spec = _match_landmark(a, b)
            seg_km = max(0.05, km_b - km_a)
            sub_steps = 1
            if spec is not None:
                sub_steps = max(8, min(24, int(math.ceil(seg_km / 0.15))))
            for s in range(sub_steps):
                frac = s / sub_steps
                lon = a[0] + frac * (b[0] - a[0])
                lat = a[1] + frac * (b[1] - a[1])
                km = km_a + frac * (km_b - km_a)
                if not samples or abs(km - samples[-1][0]) > 1e-4:
                    samples.append((km, lon, lat, spec))
            # Include exact endpoint of bridge/tunnel span
            if spec is not None:
                samples.append((km_b, b[0], b[1], spec))

        # Final vertex of last leg
        if leg is ordered_legs[-1]:
            last_pt = coords[-1]
            last_km = v_km[-1]
            if not samples or abs(last_km - samples[-1][0]) > 1e-4:
                samples.append((last_km, last_pt[0], last_pt[1], None))

    ground_vals: list[float] = []
    raw_deck_vals: list[float] = []
    is_fixed: list[bool] = []
    for _km, lon, lat, spec in samples:
        g = usbrl_ground_elevation_m(lon, lat)
        ground_vals.append(g)
        if spec is not None:
            raw_deck_vals.append(spec.deck_m)
            is_fixed.append(True)
        else:
            raw_deck_vals.append(g)
            is_fixed.append(False)

    deck_vals = _smooth_track_elevations(raw_deck_vals, is_fixed)

    # Compute smoothed central-difference gradient (%)
    n = len(samples)
    gradients: list[float] = []
    for i in range(n):
        lo = max(0, i - 1)
        hi = min(n - 1, i + 1)
        dkm = max(0.05, samples[hi][0] - samples[lo][0])
        dz = deck_vals[hi] - deck_vals[lo]
        pct = (dz / (dkm * 1000.0)) * 100.0
        gradients.append(round(max(-3.5, min(3.5, pct)), 2))

    points: list[ElevationPoint] = []
    for i, (km, lon, lat, spec) in enumerate(samples):
        deck = deck_vals[i]
        ground = ground_vals[i]
        clearance = round(deck - ground, 1)
        is_bridge = spec is not None and spec.kind == "bridge"
        is_tunnel = spec is not None and spec.kind == "tunnel"
        points.append(
            ElevationPoint(
                cum_km=round(km, 3),
                lon=round(lon, 6),
                lat=round(lat, 6),
                z_m=deck,
                ground_elevation_m=ground,
                clearance_m=clearance,
                gradient_pct=gradients[i],
                is_bridge=is_bridge,
                is_tunnel=is_tunnel,
                landmark_name=spec.name if spec is not None else None,
            )
        )
        if spec is not None:
            span_buckets.setdefault(spec.span_id, []).append((km, lon, lat, deck, ground))

    spans: list[EngineeringSpan] = []
    for spec in USBRL_LANDMARKS:
        rows = span_buckets.get(spec.span_id)
        if not rows:
            continue
        spans.append(
            EngineeringSpan(
                id=spec.span_id,
                landmark_name=spec.name,
                kind=spec.kind,
                start_cum_km=round(min(r[0] for r in rows), 3),
                end_cum_km=round(max(r[0] for r in rows), 3),
                deck_elevation_m=spec.deck_m,
                min_ground_elevation_m=round(min(r[4] for r in rows), 1),
                max_clearance_m=round(max(r[3] - r[4] for r in rows), 1),
                coordinates=[(round(r[1], 6), round(r[2], 6), r[3]) for r in rows],
                ground_elevations_m=[r[4] for r in rows],
            )
        )

    total_km = round(samples[-1][0], 2)
    return TrainElevationProfileResponse(
        train_number=train_number,
        start_date_ist=start_date_ist,
        corridor_3d_ready=corridor_3d_ready,
        total_km=total_km,
        min_elevation_m=round(min(min(deck_vals), min(ground_vals)), 1),
        max_elevation_m=round(max(max(deck_vals), max(ground_vals)), 1),
        elevation_provenance=TERRAIN_PROVENANCE,
        points=points,
        engineering_spans=spans,
    )
