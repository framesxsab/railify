"""Runtime loading for Railify's declared, reproducible graphs and lazy national stores."""

from __future__ import annotations

import gc
import json
import sqlite3
import struct
import sys
import threading
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, cast

from pydantic import AnyHttpUrl
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.build_pipeline import load_graph_build_declaration, project_path
from app.data_contracts import (
    DataClassification,
    Dataset,
    DatasetVersion,
    Direction,
    Gauge,
    Geometry,
    ImportBundle,
    Provenance,
    Section,
    State,
    Station,
    Zone,
    load_bundle,
)
from app.geometry import line_bbox
from app.graph_intelligence import GraphIntelligence
from app.graph_snapshots import (
    EdgeRecord,
    GraphBuildError,
    GraphBuildManifest,
    GraphEdge,
    GraphNode,
    GraphSnapshot,
    GraphStatistics,
    SlotsGraphEdge,
    build_graph_snapshot,
    checksum,
)
from app.persistence import (
    DatasetVersionRow,
    NationalStationMetricRow,
    RunEventRow,
    SectionRow,
    StationRow,
    TrainRouteLegRow,
    TrainRunInstanceRow,
    TrainTemplateRow,
    TrainTemplateStopRow,
    create_database_engine,
)
from app.radar_contracts import (
    ConfidenceTier,
    DataProvenance,
    EventType,
    RunStatus,
    TrainCategory,
    TrainRouteLeg,
)
from app.radar_engine import (
    IST,
    EventRecord,
    RadarEngine,
    RunRecord,
    SlotsLegSpan,
    SlotsRunEvent,
    SlotsRunInstance,
    SlotsStop,
    SlotsTemplate,
    StopRecord,
    TemplateRecord,
)
from app.trackside import SectionRecord, SlotsSection


@dataclass(frozen=True)
class LoadedDeclaredGraph:
    """A graph query service and the way its declared snapshot was obtained."""

    intelligence: GraphIntelligence
    source: Literal["materialized_snapshot", "in_memory_rebuild"]
    artifact_path: Path


@dataclass
class LoadedNationalRuntime:
    """Fast lazy national-scale runtime loaded from SQLite or PostgreSQL."""

    declared_graph: LoadedDeclaredGraph
    bundle: ImportBundle
    radar_engine: RadarEngine
    sections: list[SectionRecord]
    section_bboxes: dict[str, tuple[float, float, float, float]]
    section_coords_loader: Callable[[Sequence[str]], dict[str, list[tuple[float, float]]]]
    dataset_id: str
    dataset_version: str
    graph_checksum: str
    synthetic_inputs: bool
    use_scope: Literal["demo", "pilot", "operational"]


def load_declared_graph(
    project_root: Path,
    declaration_path: Path,
    *,
    artifact_path: Path | None = None,
) -> LoadedDeclaredGraph:
    """Load a verified artifact, or deterministically rebuild it in memory.

    The ignored materialised snapshot is an optimisation for image builds, not a
    hidden prerequisite for a clean source checkout. Both paths verify the
    declaration's canonical input checksum before serving data.
    """

    declaration = load_graph_build_declaration(declaration_path)
    input_path = project_path(project_root, declaration.input_path)
    bundle = load_bundle(input_path)
    input_checksum = checksum(bundle.model_dump(mode="json"))
    if input_checksum != declaration.expected_input_checksum:
        raise GraphBuildError("declared input checksum does not match the canonical source bundle")

    destination = artifact_path or project_path(project_root, declaration.output_path)
    if destination.is_file():
        intelligence = GraphIntelligence.from_path(
            destination, declaration.coverage_label, declaration.coverage_note
        )
        if intelligence.snapshot.manifest.input_checksum != input_checksum:
            raise GraphBuildError(
                "materialized graph snapshot input checksum does not match the declared source "
                "bundle"
            )
        return LoadedDeclaredGraph(
            intelligence=intelligence,
            source="materialized_snapshot",
            artifact_path=destination,
        )

    return LoadedDeclaredGraph(
        intelligence=GraphIntelligence(
            build_graph_snapshot(bundle), declaration.coverage_label, declaration.coverage_note
        ),
        source="in_memory_rebuild",
        artifact_path=destination,
    )


def _parse_linestring_wkt(wkt: str) -> list[tuple[float, float]]:
    if "LINESTRING(" in wkt:
        body = wkt.split("LINESTRING(", 1)[1].rstrip(")")
        coords: list[tuple[float, float]] = []
        for token in body.split(", "):
            lon_s, lat_s = token.split(" ")
            coords.append((float(lon_s), float(lat_s)))
        return coords

    # PostGIS returns EWKB hex for geometry columns queried without ST_AsText
    raw = bytes.fromhex(wkt.strip())
    if len(raw) < 9:
        raise ValueError("Invalid LineString geometry encoding")
    endian = "<" if raw[0] == 1 else ">"
    wkb_type = struct.unpack_from(f"{endian}I", raw, 1)[0]
    offset = 5
    if wkb_type & 0x20000000:
        offset += 4
    if (wkb_type & 0xFF) != 2:
        raise ValueError(f"Expected WKB LineString (type 2), got {wkb_type & 0xFF}")
    num_points = struct.unpack_from(f"{endian}I", raw, offset)[0]
    offset += 4
    coords = []
    for _ in range(num_points):
        lon_f, lat_f = struct.unpack_from(f"{endian}dd", raw, offset)
        coords.append((lon_f, lat_f))
        offset += 16
    return coords


