"""National real-timetable ETL, livery classification, corridor snapping audit & scale fixtures."""

from __future__ import annotations

import argparse
import csv
import hashlib
import heapq
import json
import random
import time
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.data_contracts import (
    DataClassification,
    Dataset,
    DatasetVersion,
    Provenance,
)
from app.osm_import import haversine_km
from app.persistence import (
    Base,
    DatasetRow,
    DatasetVersionRow,
    RunEventRow,
    SectionRow,
    StationRow,
    TrainRouteLegRow,
    TrainRunInstanceRow,
    TrainTemplateRow,
    TrainTemplateStopRow,
    create_database_engine,
    dataset_version_id,
    line_string_wkt,
)
from app.radar_contracts import (
    ConfidenceTier,
    DataProvenance,
    RunEvent,
    TrainCategory,
    TrainRouteLeg,
    TrainRunInstance,
    TrainTemplate,
    TrainTemplateStop,
    load_radar_schedule_bundle,
)
from app.radar_engine import IST

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "local" / "railify-national.db"
DEFAULT_DUAL_SCHEDULES = PROJECT_ROOT / "data" / "phase2" / "dual-corridor-schedules.v1.json"
DEFAULT_REAL_PRIMARY = PROJECT_ROOT / "data" / "local" / "indian-railway-data-trains.json"
DEFAULT_IVB_TIMETABLES = PROJECT_ROOT / "data" / "local" / "ivb-timetables.json"
DEFAULT_IVB_ROUTES = PROJECT_ROOT / "data" / "local" / "ivb-routes.json"
DEFAULT_SUMMARY_PATH = PROJECT_ROOT / "data" / "local" / "national-schedules-report.json"

REFERENCE_TIME = datetime(2026, 7, 2, 14, 30, 0, tzinfo=IST)

# Known Indian Railways station-code renamings resolved against the active graph
STATION_CODE_ALIASES: dict[str, str] = {
    "ALD": "PRYJ",
    "MGS": "DDU",
    "HBJ": "RKMP",
    "BCT": "MMCT",
    "VGLJ": "JHS",
    "NDPM": "HBD",
    "MCTM": "UHP",
    "SBIB": "SBI",
    "MSKT": "KTHU",
    "KDJR": "KDJ",
    "BLY": "BE",
}

DAY_NAME_TO_BIT: dict[str, int] = {
    "MON": 1 << 0,
    "TUE": 1 << 1,
    "WED": 1 << 2,
    "THU": 1 << 3,
    "FRI": 1 << 4,
    "SAT": 1 << 5,
    "SUN": 1 << 6,
}

CATEGORY_SPECS: list[tuple[TrainCategory, str, str, float, float]] = [
    ("vande_bharat", "EMU-16", "saffron_white", 0.015, 88.0),
    ("rajdhani", "LHB-22", "crimson_rajdhani", 0.015, 82.0),
    ("shatabdi", "LHB-18", "shatabdi_blue_silver", 0.015, 80.0),
    ("duronto", "LHB-22", "duronto_vinyl", 0.015, 76.0),
    ("superfast", "LHB-22", "utkrisht_blue", 0.24, 62.0),
    ("express", "ICF-20", "express_icf", 0.35, 52.0),
    ("memu", "MEMU-12", "memu_silver_blue", 0.20, 44.0),
    ("passenger", "ICF-14", "memu_silver_blue", 0.15, 38.0),
]


def classify_livery_and_category(
    train_number: str,
    train_name: str,
    train_type: str = "",
) -> tuple[TrainCategory, str, str]:
    """Deterministically classify an Indian Railways service into (category, rake_type, livery)."""

    num = train_number.strip()
    name_u = train_name.upper()
    type_u = train_type.strip().upper()

    if "VISTADOME" in name_u:
        return "express", "LHB-16", "vistadome_green"

    if (
        "VANDE" in name_u
        or type_u in {"VB", "VANDE_BHARAT", "VANDE BHARAT"}
        or (
            num.startswith("26")
            and ("EXPRESS" in name_u or "EXP" in name_u or type_u in {"", "CC"})
        )
    ):
        rake = "EMU-8" if num in {"26401", "26402"} else "EMU-16"
        return "vande_bharat", rake, "saffron_white"

    if "AMRIT BHARAT" in name_u or type_u in {"AB", "AMRIT_BHARAT", "AMRIT BHARAT"}:
        return "amrit_bharat", "LHB-22", "amrit_orange_grey"

    if "RAJDHANI" in name_u or type_u in {"RAJ", "RAJDHANI", "TEJAS_RAJ", "TEJAS RAJDHANI"}:
        return "rajdhani", "LHB-22", "crimson_rajdhani"

    if (
        "SHATABDI" in name_u
        or "JANSHATABDI" in name_u
        or type_u in {"SHTB", "JSHTB", "SHATABDI", "JAN_SHATABDI", "JAN SHATABDI"}
    ):
        return "shatabdi", "LHB-18", "shatabdi_blue_silver"

    if "DURONTO" in name_u or type_u in {"DRNT", "DURONTO"}:
        return "duronto", "LHB-22", "duronto_vinyl"

    if "GARIB RATH" in name_u or "GARIBRATH" in name_u or type_u in {"GR", "GARIB_RATH"}:
        return "garib_rath", "LHB-18", "garib_rath_green"

    if type_u in {"TOY", "HERITAGE"} or any(
        kw in name_u
        for kw in (
            "DARJEELING",
            "HIMALAYAN QUEEN",
            "SHIVALIK",
            "KALKA SHIMLA",
            "KALKA-SHIMLA",
            "NILGIRI",
            "MATHERAN",
            "KANGRA",
            "TOY TRAIN",
        )
    ):
        return "heritage", "NG-7", "heritage_hill"

    if (
        type_u in {"MEMU", "DEMU", "EMU", "MMTS", "HYD", "DEL", "KLKT", "SUB"}
        or any(kw in name_u for kw in ("MEMU", "DEMU", "EMU", "MMTS", "PARIKRAMA", "SUBURBAN"))
        or num.startswith(("3", "4", "6", "7"))
    ):
        rake = "DEMU-8" if ("DEMU" in name_u or "DMU" in name_u or type_u == "DEMU") else "MEMU-12"
        return "memu", rake, "memu_silver_blue"

    if (
        type_u in {"SF", "SKR", "SUPERFAST", "TEJAS", "HUMSAFAR"}
        or any(
            kw in name_u
            for kw in (
                "SUPERFAST",
                "SF ",
                " SF",
                "SAMPARK KRANTI",
                "S KRANTI",
                "TEJAS",
                "HUMSAFAR",
                "ANTYODAYA",
                "DOUBLE DECKER",
                "GATIMAAN",
            )
        )
        or (num.startswith(("12", "20", "22")) and type_u not in {"PASS", "PASSENGER"})
    ):
        return "superfast", "LHB-22", "utkrisht_blue"

    if (
        type_u in {"PASS", "PASSENGER"}
        or "PASSENGER" in name_u
        or name_u.endswith(" PASS")
        or num.startswith("5")
    ):
        return "passenger", "ICF-14", "memu_silver_blue"

    if type_u == "MAIL" or "MAIL" in name_u:
        return "mail", "ICF-20", "express_icf"

    return "express", "ICF-20", "express_icf"


def _pick_category(rng: random.Random) -> tuple[TrainCategory, str, str, float]:
    r = rng.random()
    acc = 0.0
    for cat, rake, livery, weight, speed in CATEGORY_SPECS:
        acc += weight
        if r <= acc:
            return cat, rake, livery, speed
    return "express", "ICF-20", "express_icf", 52.0


