"""Windows-native pure-Python MVT v2 encoder/decoder and PMTiles v3 archive writer/reader."""

from __future__ import annotations

import gzip
import json
import math
import struct
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

PMTILES_MAGIC = b"PMTiles"
PMTILES_VERSION = 3
PMTILES_HEADER_SIZE = 127
PMTILES_HEADER_FMT = "<7sBQQQQQQQQQQQBBBBBBiiiiBii"

COMPRESSION_NONE = 1
COMPRESSION_GZIP = 2
TILE_TYPE_MVT = 1

GEOM_POINT = 1
GEOM_LINESTRING = 2
GEOM_POLYGON = 3


def encode_varint(value: int) -> bytes:
    out = bytearray()
    v = value & 0xFFFFFFFFFFFFFFFF
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def decode_varint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7


def _zigzag_encode(n: int) -> int:
    return (n << 1) if n >= 0 else ((-n) << 1) - 1


def _zigzag_decode(n: int) -> int:
    return (n >> 1) ^ -(n & 1)


def _pb_field_varint(field_num: int, val: int) -> bytes:
    return encode_varint((field_num << 3) | 0) + encode_varint(val)


def _pb_field_bytes(field_num: int, payload: bytes) -> bytes:
    return encode_varint((field_num << 3) | 2) + encode_varint(len(payload)) + payload


def _encode_pb_value(val: Any) -> bytes:
    if isinstance(val, bool):
        return _pb_field_varint(7, 1 if val else 0)
    if isinstance(val, int):
        if val >= 0:
            return _pb_field_varint(4, val)
        return _pb_field_varint(6, _zigzag_encode(val))
    if isinstance(val, float):
        return encode_varint((3 << 3) | 1) + struct.pack("<d", val)
    return _pb_field_bytes(1, str(val).encode("utf-8"))


def _pack_varints(values: Sequence[int]) -> bytes:
    return b"".join(encode_varint(v) for v in values)


@dataclass(frozen=True)
class MvtFeatureInput:
    feature_id: int
    geom_type: int
    geometry: list[tuple[int, int]] | list[list[tuple[int, int]]]
    properties: dict[str, Any]


def encode_mvt_tile(
    layers: dict[str, list[MvtFeatureInput]],
    *,
    extent: int = 4096,
) -> bytes:
    """Encode named layers of tile-space features into an uncompressed MVT v2.1 protobuf."""

    tile_parts: list[bytes] = []
    for layer_name, features in layers.items():
        if not features:
            continue
        keys: list[str] = []
        key_idx: dict[str, int] = {}
        values: list[Any] = []
        val_idx: dict[tuple[type, Any], int] = {}
        encoded_features: list[bytes] = []

        for feat in features:
            tags: list[int] = []
            for k, v in feat.properties.items():
                if v is None:
                    continue
                ki = key_idx.get(k)
                if ki is None:
                    ki = len(keys)
                    keys.append(k)
                    key_idx[k] = ki
                vk = (type(v), v)
                vi = val_idx.get(vk)
                if vi is None:
                    vi = len(values)
                    values.append(v)
                    val_idx[vk] = vi
                tags.append(ki)
                tags.append(vi)

            cmds: list[int] = []
            if feat.geom_type == GEOM_POINT:
                pts = cast(list[tuple[int, int]], feat.geometry)
                if not pts:
                    continue
                cx = 0
                cy = 0
                cmds.append((1 & 0x7) | (len(pts) << 3))
                for x, y in pts:
                    cmds.append(_zigzag_encode(x - cx))
                    cmds.append(_zigzag_encode(y - cy))
                    cx, cy = x, y
            elif feat.geom_type == GEOM_LINESTRING:
                raw_lines = feat.geometry
                lines: list[list[tuple[int, int]]] = (
                    [raw_lines]  # type: ignore[list-item]
                    if raw_lines and isinstance(raw_lines[0], tuple)
                    else raw_lines  # type: ignore[assignment]
                )
                cx = 0
                cy = 0
                for line in lines:
                    if len(line) < 2:
                        continue
                    dedup: list[tuple[int, int]] = [line[0]]
                    for pt in line[1:]:
                        if pt != dedup[-1]:
                            dedup.append(pt)
                    if len(dedup) < 2:
                        continue
                    x0, y0 = dedup[0]
                    cmds.append((1 & 0x7) | (1 << 3))
                    cmds.append(_zigzag_encode(x0 - cx))
                    cmds.append(_zigzag_encode(y0 - cy))
                    cx, cy = x0, y0
                    cmds.append((2 & 0x7) | ((len(dedup) - 1) << 3))
                    for x, y in dedup[1:]:
                        cmds.append(_zigzag_encode(x - cx))
                        cmds.append(_zigzag_encode(y - cy))
                        cx, cy = x, y
                if not cmds:
                    continue
            else:
                continue

            f_bytes = bytearray()
            f_bytes.extend(_pb_field_varint(1, feat.feature_id))
            if tags:
                f_bytes.extend(_pb_field_bytes(2, _pack_varints(tags)))
            f_bytes.extend(_pb_field_varint(3, feat.geom_type))
            f_bytes.extend(_pb_field_bytes(4, _pack_varints(cmds)))
            encoded_features.append(_pb_field_bytes(2, bytes(f_bytes)))

        if not encoded_features:
            continue

        layer_bytes = bytearray()
        layer_bytes.extend(_pb_field_varint(15, 2))
        layer_bytes.extend(_pb_field_bytes(1, layer_name.encode("utf-8")))
        for fb in encoded_features:
            layer_bytes.extend(fb)
        for k in keys:
            layer_bytes.extend(_pb_field_bytes(3, k.encode("utf-8")))
        for v in values:
            layer_bytes.extend(_pb_field_bytes(4, _encode_pb_value(v)))
        layer_bytes.extend(_pb_field_varint(5, extent))
        tile_parts.append(_pb_field_bytes(3, bytes(layer_bytes)))

    return b"".join(tile_parts)