def _overall_provenance(templates: dict[str, TemplateRecord]) -> DataProvenance:
    provs = {t.data_provenance for t in templates.values()}
    if not provs or provs == {"real_timetable"}:
        return "real_timetable"
    if provs == {"synthetic_scale_fixture"}:
        return "synthetic_scale_fixture"
    return "mixed"


def load_national_sqlite_runtime(
    db_path: Path,
    *,
    reference_time_ist: datetime | None = None,
) -> LoadedNationalRuntime:
    """Boot national graph + lazy RadarEngine from railify-national.db in < 4s."""

    if not db_path.is_file():
        raise FileNotFoundError(f"National SQLite database not found: {db_path}")

    ref_ist = reference_time_ist or datetime(2026, 7, 2, 14, 30, 0, tzinfo=IST)
    gc_was_enabled = gc.isenabled()
    gc.disable()
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        ver_rows = con.execute(
            "SELECT id, dataset_id, version, classification, synthetic, content_hash, "
            "source_name, source_url, license, retrieved_at, confidence "
            "FROM dataset_versions ORDER BY id"
        ).fetchall()
        if not ver_rows:
            raise RuntimeError("No dataset_versions found in national SQLite database")

        net_ver = next(
            (r for r in ver_rows if "schedule" not in str(r[1]).lower()),
            ver_rows[0],
        )
        ver_id = str(net_ver[0])
        dataset_id = str(net_ver[1])
        dataset_version = str(net_ver[2])
        classification = DataClassification(str(net_ver[3]))
        synthetic_net = bool(net_ver[4])
        graph_hash = str(net_ver[5])

        shared_prov = Provenance.model_construct(
            source_name=str(net_ver[6]),
            source_url=cast(AnyHttpUrl, str(net_ver[7])),
            license=str(net_ver[8]),
            retrieved_at=str(net_ver[9]),
            confidence=str(net_ver[10]),
        )

        station_rows = con.execute(
            "SELECT code, station_id, name, state_code, state_name, zone_code, zone_name, "
            "latitude, longitude FROM stations WHERE dataset_version_id = ? ORDER BY code",
            (ver_id,),
        ).fetchall()

        stations: list[Station] = []
        nodes: list[GraphNode] = []
        station_coords: dict[str, tuple[float, float]] = {}
        state_cache: dict[tuple[str, str], State] = {}
        zone_cache: dict[tuple[str, str], Zone] = {}
        for code, st_id, name, sc, sn, zc, zn, lat, lon in station_rows:
            code_s = sys.intern(str(code))
            lat_f = float(lat)
            lon_f = float(lon)
            station_coords[code_s] = (lon_f, lat_f)
            st_key = (sys.intern(str(sc)), sys.intern(str(sn)))
            state_obj = state_cache.get(st_key)
            if state_obj is None:
                state_obj = State.model_construct(code=st_key[0], name=st_key[1])
                state_cache[st_key] = state_obj
            zn_key = (sys.intern(str(zc)), sys.intern(str(zn)))
            zone_obj = zone_cache.get(zn_key)
            if zone_obj is None:
                zone_obj = Zone.model_construct(code=zn_key[0], name=zn_key[1])
                zone_cache[zn_key] = zone_obj

            stations.append(
                Station.model_construct(
                    id=str(st_id),
                    code=code_s,
                    name=str(name),
                    state=state_obj,
                    zone=zone_obj,
                    latitude=lat_f,
                    longitude=lon_f,
                    provenance=shared_prov,
                )
            )
            nodes.append(
                GraphNode.model_construct(
                    code=code_s,
                    name=str(name),
                    latitude=lat_f,
                    longitude=lon_f,
                    state_code=st_key[0],
                    zone_code=zn_key[0],
                    provenance=shared_prov,
                )
            )

        sections: list[SectionRecord] = []
        section_bboxes: dict[str, tuple[float, float, float, float]] = {}
        edges: list[EdgeRecord] = []
        empty_geom = Geometry.model_construct(coordinates=[])
        gauge_map = {g.value: g for g in Gauge}
        dir_map = {d.value: d for d in Direction}
        for sid, fc, tc, gauge_s, dir_s, dist_km in con.execute(
            "SELECT section_id, from_code, to_code, gauge, direction, distance_km "
            "FROM sections WHERE dataset_version_id = ? ORDER BY section_id",
            (ver_id,),
        ):
            gauge_val = gauge_map[str(gauge_s)]
            dir_val = dir_map[str(dir_s)]
            dist_f = float(dist_km)
            sid_s = sys.intern(str(sid))
            fc_s = sys.intern(str(fc))
            tc_s = sys.intern(str(tc))
            x1, y1 = station_coords[fc_s]
            x2, y2 = station_coords[tc_s]
            # Coarse endpoint bbox padded up to 0.35 deg for O(1) boot
            pad = min(0.35, max(0.01, dist_f * 0.004))
            section_bboxes[sid_s] = (
                min(x1, x2) - pad,
                min(y1, y2) - pad,
                max(x1, x2) + pad,
                max(y1, y2) + pad,
            )
            sections.append(
                SlotsSection(
                    id=sid_s,
                    from_code=fc_s,
                    to_code=tc_s,
                    gauge=gauge_val,
                    direction=dir_val,
                    distance_km=dist_f,
                    geometry=empty_geom,
                    provenance=shared_prov,
                )
            )
            edges.append(
                SlotsGraphEdge(
                    id=f"{sid_s}:forward",
                    source_section_id=sid_s,
                    from_code=fc_s,
                    to_code=tc_s,
                    distance_km=dist_f,
                    gauge=gauge_val.value,
                    provenance=shared_prov,
                )
            )
            if dir_val is Direction.BIDIRECTIONAL:
                edges.append(
                    SlotsGraphEdge(
                        id=f"{sid_s}:reverse",
                        source_section_id=sid_s,
                        from_code=tc_s,
                        to_code=fc_s,
                        distance_km=dist_f,
                        gauge=gauge_val.value,
                        provenance=shared_prov,
                    )
                )

        metric_rows = con.execute(
            "SELECT station_code, betweenness_centrality "
            "FROM national_station_metrics WHERE dataset_version_id = ?",
            (ver_id,),
        ).fetchall()
        betweenness_map = {
            str(code): float(val)
            for code, val in metric_rows
            if val is not None
        }

        # Schedule & run indices loaded into compact __slots__ objects
        templates: dict[str, TemplateRecord] = {}
        for (
            num,
            name,
            cat,
            rake,
            livery,
            mask,
            orig,
            dest,
            c3d,
            v_from,
            v_to,
            d_prov,
        ) in con.execute(
            "SELECT train_number, name, category, rake_type, livery, run_days_bitmask, "
            "origin_code, destination_code, corridor_3d_ready, valid_from, valid_to, "
            "data_provenance FROM train_templates"
        ):
            t_num = sys.intern(str(num))
            templates[t_num] = SlotsTemplate(
                train_number=t_num,
                name=str(name),
                category=cast(TrainCategory, sys.intern(str(cat))),
                rake_type=sys.intern(str(rake)),
                livery=sys.intern(str(livery)),
                run_days_bitmask=int(mask),
                origin_code=sys.intern(str(orig)),
                destination_code=sys.intern(str(dest)),
                corridor_3d_ready=bool(c3d),
                valid_from=sys.intern(str(v_from)),
                valid_to=sys.intern(str(v_to)) if v_to is not None else None,
                data_provenance=cast(DataProvenance, sys.intern(str(d_prov))),
            )

        stops_by_train: dict[str, list[StopRecord]] = defaultdict(list)
        for num, seq, scode, is_halt, arr_m, dep_m, min_h, dist_km in con.execute(
            "SELECT train_number, seq, station_code, is_halt, arr_offset_min, dep_offset_min, "
            "min_halt_min, dist_km FROM train_template_stops ORDER BY train_number, seq"
        ):
            t_num = sys.intern(str(num))
            stops_by_train[t_num].append(
                SlotsStop(
                    train_number=t_num,
                    seq=int(seq),
                    station_code=sys.intern(str(scode)),
                    is_halt=bool(is_halt),
                    arr_offset_min=int(arr_m) if arr_m is not None else None,
                    dep_offset_min=int(dep_m) if dep_m is not None else None,
                    min_halt_min=int(min_h),
                    dist_km=float(dist_km),
                )
            )

        runs_by_train: dict[str, list[RunRecord]] = defaultdict(list)
        run_instances: list[RunRecord] = []
        for (
            num,
            sdate,
            status,
            last_st,
            last_ev,
            delay_m,
            conf,
            unc_km,
            src,
            upd,
        ) in con.execute(
            "SELECT train_number, start_date_ist, status, last_station_code, last_event_at, "
            "delay_min, confidence_tier, uncertainty_km, source, updated_at "
            "FROM train_run_instances"
        ):
            rec = SlotsRunInstance(
                train_number=sys.intern(str(num)),
                start_date_ist=sys.intern(str(sdate)),
                status=cast(RunStatus, sys.intern(str(status))),
                last_station_code=sys.intern(str(last_st)) if last_st is not None else None,
                last_event_at=str(last_ev) if last_ev is not None else None,
                delay_min=int(delay_m),
                confidence_tier=cast(ConfidenceTier, sys.intern(str(conf))),
                uncertainty_km=float(unc_km),
                source=sys.intern(str(src)),
                updated_at=sys.intern(str(upd)),
            )
            runs_by_train[rec.train_number].append(rec)
            run_instances.append(rec)

        events_by_run: dict[tuple[str, str], list[EventRecord]] = defaultdict(list)
        for ev_id, num, sdate, scode, ev_type, obs_at, delay_m, src, conf in con.execute(
            "SELECT id, train_number, start_date_ist, station_code, event_type, observed_at, "
            "delay_min, source, confidence FROM run_events"
        ):
            ev = SlotsRunEvent(
                id=str(ev_id),
                train_number=sys.intern(str(num)),
                start_date_ist=sys.intern(str(sdate)),
                station_code=sys.intern(str(scode)),
                event_type=cast(EventType, sys.intern(str(ev_type))),
                observed_at=str(obs_at),
                delay_min=int(delay_m),
                source=sys.intern(str(src)),
                confidence=sys.intern(str(conf)),
            )
            events_by_run[(ev.train_number, ev.start_date_ist)].append(ev)
    finally:
        con.close()
        if gc_was_enabled:
            gc.enable()
        gc.collect()

    db_lock = threading.Lock()
    ro_uri = f"file:{db_path}?mode=ro"

    def _load_section_to_runs() -> dict[str, list[RunRecord]]:
        section_to_trains: dict[str, set[str]] = defaultdict(set)
        with db_lock:
            lazy_con = sqlite3.connect(ro_uri, uri=True)
            try:
                for num, sids_json in lazy_con.execute(
                    "SELECT train_number, section_ids_json FROM train_route_legs"
                ):
                    t_num = sys.intern(str(num))
                    for sid in json.loads(str(sids_json)):
                        section_to_trains[sys.intern(str(sid))].add(t_num)
            finally:
                lazy_con.close()
        sec_runs: dict[str, list[RunRecord]] = defaultdict(list)
        for sid, train_nums in section_to_trains.items():
            for num in sorted(train_nums):
                sec_runs[sid].extend(runs_by_train.get(num, ()))
        return dict(sec_runs)

    def _row_to_leg(row: tuple[object, ...]) -> TrainRouteLeg:
        return TrainRouteLeg.model_construct(
            train_number=str(row[0]),
            from_seq=int(str(row[1])),
            to_seq=int(str(row[2])),
            from_code=str(row[3]),
            to_code=str(row[4]),
            section_ids=json.loads(str(row[5])),
            start_cum_km=float(str(row[6])),
            end_cum_km=float(str(row[7])),
            coordinates=_parse_linestring_wkt(str(row[8])),
            vertex_cum_km=json.loads(str(row[9])),
            graph_checksum=str(row[10]),
        )

    def _batch_leg_loader(
        keys: Sequence[tuple[str, int, int]],
    ) -> dict[tuple[str, int, int], TrainRouteLeg]:
        out: dict[tuple[str, int, int], TrainRouteLeg] = {}
        if not keys:
            return out
        with db_lock:
            lazy_con = sqlite3.connect(ro_uri, uri=True)
            try:
                chunk_size = 200
                for i in range(0, len(keys), chunk_size):
                    chunk = keys[i : i + chunk_size]
                    clauses = " OR ".join(
                        "(train_number = ? AND from_seq = ? AND to_seq = ?)"
                        for _ in chunk
                    )
                    params: list[object] = []
                    for tnum, fs, ts in chunk:
                        params.extend((tnum, fs, ts))
                    rows = lazy_con.execute(
                        "SELECT train_number, from_seq, to_seq, from_code, to_code, "
                        "section_ids_json, start_cum_km, end_cum_km, geom, vertex_cum_km_json, "
                        f"graph_checksum FROM train_route_legs WHERE {clauses}",
                        params,
                    ).fetchall()
                    for row in rows:
                        leg = _row_to_leg(row)
                        out[(leg.train_number, leg.from_seq, leg.to_seq)] = leg
            finally:
                lazy_con.close()
        return out

    def _train_legs_loader(train_number: str) -> dict[tuple[int, int], TrainRouteLeg]:
        out: dict[tuple[int, int], TrainRouteLeg] = {}
        with db_lock:
            lazy_con = sqlite3.connect(ro_uri, uri=True)
            try:
                rows = lazy_con.execute(
                    "SELECT train_number, from_seq, to_seq, from_code, to_code, "
                    "section_ids_json, start_cum_km, end_cum_km, geom, vertex_cum_km_json, "
                    "graph_checksum FROM train_route_legs WHERE train_number = ?",
                    (train_number,),
                ).fetchall()
                for row in rows:
                    leg = _row_to_leg(row)
                    out[(leg.from_seq, leg.to_seq)] = leg
            finally:
                lazy_con.close()
        return out

    def _train_leg_spans_loader(train_number: str) -> dict[tuple[int, int], SlotsLegSpan]:
        out: dict[tuple[int, int], SlotsLegSpan] = {}
        with db_lock:
            lazy_con = sqlite3.connect(ro_uri, uri=True)
            try:
                rows = lazy_con.execute(
                    "SELECT from_seq, to_seq, from_code, section_ids_json, "
                    "start_cum_km, end_cum_km FROM train_route_legs WHERE train_number = ?",
                    (train_number,),
                ).fetchall()
                for fseq, tseq, fcode, sids_json, s_km, e_km in rows:
                    f_i = int(fseq)
                    t_i = int(tseq)
                    out[(f_i, t_i)] = SlotsLegSpan(
                        from_seq=f_i,
                        to_seq=t_i,
                        from_code=sys.intern(str(fcode)),
                        section_ids=tuple(
                            sys.intern(str(s)) for s in json.loads(str(sids_json))
                        ),
                        start_cum_km=float(s_km),
                        end_cum_km=float(e_km),
                    )
            finally:
                lazy_con.close()
        return out
    sec_coords_cache: OrderedDict[str, list[tuple[float, float]]] = OrderedDict()
    sec_coords_cache_max = 8192

    def _section_coords_loader(sec_ids: Sequence[str]) -> dict[str, list[tuple[float, float]]]:
        out: dict[str, list[tuple[float, float]]] = {}
        missing: list[str] = []
        with db_lock:
            for sid in sec_ids:
                cached = sec_coords_cache.get(sid)
                if cached is not None:
                    sec_coords_cache.move_to_end(sid)
                    out[sid] = cached
                else:
                    missing.append(sid)
            if missing:
                lazy_con = sqlite3.connect(ro_uri, uri=True)
                try:
                    for i in range(0, len(missing), 400):
                        chunk = missing[i : i + 400]
                        placeholders = ", ".join("?" for _ in chunk)
                        rows = lazy_con.execute(
                            "SELECT section_id, coordinates_json FROM sections "
                            f"WHERE dataset_version_id = ? AND section_id IN ({placeholders})",
                            [ver_id, *chunk],
                        ).fetchall()
                        for sid_raw, coords_json in rows:
                            sid_s = str(sid_raw)
                            coords = [
                                (float(pt[0]), float(pt[1])) for pt in json.loads(str(coords_json))
                            ]
                            sec_coords_cache[sid_s] = coords
                            sec_coords_cache.move_to_end(sid_s)
                            while len(sec_coords_cache) > sec_coords_cache_max:
                                sec_coords_cache.popitem(last=False)
                            out[sid_s] = coords
                finally:
                    lazy_con.close()
        return out

    stats = GraphStatistics.model_construct(
        station_count=len(nodes),
        directed_edge_count=len(edges),
        weak_component_count=1,
        component_sizes=[len(nodes)],
        largest_component_size=len(nodes),
        isolated_station_count=0,
        component_policy="multi_component_allowed",
    )
    manifest = GraphBuildManifest.model_construct(
        format_version="1.0",
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        input_checksum=graph_hash,
        graph_checksum=graph_hash,
        statistics=stats,
        provenance=shared_prov,
    )
    snapshot = GraphSnapshot.model_construct(
        manifest=manifest,
        nodes=nodes,
        edges=cast(list[GraphEdge], edges),
    )
    overall_prov = _overall_provenance(templates)
    if overall_prov == "real_timetable":
        coverage_note = (
            "National railway geometry from OpenStreetMap (ODbL) "
            "with real Indian Railways schedules."
        )
    elif overall_prov == "synthetic_scale_fixture":
        coverage_note = (
            "National railway geometry from OpenStreetMap (ODbL) "
            "with synthetic scale benchmark fixture."
        )
    else:
        coverage_note = (
            "National railway geometry from OpenStreetMap (ODbL) "
            "with mixed real/synthetic fixture."
        )

    intelligence = GraphIntelligence(
        snapshot,
        "National India OSM + Wikidata rail graph (lazy SQLite runtime)",
        coverage_note,
        verify_checksum=False,
    )
    if betweenness_map and set(betweenness_map) == set(intelligence.nodes):
        intelligence.set_precomputed_betweenness(betweenness_map, approximate=True)

    bundle = ImportBundle.model_construct(
        dataset=DatasetVersion.model_construct(
            dataset=Dataset.model_construct(id=dataset_id, name="Railify National Network"),
            version=dataset_version,
            classification=classification,
            synthetic=synthetic_net,
            provenance=shared_prov,
        ),
        stations=stations,
        sections=cast(list[Section], sections),
    )

    radar_engine = RadarEngine.from_lazy_store(
        reference_time_ist=ref_ist,
        data_provenance=overall_prov,
        templates=templates,
        stops=dict(stops_by_train),
        runs=dict(runs_by_train),
        run_instances=run_instances,
        events=dict(events_by_run),
        section_to_runs={},
        section_runs_loader=_load_section_to_runs,
        batch_leg_loader=_batch_leg_loader,
        train_legs_loader=_train_legs_loader,
        train_leg_spans_loader=_train_leg_spans_loader,
    )

    return LoadedNationalRuntime(
        declared_graph=LoadedDeclaredGraph(
            intelligence=intelligence,
            source="materialized_snapshot",
            artifact_path=db_path,
        ),
        bundle=bundle,
        radar_engine=radar_engine,
        sections=sections,
        section_bboxes=section_bboxes,
        section_coords_loader=_section_coords_loader,
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        graph_checksum=graph_hash,
        synthetic_inputs=synthetic_net or overall_prov != "real_timetable",
        use_scope="pilot",
    )