def _parse_hhmm_to_min(raw: str) -> int | None:
    text = raw.strip()
    if not text or text.lower() in {"none", "null", "source", "dest"}:
        return None
    day_add = 0
    if "+" in text:
        base, _, plus_days = text.partition("+")
        text = base.strip()
        if plus_days.strip().isdigit():
            day_add = int(plus_days.strip()) * 1440
    parts = text.split(":")
    if len(parts) >= 2:
        return day_add + int(parts[0]) * 60 + int(parts[1])
    return day_add + int(float(text))


def _resolve_station_code(
    raw_code: str,
    stations_by_code: Mapping[str, tuple[float, float]],
) -> str | None:
    code = raw_code.strip().upper()
    if not code:
        return None
    if code in stations_by_code:
        return code
    alias = STATION_CODE_ALIASES.get(code)
    if alias and alias in stations_by_code:
        return alias
    return None


def _parse_running_days_bitmask(raw_days: Any) -> int:
    if isinstance(raw_days, int) and 1 <= raw_days <= 127:
        return raw_days
    mask = 0
    if isinstance(raw_days, dict):
        for day_key, active in raw_days.items():
            if active:
                mask |= DAY_NAME_TO_BIT.get(str(day_key).strip().upper()[:3], 0)
    elif isinstance(raw_days, list):
        for item in raw_days:
            mask |= DAY_NAME_TO_BIT.get(str(item).strip().upper()[:3], 0)
    return mask if mask > 0 else 127


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class _SnapResult:
    section_ids: list[str]
    coords: list[tuple[float, float]]
    track_km: float
    snapped: bool


@dataclass
class _LegSnapper:
    """Corridor-priority A* snapper with 1-hop/2-hop fast paths, memoization, and detour audit."""

    stations_by_code: Mapping[str, tuple[float, float]]
    adj: Mapping[str, list[tuple[str, str, float, list[tuple[float, float]]]]]
    section_gauges: Mapping[str, str]
    passing_hints: Mapping[tuple[str, str], list[str]]
    sec_lookup: dict[tuple[str, str], tuple[str, float, list[tuple[float, float]]]] = field(
        init=False
    )
    station_degrees: dict[str, int] = field(init=False)
    nbr_map: dict[str, dict[str, tuple[str, float, list[tuple[float, float]]]]] = field(init=False)
    pair_cache: dict[tuple[str, str, bool], _SnapResult] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.sec_lookup = {}
        self.station_degrees = {}
        self.nbr_map = {}
        for u, nbrs in self.adj.items():
            self.station_degrees[u] = len(nbrs)
            u_map: dict[str, tuple[str, float, list[tuple[float, float]]]] = {}
            for v, sid, dist_km, coords in nbrs:
                existing = self.sec_lookup.get((u, v))
                if existing is None or dist_km < existing[1]:
                    self.sec_lookup[(u, v)] = (sid, dist_km, coords)
                    u_map[v] = (sid, dist_km, coords)
            self.nbr_map[u] = u_map

    def _edge_weight(self, sid: str, nxt: str, dist_km: float, is_heritage: bool) -> float:
        gauge = self.section_gauges.get(sid, "broad")
        if is_heritage:
            gauge_factor = 1.0 if gauge in {"narrow", "meter", "unknown"} else 1.25
        else:
            if gauge in {"broad", "unknown"}:
                gauge_factor = 1.0
            elif gauge == "meter":
                gauge_factor = 4.0
            else:
                gauge_factor = 8.0
        hub_factor = 0.97 if self.station_degrees.get(nxt, 0) >= 3 else 1.0
        return dist_km * gauge_factor * hub_factor

    def _stitch_edges(
        self,
        edge_seq: list[tuple[str, float, list[tuple[float, float]]]],
    ) -> _SnapResult:
        sids: list[str] = []
        coords: list[tuple[float, float]] = []
        total_km = 0.0
        for sid, dist_km, e_coords in edge_seq:
            sids.append(sid)
            total_km += dist_km
            for pt in e_coords:
                if not coords or coords[-1] != pt:
                    coords.append(pt)
        if len(coords) < 2 and edge_seq:
            coords = list(edge_seq[0][2])
        return _SnapResult(
            section_ids=sids,
            coords=coords,
            track_km=total_km,
            snapped=True,
        )

    def _snap_pair_astar(self, u: str, v: str, is_heritage: bool) -> _SnapResult:
        key = (u, v, is_heritage)
        cached = self.pair_cache.get(key)
        if cached is not None:
            return cached

        if u == v or u not in self.stations_by_code or v not in self.stations_by_code:
            res = _SnapResult([], [], 0.0, False)
            self.pair_cache[key] = res
            return res

        # 1-hop direct edge fast path
        direct = self.sec_lookup.get((u, v))
        if direct is not None:
            sid, dist_km, coords = direct
            gauge = self.section_gauges.get(sid, "broad")
            if is_heritage or gauge in {"broad", "unknown"}:
                res = _SnapResult([sid], list(coords), dist_km, True)
                self.pair_cache[key] = res
                return res

        # 2-hop shared-neighbor fast path
        u_nbrs = self.nbr_map.get(u, {})
        v_nbrs = self.nbr_map.get(v, {})
        EdgeInfo = tuple[str, float, list[tuple[float, float]]]
        best_two_hop: tuple[float, EdgeInfo, EdgeInfo] | None = None
        for mid, e1 in u_nbrs.items():
            if mid not in v_nbrs or mid in {u, v}:
                continue
            e2_rev = self.nbr_map.get(mid, {}).get(v)
            if e2_rev is None:
                continue
            w = self._edge_weight(e1[0], mid, e1[1], is_heritage) + self._edge_weight(
                e2_rev[0], v, e2_rev[1], is_heritage
            )
            if best_two_hop is None or w < best_two_hop[0]:
                best_two_hop = (w, e1, e2_rev)
        if best_two_hop is not None:
            e1, e2 = best_two_hop[1], best_two_hop[2]
            res = self._stitch_edges([e1, e2])
            self.pair_cache[key] = res
            return res

        # Bounded corridor-priority A*
        lon_u, lat_u = self.stations_by_code[u]
        lon_v, lat_v = self.stations_by_code[v]
        straight_km = haversine_km(lat_u, lon_u, lat_v, lon_v)
        max_cost = max(60.0, straight_km * 2.2)

        heap: list[tuple[float, float, str]] = [(straight_km * 0.96, 0.0, u)]
        best_g: dict[str, float] = {u: 0.0}
        prev_edge: dict[str, tuple[str, str, float, list[tuple[float, float]]]] = {}
        expansions = 0

        while heap and expansions < 12_000:
            _f, g, curr = heapq.heappop(heap)
            if g > best_g.get(curr, float("inf")):
                continue
            if curr == v:
                chain: list[tuple[str, float, list[tuple[float, float]]]] = []
                node = v
                while node != u:
                    p_node, sid, dist_km, coords = prev_edge[node]
                    chain.append((sid, dist_km, coords))
                    node = p_node
                chain.reverse()
                res = self._stitch_edges(chain)
                self.pair_cache[key] = res
                return res

            expansions += 1
            for nxt, sid, dist_km, coords in self.adj.get(curr, ()):
                w = g + self._edge_weight(sid, nxt, dist_km, is_heritage)
                if w > max_cost or w >= best_g.get(nxt, float("inf")):
                    continue
                best_g[nxt] = w
                prev_edge[nxt] = (curr, sid, dist_km, coords)
                nlon, nlat = self.stations_by_code[nxt]
                h = haversine_km(nlat, nlon, lat_v, lon_v) * 0.96
                heapq.heappush(heap, (w + h, w, nxt))

        if direct is not None:
            sid, dist_km, coords = direct
            res = _SnapResult([sid], list(coords), dist_km, True)
        else:
            res = _SnapResult([], [], 0.0, False)
        self.pair_cache[key] = res
        return res

    def snap_leg(
        self,
        u: str,
        v: str,
        scheduled_leg_km: float | None,
        *,
        is_heritage: bool = False,
    ) -> tuple[_SnapResult, float | None, bool]:
        """Snap u->v via OSM A* + optional passing hints, returning (result, ratio, outlier)."""

        res = self._snap_pair_astar(u, v, is_heritage)

        if scheduled_leg_km is not None and scheduled_leg_km >= 10.0:
            ratio = (res.track_km / scheduled_leg_km) if res.snapped else None
            if (not res.snapped or (ratio is not None and ratio > 1.25)) and (
                hint := self.passing_hints.get((u, v))
            ):
                hint_edges: list[tuple[str, float, list[tuple[float, float]]]] = []
                hint_ok = True
                for h_u, h_v in zip(hint, hint[1:], strict=False):
                    sub = self._snap_pair_astar(h_u, h_v, is_heritage)
                    if not sub.snapped:
                        hint_ok = False
                        break
                    for sid in sub.section_ids:
                        # Recover per-section distance/coords via sec_lookup/adj
                        found = False
                        for nbr, s_id, d_km, crds in self.adj.get(h_u, ()):
                            if s_id == sid:
                                hint_edges.append((s_id, d_km, crds))
                                h_u = nbr
                                found = True
                                break
                        if not found:
                            # Use already-stitched coordinates directly
                            avg_km = sub.track_km / len(sub.section_ids)
                            hint_edges.append((sid, avg_km, sub.coords))
                            break
                if hint_ok and hint_edges:
                    hint_res = self._stitch_edges(hint_edges)
                    hint_ratio = hint_res.track_km / scheduled_leg_km
                    if not res.snapped or abs(hint_ratio - 1.0) < abs((ratio or 99.0) - 1.0):
                        res = hint_res
                        ratio = hint_ratio

            final_ratio = (res.track_km / scheduled_leg_km) if res.snapped else None
            if not res.snapped or (final_ratio is not None and final_ratio > 1.65):
                # Reject severe detour / disconnected chord and fall back cleanly
                direct_coords = [self.stations_by_code[u], self.stations_by_code[v]]
                fallback_km = max(
                    haversine_km(
                        direct_coords[0][1],
                        direct_coords[0][0],
                        direct_coords[1][1],
                        direct_coords[1][0],
                    ),
                    0.5,
                )
                fallback = _SnapResult(
                    section_ids=[f"section:{u}-{v}"],
                    coords=direct_coords,
                    track_km=fallback_km,
                    snapped=False,
                )
                return fallback, final_ratio, True

            is_outlier = final_ratio is not None and (final_ratio > 1.25 or final_ratio < 0.75)
            return res, round(final_ratio, 3) if final_ratio is not None else None, is_outlier

        if not res.snapped:
            direct_coords = [self.stations_by_code[u], self.stations_by_code[v]]
            fallback_km = max(
                haversine_km(
                    direct_coords[0][1],
                    direct_coords[0][0],
                    direct_coords[1][1],
                    direct_coords[1][0],
                ),
                0.5,
            )
            return (
                _SnapResult(
                    section_ids=[f"section:{u}-{v}"],
                    coords=direct_coords,
                    track_km=fallback_km,
                    snapped=False,
                ),
                None,
                False,
            )
        return res, None, False