def decode_mvt_tile(data: bytes) -> dict[str, list[dict[str, Any]]]:
    """Minimal MVT v2 decoder returning {layer_name: [{id, type, properties}]} for verification."""

    def _read_value(raw: bytes) -> Any:
        pos = 0
        while pos < len(raw):
            tag, pos = decode_varint(raw, pos)
            fn, wt = tag >> 3, tag & 0x7
            if wt == 2 and fn == 1:
                ln, pos = decode_varint(raw, pos)
                return raw[pos : pos + ln].decode("utf-8")
            if wt == 5 and fn == 2:
                return struct.unpack("<f", raw[pos : pos + 4])[0]
            if wt == 1 and fn == 3:
                return struct.unpack("<d", raw[pos : pos + 8])[0]
            if wt == 0:
                v, pos = decode_varint(raw, pos)
                if fn == 6:
                    return _zigzag_decode(v)
                if fn == 7:
                    return bool(v)
                return v
            raise ValueError(f"unsupported MVT value wire type {wt}")
        return None

    layers_out: dict[str, list[dict[str, Any]]] = {}
    pos = 0
    while pos < len(data):
        tag, pos = decode_varint(data, pos)
        fn, wt = tag >> 3, tag & 0x7
        if fn == 3 and wt == 2:
            ln, pos = decode_varint(data, pos)
            layer_raw = data[pos : pos + ln]
            pos += ln
            name = ""
            keys: list[str] = []
            vals: list[Any] = []
            raw_feats: list[bytes] = []
            lp = 0
            while lp < len(layer_raw):
                ltag, lp = decode_varint(layer_raw, lp)
                lfn, lwt = ltag >> 3, ltag & 0x7
                if lwt == 2:
                    fln, lp = decode_varint(layer_raw, lp)
                    chunk = layer_raw[lp : lp + fln]
                    lp += fln
                    if lfn == 1:
                        name = chunk.decode("utf-8")
                    elif lfn == 2:
                        raw_feats.append(chunk)
                    elif lfn == 3:
                        keys.append(chunk.decode("utf-8"))
                    elif lfn == 4:
                        vals.append(_read_value(chunk))
                elif lwt == 0:
                    _, lp = decode_varint(layer_raw, lp)
            parsed_feats: list[dict[str, Any]] = []
            for fraw in raw_feats:
                fp = 0
                fid = 0
                ftype = 0
                ftags: list[int] = []
                while fp < len(fraw):
                    ftag, fp = decode_varint(fraw, fp)
                    ffn, fwt = ftag >> 3, ftag & 0x7
                    if fwt == 0:
                        fv, fp = decode_varint(fraw, fp)
                        if ffn == 1:
                            fid = fv
                        elif ffn == 3:
                            ftype = fv
                    elif fwt == 2:
                        bln, fp = decode_varint(fraw, fp)
                        bchunk = fraw[fp : fp + bln]
                        fp += bln
                        if ffn == 2:
                            tp = 0
                            while tp < len(bchunk):
                                tv, tp = decode_varint(bchunk, tp)
                                ftags.append(tv)
                props = {
                    keys[ftags[i]]: vals[ftags[i + 1]]
                    for i in range(0, len(ftags) - 1, 2)
                    if ftags[i] < len(keys) and ftags[i + 1] < len(vals)
                }
                parsed_feats.append({"id": fid, "type": ftype, "properties": props})
            layers_out[name] = parsed_feats
        else:
            raise ValueError(f"unexpected top-level MVT wire tag {fn}/{wt}")
    return layers_out