def load_postgres_runtime(
    database_url: str,
    *,
    reference_time_ist: datetime | None = None,
) -> LoadedNationalRuntime:
    """Boot graph + lazy RadarEngine backed by PostgreSQL/PostGIS."""

    if not database_url.strip():
        raise RuntimeError("RAILIFY_DATABASE_URL must be set when RAILIFY_RUNTIME_BACKEND=postgres")

    ref_ist = reference_time_ist or datetime(2026, 7, 2, 14, 30, 0, tzinfo=IST)
    db_engine = create_database_engine(database_url)
    with Session(db_engine) as session:
        ver_rows = session.scalars(
            select(DatasetVersionRow).order_by(DatasetVersionRow.id)
        ).all()
        if not ver_rows:
            raise RuntimeError("No dataset_versions found in configured PostgreSQL database")
        net_ver = next(
            (r for r in ver_rows if "schedule" not in r.dataset_id.lower()),
            ver_rows[0],
        )
        shared_prov = Provenance.model_construct(
            source_name=net_ver.source_name,
            source_url=cast(AnyHttpUrl, net_ver.source_url),
            license=net_ver.license,
            retrieved_at=net_ver.retrieved_at,
            confidence=net_ver.confidence,
        )
        station_rows = session.scalars(
            select(StationRow)
            .where(StationRow.dataset_version_id == net_ver.id)
            .order_by(StationRow.code)
        ).all()
        section_rows = session.scalars(
            select(SectionRow)
            .where(SectionRow.dataset_version_id == net_ver.id)
            .order_by(SectionRow.section_id)
        ).all()
        metric_rows = session.scalars(
            select(NationalStationMetricRow).where(
                NationalStationMetricRow.dataset_version_id == net_ver.id
            )
        ).all()
        tpl_rows = session.scalars(select(TrainTemplateRow)).all()
        stop_rows = session.scalars(
            select(TrainTemplateStopRow).order_by(
                TrainTemplateStopRow.train_number, TrainTemplateStopRow.seq
            )
        ).all()
        run_rows = session.scalars(select(TrainRunInstanceRow)).all()
        ev_rows = session.scalars(select(RunEventRow)).all()
        leg_meta = session.execute(
            select(
                TrainRouteLegRow.train_number,
                TrainRouteLegRow.from_seq,
                TrainRouteLegRow.to_seq,
                TrainRouteLegRow.section_ids_json,
            )
        ).all()

    stations: list[Station] = []
    nodes: list[GraphNode] = []
    for st in station_rows:
        stations.append(
            Station.model_construct(
                id=st.station_id,
                code=st.code,
                name=st.name,
                state=State.model_construct(code=st.state_code, name=st.state_name),
                zone=Zone.model_construct(code=st.zone_code, name=st.zone_name),
                latitude=st.latitude,
                longitude=st.longitude,
                provenance=shared_prov,
            )
        )
        nodes.append(
            GraphNode.model_construct(
                code=st.code,
                name=st.name,
                latitude=st.latitude,
                longitude=st.longitude,
                state_code=st.state_code,
                zone_code=st.zone_code,
                provenance=shared_prov,
            )
        )

    sections: list[SectionRecord] = []
    section_bboxes: dict[str, tuple[float, float, float, float]] = {}
    edges: list[EdgeRecord] = []
    empty_geom = Geometry.model_construct(coordinates=[])
    for sec in section_rows:
        coords = [(float(pt[0]), float(pt[1])) for pt in json.loads(sec.coordinates_json)]
        gauge_val = Gauge(sec.gauge)
        dir_val = Direction(sec.direction)
        section_bboxes[sec.section_id] = line_bbox(coords)
        sections.append(
            SlotsSection(
                id=sec.section_id,
                from_code=sec.from_code,
                to_code=sec.to_code,
                gauge=gauge_val,
                direction=dir_val,
                distance_km=sec.distance_km,
                geometry=empty_geom,
                provenance=shared_prov,
            )
        )
        edges.append(
            SlotsGraphEdge(
                id=f"{sec.section_id}:forward",
                source_section_id=sec.section_id,
                from_code=sec.from_code,
                to_code=sec.to_code,
                distance_km=sec.distance_km,
                gauge=gauge_val.value,
                provenance=shared_prov,
            )
        )
        if dir_val is Direction.BIDIRECTIONAL:
            edges.append(
                SlotsGraphEdge(
                    id=f"{sec.section_id}:reverse",
                    source_section_id=sec.section_id,
                    from_code=sec.to_code,
                    to_code=sec.from_code,
                    distance_km=sec.distance_km,
                    gauge=gauge_val.value,
                    provenance=shared_prov,
                )
            )

    templates: dict[str, TemplateRecord] = {
        row.train_number: SlotsTemplate(
            train_number=row.train_number,
            name=row.name,
            category=cast(TrainCategory, row.category),
            rake_type=row.rake_type,
            livery=row.livery,
            run_days_bitmask=row.run_days_bitmask,
            origin_code=row.origin_code,
            destination_code=row.destination_code,
            corridor_3d_ready=row.corridor_3d_ready,
            valid_from=row.valid_from,
            valid_to=row.valid_to,
            data_provenance=cast(DataProvenance, row.data_provenance),
        )
        for row in tpl_rows
    }
    stops_by_train: dict[str, list[StopRecord]] = defaultdict(list)
    for stop_row in stop_rows:
        stops_by_train[stop_row.train_number].append(
            SlotsStop(
                train_number=stop_row.train_number,
                seq=stop_row.seq,
                station_code=stop_row.station_code,
                is_halt=stop_row.is_halt,
                arr_offset_min=stop_row.arr_offset_min,
                dep_offset_min=stop_row.dep_offset_min,
                min_halt_min=stop_row.min_halt_min,
                dist_km=stop_row.dist_km,
            )
        )
    runs_by_train: dict[str, list[RunRecord]] = defaultdict(list)
    run_instances: list[RunRecord] = []
    for run_row in run_rows:
        rec = SlotsRunInstance(
            train_number=run_row.train_number,
            start_date_ist=run_row.start_date_ist,
            status=cast(RunStatus, run_row.status),
            last_station_code=run_row.last_station_code,
            last_event_at=run_row.last_event_at,
            delay_min=run_row.delay_min,
            confidence_tier=cast(ConfidenceTier, run_row.confidence_tier),
            uncertainty_km=run_row.uncertainty_km,
            source=run_row.source,
            updated_at=run_row.updated_at,
        )
        runs_by_train[rec.train_number].append(rec)
        run_instances.append(rec)

    events_by_run: dict[tuple[str, str], list[EventRecord]] = defaultdict(list)
    for ev_row in ev_rows:
        ev = SlotsRunEvent(
            id=ev_row.id,
            train_number=ev_row.train_number,
            start_date_ist=ev_row.start_date_ist,
            station_code=ev_row.station_code,
            event_type=cast(EventType, ev_row.event_type),
            observed_at=ev_row.observed_at,
            delay_min=ev_row.delay_min,
            source=ev_row.source,
            confidence=ev_row.confidence,
        )
        events_by_run[(ev.train_number, ev.start_date_ist)].append(ev)

    section_to_trains: dict[str, set[str]] = defaultdict(set)
    for num, _fseq, _tseq, sids_json in leg_meta:
        for sid in json.loads(str(sids_json)):
            section_to_trains[str(sid)].add(str(num))

    section_to_runs: dict[str, list[RunRecord]] = defaultdict(list)
    for sid, train_nums in section_to_trains.items():
        for num in sorted(train_nums):
            section_to_runs[sid].extend(runs_by_train.get(num, ()))

    def _pg_row_to_leg(row: TrainRouteLegRow) -> TrainRouteLeg:
        return TrainRouteLeg.model_construct(
            train_number=row.train_number,
            from_seq=row.from_seq,
            to_seq=row.to_seq,
            from_code=row.from_code,
            to_code=row.to_code,
            section_ids=json.loads(row.section_ids_json),
            start_cum_km=row.start_cum_km,
            end_cum_km=row.end_cum_km,
            coordinates=_parse_linestring_wkt(row.geom),
            vertex_cum_km=json.loads(row.vertex_cum_km_json),
            graph_checksum=row.graph_checksum,
        )

    def _pg_batch_leg_loader(
        keys: Sequence[tuple[str, int, int]],
    ) -> dict[tuple[str, int, int], TrainRouteLeg]:
        out: dict[tuple[str, int, int], TrainRouteLeg] = {}
        if not keys:
            return out
        with Session(db_engine) as session:
            for i in range(0, len(keys), 200):
                chunk = keys[i : i + 200]
                rows = session.scalars(
                    select(TrainRouteLegRow).where(
                        tuple_(
                            TrainRouteLegRow.train_number,
                            TrainRouteLegRow.from_seq,
                            TrainRouteLegRow.to_seq,
                        ).in_(chunk)
                    )
                ).all()
                for row in rows:
                    leg = _pg_row_to_leg(row)
                    out[(leg.train_number, leg.from_seq, leg.to_seq)] = leg
        return out

    def _pg_train_legs_loader(train_number: str) -> dict[tuple[int, int], TrainRouteLeg]:
        with Session(db_engine) as session:
            rows = session.scalars(
                select(TrainRouteLegRow).where(TrainRouteLegRow.train_number == train_number)
            ).all()
        return {(r.from_seq, r.to_seq): _pg_row_to_leg(r) for r in rows}

    def _pg_train_leg_spans_loader(train_number: str) -> dict[tuple[int, int], SlotsLegSpan]:
        with Session(db_engine) as session:
            rows = session.execute(
                select(
                    TrainRouteLegRow.from_seq,
                    TrainRouteLegRow.to_seq,
                    TrainRouteLegRow.from_code,
                    TrainRouteLegRow.section_ids_json,
                    TrainRouteLegRow.start_cum_km,
                    TrainRouteLegRow.end_cum_km,
                ).where(TrainRouteLegRow.train_number == train_number)
            ).all()
        return {
            (r.from_seq, r.to_seq): SlotsLegSpan(
                from_seq=r.from_seq,
                to_seq=r.to_seq,
                from_code=sys.intern(r.from_code),
                section_ids=tuple(sys.intern(str(s)) for s in json.loads(r.section_ids_json)),
                start_cum_km=r.start_cum_km,
                end_cum_km=r.end_cum_km,
            )
            for r in rows
        }

    pg_sec_coords_cache: OrderedDict[str, list[tuple[float, float]]] = OrderedDict()
    pg_sec_lock = threading.Lock()

    def _pg_section_coords_loader(sec_ids: Sequence[str]) -> dict[str, list[tuple[float, float]]]:
        out: dict[str, list[tuple[float, float]]] = {}
        missing: list[str] = []
        with pg_sec_lock:
            for sid in sec_ids:
                cached = pg_sec_coords_cache.get(sid)
                if cached is not None:
                    pg_sec_coords_cache.move_to_end(sid)
                    out[sid] = cached
                else:
                    missing.append(sid)
            if missing:
                with Session(db_engine) as session:
                    for i in range(0, len(missing), 400):
                        chunk = missing[i : i + 400]
                        rows = session.execute(
                            select(SectionRow.section_id, SectionRow.coordinates_json).where(
                                SectionRow.dataset_version_id == net_ver.id,
                                SectionRow.section_id.in_(chunk),
                            )
                        ).all()
                        for sid_s, coords_json in rows:
                            coords = [
                                (float(pt[0]), float(pt[1])) for pt in json.loads(coords_json)
                            ]
                            pg_sec_coords_cache[sid_s] = coords
                            pg_sec_coords_cache.move_to_end(sid_s)
                            while len(pg_sec_coords_cache) > 8192:
                                pg_sec_coords_cache.popitem(last=False)
                            out[sid_s] = coords
        return out

    stats = GraphStatistics.model_construct(
        station_count=len(nodes),
        directed_edge_count=len(edges),
        weak_component_count=1,
        component_sizes=[len(nodes)],
        largest_component_size=len(nodes),
        isolated_station_count=0,
        component_policy="multi_component_allowed",
    )
    manifest = GraphBuildManifest.model_construct(
        format_version="1.0",
        dataset_id=net_ver.dataset_id,
        dataset_version=net_ver.version,
        input_checksum=net_ver.content_hash,
        graph_checksum=net_ver.content_hash,
        statistics=stats,
        provenance=shared_prov,
    )
    snapshot = GraphSnapshot.model_construct(
        manifest=manifest,
        nodes=nodes,
        edges=cast(list[GraphEdge], edges),
    )
    intelligence = GraphIntelligence(
        snapshot,
        "National PostgreSQL/PostGIS rail graph",
        "PostgreSQL/PostGIS canonical runtime network.",
        verify_checksum=False,
    )
    betweenness_map = {
        row.station_code: float(row.betweenness_centrality)
        for row in metric_rows
        if row.betweenness_centrality is not None
    }
    if betweenness_map and set(betweenness_map) == set(intelligence.nodes):
        intelligence.set_precomputed_betweenness(betweenness_map, approximate=True)

    bundle = ImportBundle.model_construct(
        dataset=DatasetVersion.model_construct(
            dataset=Dataset.model_construct(
                id=net_ver.dataset_id, name="Railify PostgreSQL Network"
            ),
            version=net_ver.version,
            classification=DataClassification(net_ver.classification),
            synthetic=net_ver.synthetic,
            provenance=shared_prov,
        ),
        stations=stations,
        sections=cast(list[Section], sections),
    )
    overall_prov = _overall_provenance(templates)
    radar_engine = RadarEngine.from_lazy_store(
        reference_time_ist=ref_ist,
        data_provenance=overall_prov,
        templates=templates,
        stops=dict(stops_by_train),
        runs=dict(runs_by_train),
        run_instances=run_instances,
        events=dict(events_by_run),
        section_to_runs=dict(section_to_runs),
        batch_leg_loader=_pg_batch_leg_loader,
        train_legs_loader=_pg_train_legs_loader,
        train_leg_spans_loader=_pg_train_leg_spans_loader,
    )
    return LoadedNationalRuntime(
        declared_graph=LoadedDeclaredGraph(
            intelligence=intelligence,
            source="materialized_snapshot",
            artifact_path=Path(net_ver.dataset_id),
        ),
        bundle=bundle,
        radar_engine=radar_engine,
        sections=sections,
        section_bboxes=section_bboxes,
        section_coords_loader=_pg_section_coords_loader,
        dataset_id=net_ver.dataset_id,
        dataset_version=net_ver.version,
        graph_checksum=net_ver.content_hash,
        synthetic_inputs=net_ver.synthetic or overall_prov != "real_timetable",
        use_scope="pilot",
    )