def _load_ivb_routes_lookup(routes_path: Path | None) -> dict[str, dict[str, Any]]:
    if routes_path is None or not routes_path.is_file():
        return {}
    raw = json.loads(routes_path.read_text(encoding="utf-8"))
    by_train: dict[str, dict[str, Any]] = {}
    if isinstance(raw, list):
        for entry in raw:
            pair = str(entry.get("n", ""))
            for num in pair.split("/"):
                num_s = num.strip().zfill(5)
                if len(num_s) == 5 and num_s.isdigit():
                    by_train[num_s] = entry
    return by_train


def _load_raw_real_records(
    input_path: Path,
    ivb_routes_path: Path | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Parse Railify JSON/CSV, prasenjit-27 trains.json, or IVB timetables.json."""

    raw_trains: dict[str, dict[str, Any]] = {}
    source_meta: dict[str, Any] = {
        "file": str(input_path.relative_to(PROJECT_ROOT))
        if input_path.is_relative_to(PROJECT_ROOT)
        else str(input_path),
        "sha256": _sha256_file(input_path),
    }

    suffix = input_path.suffix.lower()
    if suffix == ".json":
        payload = json.loads(input_path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and isinstance(payload.get("trains"), dict):
            # IVB timetables.json format
            source_meta["snapshot_date"] = str(payload.get("checked") or "unknown")
            source_meta["source_url"] = "https://raw.githubusercontent.com/SyaamantakDas/IVB/main/data/timetables.json"
            source_meta["license"] = "ODbL-1.0"
            routes_by_num = _load_ivb_routes_lookup(ivb_routes_path)
            for num_raw, rec in payload["trains"].items():
                num = str(num_raw).strip().zfill(5)
                if not (len(num) == 5 and num.isdigit()):
                    continue
                route_meta = routes_by_num.get(num, {})
                route_stops: list[str] = [str(s).upper() for s in route_meta.get("s", [])]
                route_km: list[float] = [float(k) for k in route_meta.get("k", [])]
                km_map: dict[str, float] = {}
                if len(route_stops) == len(route_km):
                    if route_meta.get("n", "").startswith(f"{num}/"):
                        km_map = dict(zip(route_stops, route_km, strict=False))
                    elif route_km:
                        total_k = route_km[-1]
                        km_map = {
                            code: round(total_k - km, 2)
                            for code, km in zip(route_stops, route_km, strict=False)
                        }
                times = rec.get("times", {})
                stops = []
                for seq, (st_code, pair) in enumerate(times.items(), start=1):
                    arr_s = pair[0] if isinstance(pair, list) and len(pair) >= 1 else None
                    dep_s = pair[1] if isinstance(pair, list) and len(pair) >= 2 else None
                    stops.append(
                        {
                            "sequence": seq,
                            "station_code": str(st_code).strip().upper(),
                            "arrival": arr_s,
                            "departure": dep_s,
                            "dist_km": km_map.get(str(st_code).strip().upper()),
                        }
                    )
                label = str(route_meta.get("l") or f"{rec.get('from', '')} - {rec.get('to', '')}")
                raw_trains[num] = {
                    "train_number": num,
                    "name": f"{label} Vande Bharat Express",
                    "type": "vande_bharat",
                    "run_days_bitmask": _parse_running_days_bitmask(rec.get("days")),
                    "overall_distance_km": route_meta.get("km"),
                    "stops": stops,
                }
        else:
            records = payload if isinstance(payload, list) else payload.get("trains", [])
            if any("trainNumber" in rec for rec in records[:5]):
                source_meta["source_url"] = (
                    "https://raw.githubusercontent.com/prasenjit-27/Indian-Railway-Data/main/trains.json"
                )
                source_meta["license"] = "MIT"
                source_meta["snapshot_date"] = "2026-08-30"
            for rec in records:
                num_raw = str(rec.get("train_number") or rec.get("trainNumber") or "").strip()
                num = num_raw.zfill(5) if num_raw.isdigit() else num_raw
                if len(num) != 5 or not num.isdigit():
                    continue
                raw_stops = rec.get("stops") or rec.get("completeOrderedRoute") or []
                norm_stops = []
                for idx, st in enumerate(raw_stops, start=1):
                    norm_stops.append(
                        {
                            "sequence": int(st.get("sequence") or st.get("seq") or idx),
                            "station_code": str(
                                st.get("station_code") or st.get("stationCode") or ""
                            )
                            .strip()
                            .upper(),
                            "arr_offset_min": st.get("arr_offset_min"),
                            "dep_offset_min": st.get("dep_offset_min"),
                            "arrival": st.get("arrival") or st.get("arrivalTime"),
                            "departure": st.get("departure") or st.get("departureTime"),
                            "journey_day": (
                                st.get("journeyDay") or st.get("journey_day") or st.get("day")
                            ),
                            "dist_km": st.get("dist_km") or st.get("distance"),
                        }
                    )
                norm_stops.sort(key=lambda s: s["sequence"])
                raw_trains[num] = {
                    "train_number": num,
                    "name": str(rec.get("name") or rec.get("trainName") or f"Train {num}").strip(),
                    "type": str(rec.get("category") or rec.get("type") or "").strip(),
                    "run_days_bitmask": _parse_running_days_bitmask(
                        rec.get("run_days_bitmask") or rec.get("runningDays")
                    ),
                    "overall_distance_km": rec.get("overallDistanceKm"),
                    "stops": norm_stops,
                }
    elif suffix == ".csv":
        grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
        with input_path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                num = str(row.get("train_number", "")).strip().zfill(5)
                if len(num) == 5 and num.isdigit():
                    grouped[num].append(row)
        for num, rows in grouped.items():
            rows.sort(key=lambda r: int(r.get("seq", 0)))
            raw_trains[num] = {
                "train_number": num,
                "name": rows[0].get("train_name") or f"Train {num}",
                "type": rows[0].get("category") or "express",
                "run_days_bitmask": 127,
                "overall_distance_km": None,
                "stops": [
                    {
                        "sequence": int(r.get("seq") or i),
                        "station_code": str(r.get("station_code", "")).strip().upper(),
                        "arr_offset_min": r.get("arr_offset_min"),
                        "dep_offset_min": r.get("dep_offset_min"),
                        "arrival": r.get("arrival"),
                        "departure": r.get("departure"),
                        "journey_day": r.get("journey_day") or r.get("day"),
                        "dist_km": r.get("dist_km") or r.get("distance"),
                    }
                    for i, r in enumerate(rows, start=1)
                ],
            }
    else:
        raise ValueError(f"Unsupported schedule format: {input_path.suffix}")

    source_meta["train_count_raw"] = len(raw_trains)
    return raw_trains, source_meta


def _build_passing_hints(
    raw_trains: Mapping[str, dict[str, Any]],
    stations_by_code: Mapping[str, tuple[float, float]],
    station_degrees: Mapping[str, int],
) -> dict[tuple[str, str], list[str]]:
    """Harvest observed intermediate station chains from completeOrderedRoute dumps."""

    hints: dict[tuple[str, str], list[str]] = {}
    for rec in raw_trains.values():
        stops = rec.get("stops", [])
        if len(stops) < 6:
            continue
        codes: list[str] = []
        for s in stops:
            resolved = _resolve_station_code(str(s.get("station_code", "")), stations_by_code)
            if resolved and (not codes or codes[-1] != resolved):
                codes.append(resolved)
        if len(codes) < 6:
            continue
        hub_indices = [
            i
            for i, c in enumerate(codes)
            if i == 0 or i == len(codes) - 1 or station_degrees.get(c, 0) >= 3
        ]
        for pos, i in enumerate(hub_indices):
            for j in hub_indices[pos + 1 : pos + 5]:
                if 2 <= (j - i) <= 22:
                    pair = (codes[i], codes[j])
                    if pair not in hints:
                        hints[pair] = codes[i : j + 1]
                        if len(hints) >= 40_000:
                            return hints
    return hints


def _build_run_instances_for_template(
    train_number: str,
    stops: list[TrainTemplateStop],
    run_days_bitmask: int,
) -> list[TrainRunInstance]:
    """Instantiate active runs across multi-day start dates overlapping the radar window."""

    first_off = stops[0].dep_offset_min or stops[0].arr_offset_min or 0
    last_off = stops[-1].arr_offset_min or stops[-1].dep_offset_min or first_off
    dur_min = max(1, last_off - first_off)
    lookback_days = max(1, min(14, (dur_min // 1440) + 2))

    window_lo = REFERENCE_TIME - timedelta(hours=13)
    window_hi = REFERENCE_TIME + timedelta(hours=5)
    ref_iso = REFERENCE_TIME.isoformat()
    ref_date = REFERENCE_TIME.date()

    instances: list[TrainRunInstance] = []
    for delta_days in range(lookback_days, -1, -1):
        start_day = ref_date - timedelta(days=delta_days)
        if not (run_days_bitmask & (1 << start_day.weekday())):
            continue
        midnight = datetime(
            start_day.year, start_day.month, start_day.day, 0, 0, 0, tzinfo=IST
        )
        run_start = midnight + timedelta(minutes=first_off)
        run_end = midnight + timedelta(minutes=last_off)
        if run_end >= window_lo and run_start <= window_hi:
            instances.append(
                TrainRunInstance(
                    train_number=train_number,
                    start_date_ist=start_day.strftime("%Y-%m-%d"),
                    status="running",
                    last_station_code=stops[0].station_code,
                    last_event_at=run_start.isoformat(),
                    delay_min=0,
                    confidence_tier="schedule_estimated",
                    uncertainty_km=4.0,
                    source="real_timetable_import",
                    updated_at=ref_iso,
                )
            )

    if not instances:
        # Nearest operating day so /api/trains/{num}/runs always resolves a valid run
        nearest_date = ref_date
        for d_off in range(7):
            cand = ref_date - timedelta(days=d_off)
            if run_days_bitmask & (1 << cand.weekday()):
                nearest_date = cand
                break
        instances.append(
            TrainRunInstance(
                train_number=train_number,
                start_date_ist=nearest_date.strftime("%Y-%m-%d"),
                status="scheduled",
                last_station_code=stops[0].station_code,
                last_event_at=None,
                delay_min=0,
                confidence_tier="schedule_estimated",
                uncertainty_km=5.0,
                source="real_timetable_import",
                updated_at=ref_iso,
            )
        )
    return instances


def import_real_timetable_dump(
    input_path: Path,
    stations_by_code: dict[str, tuple[float, float]],
    adj: dict[str, list[tuple[str, str, float, list[tuple[float, float]]]]],
    graph_checksum: str,
    *,
    section_gauges: Mapping[str, str] | None = None,
    ivb_routes_path: Path | None = None,
    extra_input_paths: list[Path] | None = None,
    audit_report: dict[str, Any] | None = None,
) -> tuple[
    list[TrainTemplate],
    list[TrainTemplateStop],
    list[TrainRouteLeg],
    list[TrainRunInstance],
    list[RunEvent],
]:
    """Canonical importer for open Indian Railways JSON/CSV schedule dumps with A* snapping."""

    all_paths = [input_path, *(extra_input_paths or [])]
    for p in all_paths:
        if not p.is_file():
            raise FileNotFoundError(f"Real timetable input not found: {p}")

    merged_raw: dict[str, dict[str, Any]] = {}
    sources_meta: list[dict[str, Any]] = []
    for p in all_paths:
        raw_map, s_meta = _load_raw_real_records(p, ivb_routes_path=ivb_routes_path)
        merged_raw.update(raw_map)
        sources_meta.append(s_meta)

    station_degrees = {u: len(nbrs) for u, nbrs in adj.items()}
    passing_hints = _build_passing_hints(merged_raw, stations_by_code, station_degrees)
    snapper = _LegSnapper(
        stations_by_code=stations_by_code,
        adj=adj,
        section_gauges=section_gauges or {},
        passing_hints=passing_hints,
    )

    prov = Provenance(
        source_name="Open Indian Railways National Timetables (MIT + ODbL)",
        source_url="https://indianrailways.gov.in/",  # type: ignore[arg-type]
        license="MIT + ODbL-1.0",
        retrieved_at="2026-12-18T00:00:00Z",
        confidence="canonical open timetable import tagged real_timetable",
    )

    templates: list[TrainTemplate] = []
    stops_out: list[TrainTemplateStop] = []
    legs_out: list[TrainRouteLeg] = []
    runs_out: list[TrainRunInstance] = []
    events_out: list[RunEvent] = []

    snapped_legs_count = 0
    fallback_legs_count = 0
    audited_long_legs = 0
    flagged_outlier_count = 0
    outlier_legs: list[dict[str, Any]] = []
    multiday_trains_count = 0
    max_journey_min = 0

    for num, rec in sorted(merged_raw.items()):
        raw_stops = rec.get("stops", [])
        resolved_stops: list[tuple[str, dict[str, Any]]] = []
        for s in raw_stops:
            code = _resolve_station_code(str(s.get("station_code", "")), stations_by_code)
            if code is None:
                continue
            if resolved_stops and resolved_stops[-1][0] == code:
                continue
            resolved_stops.append((code, s))
        if len(resolved_stops) < 2:
            continue

        train_name = str(rec.get("name") or f"Train {num}")
        cat, rake_type, livery = classify_livery_and_category(
            num, train_name, str(rec.get("type") or "")
        )
        is_heritage = cat == "heritage"

        # Compute route-level straight-line distance for leg circuity estimation if stop dist == 0
        raw_straight_total = 0.0
        for (c1, _), (c2, _) in zip(resolved_stops, resolved_stops[1:], strict=False):
            p1, p2 = stations_by_code[c1], stations_by_code[c2]
            raw_straight_total += haversine_km(p1[1], p1[0], p2[1], p2[0])
        overall_km_raw = rec.get("overall_distance_km")
        train_circuity = 1.15
        if overall_km_raw and raw_straight_total > 1.0:
            ratio_est = float(overall_km_raw) / raw_straight_total
            train_circuity = max(1.05, min(1.45, ratio_est))

        # Parse monotonic multi-day stop timings using real clock rollovers
        # (ignores corrupted upstream journeyDay jumps on local passenger trains)
        parsed_times: list[tuple[str, bool, int | None, int | None, int, float | None]] = []
        prev_off = 0
        rollover_days = 0
        prev_tod = -1
        many_passing_stops = len(resolved_stops) > 15
        for idx, (code, rs) in enumerate(resolved_stops):
            arr_off_raw = rs.get("arr_offset_min")
            dep_off_raw = rs.get("dep_offset_min")

            if arr_off_raw is not None and str(arr_off_raw).strip() != "":
                arr_m: int | None = int(float(arr_off_raw))
            else:
                base_a = _parse_hhmm_to_min(str(rs.get("arrival") or ""))
                if base_a is not None:
                    if base_a >= 1440:
                        arr_m = base_a
                    else:
                        if prev_tod >= 0 and base_a < prev_tod - 120:
                            rollover_days += 1
                        prev_tod = base_a
                        arr_m = rollover_days * 1440 + base_a
                else:
                    arr_m = None

            if dep_off_raw is not None and str(dep_off_raw).strip() != "":
                dep_m: int | None = int(float(dep_off_raw))
            else:
                base_d = _parse_hhmm_to_min(str(rs.get("departure") or ""))
                if base_d is not None:
                    if base_d >= 1440:
                        dep_m = base_d
                    else:
                        if prev_tod >= 0 and base_d < prev_tod - 120:
                            rollover_days += 1
                        prev_tod = base_d
                        dep_m = rollover_days * 1440 + base_d
                else:
                    dep_m = None

            if idx == 0:
                if dep_m is None and arr_m is not None:
                    dep_m = arr_m
                if arr_m is not None and dep_m is not None and dep_m < arr_m:
                    arr_m = None
            if idx == len(resolved_stops) - 1:
                if arr_m is None and dep_m is not None:
                    arr_m = dep_m
                if arr_m is not None and dep_m is not None and dep_m < arr_m:
                    dep_m = None
            if arr_m is None and dep_m is None:
                arr_m = prev_off + 15
                dep_m = arr_m + (0 if idx == len(resolved_stops) - 1 else 2)

            if idx > 0 and arr_m is not None and arr_m <= prev_off:
                arr_m = prev_off + 1
            if dep_m is not None:
                ref_a = arr_m if arr_m is not None else prev_off
                if dep_m < ref_a:
                    dep_m = ref_a

            if arr_m is not None and arr_m < 0:
                arr_m = 0
            if dep_m is not None and dep_m < 0:
                dep_m = 0

            if idx == 0:
                is_halt = True
            elif idx == len(resolved_stops) - 1:
                is_halt = True
            elif many_passing_stops and arr_m is not None and dep_m is not None and dep_m == arr_m:
                is_halt = False
            else:
                is_halt = True

            min_halt = (
                2
                if is_halt and arr_m is not None and dep_m is not None and dep_m > arr_m
                else 0
            )
            prev_off = dep_m if dep_m is not None else (arr_m or prev_off)

            dist_raw = rs.get("dist_km")
            dist_val = (
                float(dist_raw)
                if dist_raw is not None and str(dist_raw).strip() != ""
                else None
            )
            parsed_times.append((code, is_halt, arr_m, dep_m, min_halt, dist_val))

        first_off = parsed_times[0][3] or parsed_times[0][2] or 0
        last_off = parsed_times[-1][2] or parsed_times[-1][3] or first_off
        dur_min = max(0, last_off - first_off)
        max_journey_min = max(max_journey_min, dur_min)
        if dur_min >= 1440:
            multiday_trains_count += 1

        # Snap route legs via corridor-priority A* and build monotonic geometry
        t_stops: list[TrainTemplateStop] = []
        t_legs: list[TrainRouteLeg] = []
        cum_km = 0.0

        t_stops.append(
            TrainTemplateStop(
                train_number=num,
                seq=1,
                station_code=parsed_times[0][0],
                is_halt=parsed_times[0][1],
                arr_offset_min=parsed_times[0][2],
                dep_offset_min=parsed_times[0][3],
                min_halt_min=parsed_times[0][4],
                dist_km=0.0,
            )
        )

        for idx in range(1, len(parsed_times)):
            u = parsed_times[idx - 1][0]
            v, is_halt, arr_m, dep_m, min_halt, dist_v = parsed_times[idx]
            dist_u = parsed_times[idx - 1][5]

            p_u, p_v = stations_by_code[u], stations_by_code[v]
            straight_km = haversine_km(p_u[1], p_u[0], p_v[1], p_v[0])
            if dist_u is not None and dist_v is not None and dist_v > dist_u:
                scheduled_leg_km = dist_v - dist_u
            elif straight_km >= 8.0:
                scheduled_leg_km = straight_km * train_circuity
            else:
                scheduled_leg_km = None

            snap_res, snap_ratio, is_outlier = snapper.snap_leg(
                u,
                v,
                scheduled_leg_km,
                is_heritage=is_heritage,
            )
            if snap_res.snapped:
                snapped_legs_count += 1
            else:
                fallback_legs_count += 1
            if scheduled_leg_km is not None and scheduled_leg_km >= 10.0:
                audited_long_legs += 1
                if is_outlier or not snap_res.snapped:
                    flagged_outlier_count += 1
                    outlier_legs.append(
                        {
                            "train_number": num,
                            "from_code": u,
                            "to_code": v,
                            "scheduled_leg_km": round(scheduled_leg_km, 2),
                            "snapped_track_km": round(snap_res.track_km, 2),
                            "snap_ratio": snap_ratio,
                            "fallback_used": not snap_res.snapped,
                        }
                    )

            coords = snap_res.coords if len(snap_res.coords) >= 2 else [p_u, p_v]
            vertex_cum = [round(cum_km, 4)]
            run_km = cum_km
            for pt_a, pt_b in zip(coords, coords[1:], strict=False):
                run_km += haversine_km(pt_a[1], pt_a[0], pt_b[1], pt_b[0])
                vertex_cum.append(round(run_km, 4))
            if vertex_cum[-1] <= cum_km:
                run_km = cum_km + max(snap_res.track_km, 0.5)
                vertex_cum[-1] = round(run_km, 4)

            t_legs.append(
                TrainRouteLeg(
                    train_number=num,
                    from_seq=idx,
                    to_seq=idx + 1,
                    from_code=u,
                    to_code=v,
                    section_ids=snap_res.section_ids,
                    start_cum_km=round(cum_km, 4),
                    end_cum_km=round(run_km, 4),
                    coordinates=coords,
                    vertex_cum_km=vertex_cum,
                    graph_checksum=graph_checksum,
                )
            )
            cum_km = run_km
            t_stops.append(
                TrainTemplateStop(
                    train_number=num,
                    seq=idx + 1,
                    station_code=v,
                    is_halt=is_halt,
                    arr_offset_min=arr_m,
                    dep_offset_min=dep_m,
                    min_halt_min=min_halt,
                    dist_km=round(cum_km, 3),
                )
            )

        run_mask = int(rec.get("run_days_bitmask") or 127)
        tpl = TrainTemplate(
            train_number=num,
            name=train_name,
            category=cat,
            rake_type=rake_type,
            livery=livery,
            run_days_bitmask=run_mask,
            origin_code=t_stops[0].station_code,
            destination_code=t_stops[-1].station_code,
            corridor_3d_ready=(num in {"26401", "26402", "14612"}),
            valid_from="2026-01-01",
            data_provenance="real_timetable",
            provenance=prov,
        )
        templates.append(tpl)
        stops_out.extend(t_stops)
        legs_out.extend(t_legs)
        runs_out.extend(_build_run_instances_for_template(num, t_stops, run_mask))

    if audit_report is not None:
        total_legs = snapped_legs_count + fallback_legs_count
        outlier_legs.sort(
            key=lambda x: (
                abs((x["snap_ratio"] or 9.9) - 1.0)
                if x["snap_ratio"] is not None
                else 9.9
            ),
            reverse=True,
        )
        audit_report.update(
            {
                "sources": sources_meta,
                "snapped_legs_osm": snapped_legs_count,
                "snapped_legs_pct": round(100.0 * snapped_legs_count / max(total_legs, 1), 2),
                "fallback_direct_legs": fallback_legs_count,
                "fallback_direct_pct": round(100.0 * fallback_legs_count / max(total_legs, 1), 2),
                "audited_long_legs": audited_long_legs,
                "flagged_outlier_count": flagged_outlier_count,
                "top_outlier_legs": outlier_legs[:20],
                "multiday_trains_count": multiday_trains_count,
                "max_journey_hours": round(max_journey_min / 60.0, 1),
                "passing_hints_indexed": len(passing_hints),
            }
        )

    return templates, stops_out, legs_out, runs_out, events_out


def generate_synthetic_scale_fixture(
    stations_by_code: dict[str, tuple[float, float]],
    adj: dict[str, list[tuple[str, str, float, list[tuple[float, float]]]]],
    graph_checksum: str,
    *,
    target_trains: int = 12_400,
    excluded_numbers: set[str] | None = None,
    seed: int = 20260702,
) -> tuple[
    list[TrainTemplate],
    list[TrainTemplateStop],
    list[TrainRouteLeg],
    list[TrainRunInstance],
    list[RunEvent],
]:
    """Generate deterministic national synthetic_scale_fixture across real OSM sections."""

    rng = random.Random(seed)
    excluded = excluded_numbers or set()

    connected_codes = sorted(code for code, nbrs in adj.items() if nbrs)
    hub_codes = sorted(code for code in connected_codes if len(adj[code]) >= 3)
    if not hub_codes:
        hub_codes = connected_codes

    prov = Provenance(
        source_name="Railify Synthetic Scale Benchmark Fixture (real OSM national graph)",
        source_url="https://download.geofabrik.de/asia/india.html",  # type: ignore[arg-type]
        license="ODbL-1.0 + Apache-2.0",
        retrieved_at="2026-07-01T00:00:00Z",
        confidence="synthetic_scale_fixture for national performance benchmarking only",
    )

    templates: list[TrainTemplate] = []
    stops_out: list[TrainTemplateStop] = []
    legs_out: list[TrainRouteLeg] = []
    runs_out: list[TrainRunInstance] = []
    events_out: list[RunEvent] = []

    ref_min_of_day = REFERENCE_TIME.hour * 60 + REFERENCE_TIME.minute  # 870

    generated = 0
    num_cursor = 10_000
    while generated < target_trains:
        num = f"{num_cursor:05d}"
        num_cursor += 1
        if num in excluded:
            continue
        if num_cursor > 99_999:
            break

        cat, rake, livery, avg_kmh = _pick_category(rng)
        is_flagship = cat in {"vande_bharat", "rajdhani", "shatabdi", "duronto"}

        start_code = rng.choice(hub_codes if is_flagship else connected_codes)
        num_legs = rng.randint(8, 16) if is_flagship else rng.randint(5, 12)

        path_codes: list[str] = [start_code]
        path_sections: list[tuple[str, float, list[tuple[float, float]]]] = []
        visited_in_train = {start_code}
        prev_vec: tuple[float, float] | None = None

        curr = start_code
        for _ in range(num_legs):
            nbrs = [n for n in adj[curr] if n[0] not in visited_in_train]
            if not nbrs:
                break
            if prev_vec is not None and len(nbrs) > 1:
                cx, cy = stations_by_code[curr]
                scored: list[tuple[float, tuple[str, str, float, list[tuple[float, float]]]]] = []
                for item in nbrs:
                    nx, ny = stations_by_code[item[0]]
                    dx, dy = nx - cx, ny - cy
                    mag = (dx * dx + dy * dy) ** 0.5 or 1e-6
                    dot = (prev_vec[0] * dx + prev_vec[1] * dy) / mag
                    scored.append((dot + rng.uniform(-0.25, 0.25), item))
                scored.sort(key=lambda x: x[0], reverse=True)
                chosen = scored[0][1]
            else:
                chosen = rng.choice(nbrs)

            nxt, sid, dist_km, coords = chosen
            cx, cy = stations_by_code[curr]
            nx, ny = stations_by_code[nxt]
            mag = ((nx - cx) ** 2 + (ny - cy) ** 2) ** 0.5 or 1e-6
            prev_vec = ((nx - cx) / mag, (ny - cy) / mag)

            path_codes.append(nxt)
            path_sections.append((sid, dist_km, coords))
            visited_in_train.add(nxt)
            curr = nxt

        if len(path_codes) < 3:
            continue

        if rng.random() < 0.30:
            dep_min = ref_min_of_day - rng.randint(15, 210)
            if dep_min < 0:
                start_date = "2026-07-01"
                dep_min += 1440
            else:
                start_date = "2026-07-02"
        else:
            dep_min = rng.randint(0, 1439)
            start_date = "2026-07-02"

        t_stops: list[TrainTemplateStop] = []
        cum_km = 0.0
        curr_min = dep_min
        for idx, code in enumerate(path_codes):
            seq = idx + 1
            if idx == 0:
                t_stops.append(
                    TrainTemplateStop(
                        train_number=num,
                        seq=seq,
                        station_code=code,
                        is_halt=True,
                        arr_offset_min=None,
                        dep_offset_min=curr_min,
                        min_halt_min=0,
                        dist_km=0.0,
                    )
                )
            else:
                sid, dist_km, coords = path_sections[idx - 1]
                leg_min = max(6, round((dist_km / avg_kmh) * 60.0))
                arr_min = curr_min + leg_min
                is_last = idx == len(path_codes) - 1
                halt_min = 0 if is_last else rng.choice([2, 2, 3, 5])
                t_stops.append(
                    TrainTemplateStop(
                        train_number=num,
                        seq=seq,
                        station_code=code,
                        is_halt=True,
                        arr_offset_min=arr_min,
                        dep_offset_min=None if is_last else arr_min + halt_min,
                        min_halt_min=0 if is_last else min(2, halt_min),
                        dist_km=round(cum_km + dist_km, 3),
                    )
                )

                vertex_cum = [round(cum_km, 4)]
                run_km = cum_km
                for pt_a, pt_b in zip(coords, coords[1:], strict=False):
                    run_km += haversine_km(pt_a[1], pt_a[0], pt_b[1], pt_b[0])
                    vertex_cum.append(round(run_km, 4))
                if vertex_cum[-1] <= cum_km:
                    vertex_cum[-1] = round(cum_km + max(dist_km, 0.5), 4)
                    run_km = vertex_cum[-1]

                legs_out.append(
                    TrainRouteLeg(
                        train_number=num,
                        from_seq=seq - 1,
                        to_seq=seq,
                        from_code=path_codes[idx - 1],
                        to_code=code,
                        section_ids=[sid],
                        start_cum_km=round(cum_km, 4),
                        end_cum_km=round(run_km, 4),
                        coordinates=coords,
                        vertex_cum_km=vertex_cum,
                        graph_checksum=graph_checksum,
                    )
                )
                cum_km = run_km
                curr_min = arr_min + halt_min

        roll = rng.random()
        if roll < 0.68:
            delay_min = rng.randint(0, 4)
        elif roll < 0.93:
            delay_min = rng.randint(6, 25)
        else:
            delay_min = rng.randint(26, 75)

        start_day_dt = datetime.fromisoformat(f"{start_date}T00:00:00+05:30")
        ev_station = t_stops[0].station_code
        ev_min = t_stops[0].dep_offset_min or dep_min
        ev_dt = start_day_dt + timedelta(minutes=ev_min + delay_min)
        conf_tier: ConfidenceTier = (
            "live_anchored" if delay_min >= 15 and rng.random() < 0.5 else "delay_adjusted"
        )

        templates.append(
            TrainTemplate(
                train_number=num,
                name=f"{path_codes[0]} - {path_codes[-1]} {cat.replace('_', ' ').title()}",
                category=cat,
                rake_type=rake,
                livery=livery,
                run_days_bitmask=127,
                origin_code=path_codes[0],
                destination_code=path_codes[-1],
                corridor_3d_ready=False,
                valid_from="2026-01-01",
                data_provenance="synthetic_scale_fixture",
                provenance=prov,
            )
        )
        stops_out.extend(t_stops)
        runs_out.append(
            TrainRunInstance(
                train_number=num,
                start_date_ist=start_date,
                status="running",
                last_station_code=ev_station,
                last_event_at=ev_dt.isoformat(),
                delay_min=delay_min,
                confidence_tier=conf_tier if delay_min > 0 else "schedule_estimated",
                uncertainty_km=0.5 if conf_tier == "live_anchored" else 2.5,
                source="synthetic_scale_benchmark",
                updated_at=REFERENCE_TIME.isoformat(),
            )
        )
        if delay_min > 0:
            events_out.append(
                RunEvent(
                    id=f"ev:{num}:{start_date}:1",
                    train_number=num,
                    start_date_ist=start_date,
                    station_code=ev_station,
                    event_type="dep",
                    observed_at=ev_dt.isoformat(),
                    delay_min=delay_min,
                    source="synthetic_scale_benchmark",
                    confidence="synthetic_benchmark",
                )
            )

        generated += 1

    return templates, stops_out, legs_out, runs_out, events_out


def persist_schedules_sqlite(
    db_path: Path,
    templates: list[TrainTemplate],
    stops: list[TrainTemplateStop],
    legs: list[TrainRouteLeg],
    runs: list[TrainRunInstance],
    events: list[RunEvent],
    *,
    dataset_id: str = "railify-national-schedules-v1",
    dataset_version: str = "1.0.0",
    data_provenance: DataProvenance = "real_timetable",
) -> None:
    """Persist templates, stops, route legs, run instances, and events to indexed SQLite tables."""

    engine = create_database_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)

    ver_id = dataset_version_id(dataset_id, dataset_version)
    sched_ds = DatasetVersion(
        dataset=Dataset(id=dataset_id, name="Railify National Schedules"),
        version=dataset_version,
        classification=DataClassification.DERIVED,
        synthetic=(data_provenance != "real_timetable"),
        provenance=templates[0].provenance,
    )

    with Session(engine) as session, session.begin():
        session.execute(delete(RunEventRow))
        session.execute(delete(TrainRunInstanceRow))
        session.execute(delete(TrainRouteLegRow))
        session.execute(delete(TrainTemplateStopRow))
        session.execute(delete(TrainTemplateRow))

        if session.get(DatasetRow, dataset_id) is None:
            session.add(DatasetRow(id=dataset_id, name=sched_ds.dataset.name))
            session.flush()
        existing_ver = session.get(DatasetVersionRow, ver_id)
        if existing_ver is None:
            session.add(
                DatasetVersionRow(
                    id=ver_id,
                    dataset_id=dataset_id,
                    version=dataset_version,
                    classification=sched_ds.classification.value,
                    synthetic=sched_ds.synthetic,
                    content_hash=f"schedules-{dataset_id}-{dataset_version}".ljust(64, "0")[:64],
                    source_name=sched_ds.provenance.source_name,
                    source_url=str(sched_ds.provenance.source_url),
                    license=sched_ds.provenance.license,
                    retrieved_at=sched_ds.provenance.retrieved_at,
                    confidence=sched_ds.provenance.confidence,
                )
            )
        else:
            existing_ver.synthetic = sched_ds.synthetic
            existing_ver.source_name = sched_ds.provenance.source_name
            existing_ver.source_url = str(sched_ds.provenance.source_url)
            existing_ver.license = sched_ds.provenance.license
            existing_ver.retrieved_at = sched_ds.provenance.retrieved_at
            existing_ver.confidence = sched_ds.provenance.confidence
        session.flush()

        session.bulk_insert_mappings(
            TrainTemplateRow,
            [
                {
                    "train_number": t.train_number,
                    "name": t.name,
                    "category": t.category,
                    "rake_type": t.rake_type,
                    "livery": t.livery,
                    "run_days_bitmask": t.run_days_bitmask,
                    "origin_code": t.origin_code,
                    "destination_code": t.destination_code,
                    "corridor_3d_ready": t.corridor_3d_ready,
                    "valid_from": t.valid_from,
                    "valid_to": t.valid_to,
                    "source_dataset_version_id": ver_id,
                    "data_provenance": t.data_provenance,
                    "provenance_json": json.dumps(t.provenance.model_dump(mode="json")),
                }
                for t in templates
            ],
        )
        session.bulk_insert_mappings(
            TrainTemplateStopRow,
            [s.model_dump() for s in stops],
        )
        session.bulk_insert_mappings(
            TrainRouteLegRow,
            [
                {
                    "train_number": leg.train_number,
                    "from_seq": leg.from_seq,
                    "to_seq": leg.to_seq,
                    "from_code": leg.from_code,
                    "to_code": leg.to_code,
                    "section_ids_json": json.dumps(leg.section_ids),
                    "start_cum_km": leg.start_cum_km,
                    "end_cum_km": leg.end_cum_km,
                    "geom": line_string_wkt(leg.coordinates),
                    "vertex_cum_km_json": json.dumps(leg.vertex_cum_km),
                    "graph_checksum": leg.graph_checksum,
                }
                for leg in legs
            ],
        )
        session.bulk_insert_mappings(
            TrainRunInstanceRow,
            [
                {
                    "train_number": r.train_number,
                    "start_date_ist": r.start_date_ist,
                    "status": r.status,
                    "last_station_code": r.last_station_code,
                    "last_event_at": r.last_event_at,
                    "delay_min": r.delay_min,
                    "confidence_tier": r.confidence_tier,
                    "uncertainty_km": r.uncertainty_km,
                    "position_basis_json": "{}",
                    "source": r.source,
                    "updated_at": r.updated_at,
                }
                for r in runs
            ],
        )
        session.bulk_insert_mappings(
            RunEventRow,
            [
                {
                    "id": ev.id,
                    "train_number": ev.train_number,
                    "start_date_ist": ev.start_date_ist,
                    "station_code": ev.station_code,
                    "event_type": ev.event_type,
                    "observed_at": ev.observed_at,
                    "observed_bucket": None,
                    "delay_min": ev.delay_min,
                    "source": ev.source,
                    "confidence": ev.confidence,
                }
                for ev in events
            ],
        )
    engine.dispose()


def build_national_schedules(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    dual_schedules_path: Path = DEFAULT_DUAL_SCHEDULES,
    real_input_path: Path | None = None,
    extra_real_inputs: list[Path] | None = None,
    ivb_routes_path: Path | None = DEFAULT_IVB_ROUTES,
    summary_path: Path = DEFAULT_SUMMARY_PATH,
    synthetic: bool = False,
    target_synthetic_trains: int = 12_400,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    engine = create_database_engine(f"sqlite:///{db_path}")
    stations_by_code: dict[str, tuple[float, float]] = {}
    adj: dict[str, list[tuple[str, str, float, list[tuple[float, float]]]]] = defaultdict(list)
    section_gauges: dict[str, str] = {}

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
        ver_id = ver_row.id
        graph_checksum = ver_row.content_hash
        for st in session.scalars(
            select(StationRow).where(StationRow.dataset_version_id == ver_id)
        ):
            stations_by_code[st.code] = (st.longitude, st.latitude)
        for sec in session.scalars(
            select(SectionRow).where(SectionRow.dataset_version_id == ver_id)
        ):
            coords = [tuple(pt) for pt in json.loads(sec.coordinates_json)]
            section_gauges[sec.section_id] = sec.gauge
            adj[sec.from_code].append((sec.to_code, sec.section_id, sec.distance_km, coords))
            adj[sec.to_code].append(
                (sec.from_code, sec.section_id, sec.distance_km, list(reversed(coords)))
            )
    engine.dispose()

    templates: list[TrainTemplate] = []
    stops: list[TrainTemplateStop] = []
    legs: list[TrainRouteLeg] = []
    runs: list[TrainRunInstance] = []
    events: list[RunEvent] = []
    seen_numbers: set[str] = set()
    audit_report: dict[str, Any] = {}

    if not synthetic:
        primary_input = real_input_path
        extras = list(extra_real_inputs or [])
        if primary_input is None:
            if not DEFAULT_REAL_PRIMARY.is_file():
                raise RuntimeError(
                    f"Real timetable input not found at {DEFAULT_REAL_PRIMARY}. "
                    "Pass --real-input or explicit --synthetic for benchmark fixtures."
                )
            primary_input = DEFAULT_REAL_PRIMARY
            if DEFAULT_IVB_TIMETABLES.is_file():
                extras.append(DEFAULT_IVB_TIMETABLES)

        # Preserve USBRL 3D corridor showcase trains (26401, 14612) before bulk import
        if dual_schedules_path.is_file():
            dual = load_radar_schedule_bundle(dual_schedules_path)
            for t in dual.templates:
                if not t.corridor_3d_ready:
                    continue
                t_stops = [s for s in dual.stops if s.train_number == t.train_number]
                if all(s.station_code in stations_by_code for s in t_stops):
                    templates.append(t.model_copy(update={"data_provenance": "real_timetable"}))
                    stops.extend(t_stops)
                    legs.extend(
                        leg.model_copy(update={"graph_checksum": graph_checksum})
                        for leg in dual.route_legs
                        if leg.train_number == t.train_number
                    )
                    runs.extend(r for r in dual.run_instances if r.train_number == t.train_number)
                    events.extend(ev for ev in dual.run_events if ev.train_number == t.train_number)
                    seen_numbers.add(t.train_number)

        rt, rs, rl, rr, re_ = import_real_timetable_dump(
            primary_input,
            stations_by_code,
            adj,
            graph_checksum,
            section_gauges=section_gauges,
            ivb_routes_path=ivb_routes_path,
            extra_input_paths=extras,
            audit_report=audit_report,
        )
        added_nums: set[str] = set()
        for t in rt:
            if t.train_number not in seen_numbers:
                templates.append(t)
                seen_numbers.add(t.train_number)
                added_nums.add(t.train_number)
        stops.extend(s for s in rs if s.train_number in added_nums)
        legs.extend(leg for leg in rl if leg.train_number in added_nums)
        runs.extend(r for r in rr if r.train_number in added_nums)
        events.extend(ev for ev in re_ if ev.train_number in added_nums)
    else:
        st_t, st_s, st_l, st_r, st_e = generate_synthetic_scale_fixture(
            stations_by_code,
            adj,
            graph_checksum,
            target_trains=target_synthetic_trains,
            excluded_numbers=seen_numbers,
        )
        templates.extend(st_t)
        stops.extend(st_s)
        legs.extend(st_l)
        runs.extend(st_r)
        events.extend(st_e)

    provs = {t.data_provenance for t in templates}
    overall_prov: DataProvenance = (
        "real_timetable"
        if provs == {"real_timetable"}
        else ("synthetic_scale_fixture" if provs == {"synthetic_scale_fixture"} else "mixed")
    )

    persist_schedules_sqlite(
        db_path,
        templates,
        stops,
        legs,
        runs,
        events,
        data_provenance=overall_prov,
    )

    cat_counts = Counter(t.category for t in templates)
    livery_counts = Counter(t.livery for t in templates)
    summary: dict[str, Any] = {
        "data_provenance": overall_prov,
        "real_timetable_trains": sum(1 for t in templates if t.data_provenance == "real_timetable"),
        "synthetic_scale_fixture_trains": sum(
            1 for t in templates if t.data_provenance == "synthetic_scale_fixture"
        ),
        "total_templates": len(templates),
        "total_stops": len(stops),
        "total_route_legs": len(legs),
        "total_run_instances": len(runs),
        "total_run_events": len(events),
        "category_counts": dict(sorted(cat_counts.items())),
        "livery_counts": dict(sorted(livery_counts.items())),
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "generated_at": datetime.now(UTC).isoformat(),
    }
    summary.update(audit_report)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--real-input", type=Path, default=None)
    parser.add_argument("--extra-real-input", type=Path, action="append", default=[])
    parser.add_argument("--ivb-routes", type=Path, default=DEFAULT_IVB_ROUTES)
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--target-trains", type=int, default=12_400)
    args = parser.parse_args()

    summary = build_national_schedules(
        db_path=args.db,
        real_input_path=args.real_input,
        extra_real_inputs=args.extra_real_input,
        ivb_routes_path=args.ivb_routes,
        synthetic=args.synthetic,
        target_synthetic_trains=args.target_trains,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