def lonlat_to_tile_xy(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 1 << z
    tx = int(math.floor((lon + 180.0) / 360.0 * n))
    lat_clamped = max(-85.05112878, min(85.05112878, lat))
    lat_rad = math.radians(lat_clamped)
    ty = int(math.floor((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n))
    return max(0, min(n - 1, tx)), max(0, min(n - 1, ty))


def lonlat_to_tile_px(
    lon: float, lat: float, z: int, tx: int, ty: int, extent: int = 4096
) -> tuple[int, int]:
    n = 1 << z
    xt = (lon + 180.0) / 360.0 * n
    lat_clamped = max(-85.05112878, min(85.05112878, lat))
    lat_rad = math.radians(lat_clamped)
    yt = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return round((xt - tx) * extent), round((yt - ty) * extent)


def _rot(n: int, x: int, y: int, rx: int, ry: int) -> tuple[int, int]:
    if ry == 0:
        if rx == 1:
            x = n - 1 - x
            y = n - 1 - y
        x, y = y, x
    return x, y


def zxy_to_tileid(z: int, x: int, y: int) -> int:
    if z == 0:
        return 0
    acc = ((1 << (2 * z)) - 1) // 3
    n = 1 << z
    d = 0
    s = n >> 1
    while s > 0:
        rx = 1 if (x & s) > 0 else 0
        ry = 1 if (y & s) > 0 else 0
        d += s * s * ((3 * rx) ^ ry)
        x, y = _rot(s, x, y, rx, ry)
        s >>= 1
    return acc + d


@dataclass(frozen=True)
class PmTilesEntry:
    tile_id: int
    offset: int
    length: int
    run_length: int = 1


def _serialize_directory(entries: list[PmTilesEntry]) -> bytes:
    buf = bytearray()
    buf.extend(encode_varint(len(entries)))
    last_id = 0
    for e in entries:
        buf.extend(encode_varint(e.tile_id - last_id))
        last_id = e.tile_id
    for e in entries:
        buf.extend(encode_varint(e.run_length))
    for e in entries:
        buf.extend(encode_varint(e.length))
    for i, e in enumerate(entries):
        if i > 0 and e.offset == entries[i - 1].offset + entries[i - 1].length:
            buf.extend(encode_varint(0))
        else:
            buf.extend(encode_varint(e.offset + 1))
    return gzip.compress(bytes(buf), compresslevel=6)


def _deserialize_directory(compressed: bytes) -> list[PmTilesEntry]:
    raw = gzip.decompress(compressed)
    pos = 0
    n, pos = decode_varint(raw, pos)
    tile_ids: list[int] = []
    last_id = 0
    for _ in range(n):
        delta, pos = decode_varint(raw, pos)
        last_id += delta
        tile_ids.append(last_id)
    run_lengths: list[int] = []
    for _ in range(n):
        rl, pos = decode_varint(raw, pos)
        run_lengths.append(rl)
    lengths: list[int] = []
    for _ in range(n):
        ln, pos = decode_varint(raw, pos)
        lengths.append(ln)
    offsets: list[int] = []
    for i in range(n):
        val, pos = decode_varint(raw, pos)
        if val == 0 and i > 0:
            offsets.append(offsets[i - 1] + lengths[i - 1])
        else:
            offsets.append(val - 1)
    return [
        PmTilesEntry(
            tile_id=tile_ids[i],
            offset=offsets[i],
            length=lengths[i],
            run_length=run_lengths[i],
        )
        for i in range(n)
    ]


def write_pmtiles_v3(
    output_path: Path,
    tiles: dict[tuple[int, int, int], bytes],
    *,
    bounds: tuple[float, float, float, float],
    center: tuple[float, float, int],
    metadata: dict[str, Any],
) -> int:
    """Write a PMTiles v3 archive from {(z, x, y): uncompressed_mvt_bytes}."""

    if not tiles:
        raise ValueError("cannot write PMTiles archive with zero tiles")

    min_z = min(z for z, _, _ in tiles)
    max_z = max(z for z, _, _ in tiles)

    items: list[tuple[int, bytes]] = []
    for (z, x, y), raw_mvt in tiles.items():
        tid = zxy_to_tileid(z, x, y)
        gz = gzip.compress(raw_mvt, compresslevel=6)
        items.append((tid, gz))
    items.sort(key=lambda pair: pair[0])

    entries: list[PmTilesEntry] = []
    tile_blobs: list[bytes] = []
    seen_hashes: dict[bytes, tuple[int, int]] = {}
    cursor = 0
    for tid, gz in items:
        existing = seen_hashes.get(gz)
        if existing is not None:
            off, ln = existing
        else:
            off, ln = cursor, len(gz)
            seen_hashes[gz] = (off, ln)
            tile_blobs.append(gz)
            cursor += ln
        entries.append(PmTilesEntry(tile_id=tid, offset=off, length=ln, run_length=1))

    root_dir_bytes_data = _serialize_directory(entries)
    json_bytes = gzip.compress(
        json.dumps(metadata, separators=(",", ":"), ensure_ascii=True).encode("utf-8"),
        compresslevel=6,
    )

    root_dir_offset = PMTILES_HEADER_SIZE
    root_dir_len = len(root_dir_bytes_data)
    json_offset = root_dir_offset + root_dir_len
    json_len = len(json_bytes)
    leaf_offset = 0
    leaf_len = 0
    tile_data_offset = json_offset + json_len
    tile_data_len = cursor

    min_lon, min_lat, max_lon, max_lat = bounds
    c_lon, c_lat, c_zoom = center
    header = struct.pack(
        PMTILES_HEADER_FMT,
        PMTILES_MAGIC,
        PMTILES_VERSION,
        root_dir_offset,
        root_dir_len,
        json_offset,
        json_len,
        leaf_offset,
        leaf_len,
        tile_data_offset,
        tile_data_len,
        len(entries),
        len(entries),
        len(seen_hashes),
        1,  # clustered
        COMPRESSION_GZIP,
        COMPRESSION_GZIP,
        TILE_TYPE_MVT,
        min_z,
        max_z,
        round(min_lon * 1e7),
        round(min_lat * 1e7),
        round(max_lon * 1e7),
        round(max_lat * 1e7),
        c_zoom,
        round(c_lon * 1e7),
        round(c_lat * 1e7),
    )
    assert len(header) == PMTILES_HEADER_SIZE

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as handle:
        handle.write(header)
        handle.write(root_dir_bytes_data)
        handle.write(json_bytes)
        for blob in tile_blobs:
            handle.write(blob)

    return output_path.stat().st_size


class PmTilesReader:
    """Fast indexed reader for PMTiles v3 archives built by write_pmtiles_v3."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.file_size = path.stat().st_size
        with path.open("rb") as handle:
            hdr_raw = handle.read(PMTILES_HEADER_SIZE)
            if len(hdr_raw) != PMTILES_HEADER_SIZE:
                raise ValueError("invalid PMTiles header length")
            unpacked = struct.unpack(PMTILES_HEADER_FMT, hdr_raw)
            if unpacked[0] != PMTILES_MAGIC or unpacked[1] != PMTILES_VERSION:
                raise ValueError("not a PMTiles v3 archive")
            self.root_dir_offset = int(unpacked[2])
            self.root_dir_bytes = int(unpacked[3])
            self.json_offset = int(unpacked[4])
            self.json_bytes = int(unpacked[5])
            self.tile_data_offset = int(unpacked[8])
            self.min_zoom = int(unpacked[17])
            self.max_zoom = int(unpacked[18])

            handle.seek(self.root_dir_offset)
            root_raw = handle.read(self.root_dir_bytes)
        entries = _deserialize_directory(root_raw)
        self._index: dict[int, tuple[int, int]] = {
            e.tile_id: (e.offset, e.length) for e in entries if e.run_length > 0
        }

    def get_tile_mvt(self, z: int, x: int, y: int) -> bytes | None:
        if z < self.min_zoom or z > self.max_zoom:
            return None
        tid = zxy_to_tileid(z, x, y)
        span = self._index.get(tid)
        if span is None:
            return None
        offset, length = span
        with self.path.open("rb") as handle:
            handle.seek(self.tile_data_offset + offset)
            gz = handle.read(length)
        return gzip.decompress(gz)


def clip_and_project_linestring(
    coords: Sequence[tuple[float, float]],
    z: int,
    tx: int,
    ty: int,
    *,
    extent: int = 4096,
) -> list[tuple[int, int]]:
    return [lonlat_to_tile_px(lon, lat, z, tx, ty, extent=extent) for lon, lat in coords]


def group_tiles_for_linestring(
    coords: Sequence[tuple[float, float]],
    z: int,
) -> set[tuple[int, int]]:
    tiles: set[tuple[int, int]] = set()
    if not coords:
        return tiles
    min_lon = min(pt[0] for pt in coords)
    max_lon = max(pt[0] for pt in coords)
    min_lat = min(pt[1] for pt in coords)
    max_lat = max(pt[1] for pt in coords)
    x0, y1 = lonlat_to_tile_xy(min_lon, min_lat, z)
    x1, y0 = lonlat_to_tile_xy(max_lon, max_lat, z)
    for tx in range(min(x0, x1), max(x0, x1) + 1):
        for ty in range(min(y0, y1), max(y0, y1) + 1):
            tiles.add((tx, ty))
    return tiles


def build_zoom_tile_buckets() -> dict[int, list[int]]:
    return defaultdict(list)
