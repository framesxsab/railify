import csv
import json
from pathlib import Path

import pytest

from app.data_contracts import Gauge
from app.graph_snapshots import GraphBuildError
from app.osm_import import (
    OsmImportResult,
    extract_station_candidates,
    import_osm_network,
    parse_gauge,
    sha256_file,
    write_station_candidate_review,
)

OSM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6" generator="railify-test">
  <node id="1" lat="28.0000" lon="77.0000">
    <tag k="railway" v="station"/>
    <tag k="ref" v="AA"/>
    <tag k="railway:ref" v="AA"/>
  </node>
  <node id="2" lat="28.0000" lon="77.0100"/>
  <node id="3" lat="28.0000" lon="77.0200">
    <tag k="railway" v="station"/>
    <tag k="ref" v="BB"/>
  </node>
  <node id="4" lat="28.0000" lon="77.0300"/>
  <node id="5" lat="28.0000" lon="77.0400">
    <tag k="railway" v="station"/>
    <tag k="ref" v="CC"/>
  </node>
  <way id="10">
    <nd ref="1"/>
    <nd ref="2"/>
    <nd ref="3"/>
    <nd ref="4"/>
    <nd ref="5"/>
    <tag k="railway" v="rail"/>
    <tag k="gauge" v="1676"/>
  </way>
</osm>
"""

STATION_MASTER = """code,name,state_code,state_name,zone_code,zone_name
AA,Alpha,DL,Delhi,NR,Northern Railway
BB,Beta,DL,Delhi,NR,Northern Railway
CC,Gamma,DL,Delhi,NR,Northern Railway
"""

CANDIDATE_OSM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6" generator="railify-test">
  <node id="1" lat="28.0000" lon="77.0000">
    <tag k="railway" v="station"/><tag k="ref" v="AA"/>
    <tag k="railway:ref" v="AA"/><tag k="name" v="Alpha"/>
  </node>
  <node id="2" lat="28.0100" lon="77.0100">
    <tag k="railway" v="halt"/><tag k="ref" v="DUP"/>
  </node>
  <node id="3" lat="29.0000" lon="78.0000">
    <tag k="railway" v="station"/><tag k="ref" v="DUP"/>
  </node>
  <node id="4" lat="28.0200" lon="77.0200">
    <tag k="railway" v="station"/><tag k="name" v="Needs code"/>
  </node>
  <node id="5" lat="28.0300" lon="77.0300"/>
  <node id="6" lat="28.0310" lon="77.0310"/>
  <way id="20">
    <nd ref="5"/><nd ref="6"/>
    <tag k="railway" v="station"/><tag k="ref" v="WW"/>
    <tag k="name" v="Way Station"/>
  </way>
</osm>
"""


def write_sources(tmp_path: Path) -> tuple[Path, Path]:
    osm_path = tmp_path / "railway.osm"
    station_master_path = tmp_path / "stations.csv"
    osm_path.write_text(OSM_XML, encoding="utf-8")
    station_master_path.write_text(STATION_MASTER, encoding="utf-8")
    return osm_path, station_master_path


def import_fixture(tmp_path: Path) -> OsmImportResult:
    osm_path, station_master_path = write_sources(tmp_path)
    return import_osm_network(
        osm_path,
        station_master_path,
        expected_osm_checksum=sha256_file(osm_path),
        expected_station_master_checksum=sha256_file(station_master_path),
        dataset_id="railify-osm-test",
        dataset_name="Railify OSM test",
        dataset_version="1.0.0",
        osm_source_url="https://www.openstreetmap.org/copyright",
        station_source_name="Approved station fixture",
        station_source_url="https://example.com/stations",
        station_source_license="test-only",
        retrieved_at="2026-07-25T00:00:00Z",
    )


def test_osm_import_compresses_track_nodes_to_adjacent_stations(
    tmp_path: Path,
) -> None:
    result = import_fixture(tmp_path)

    assert result.station_master_count == 3
    assert result.matched_station_count == 3
    assert result.missing_station_codes == []
    assert result.railway_node_count == 5
    assert result.railway_way_count == 1
    assert [station.code for station in result.bundle.stations] == ["AA", "BB", "CC"]
    assert [section.id for section in result.bundle.sections] == [
        "section:AA-BB",
        "section:BB-CC",
    ]
    assert all(section.gauge is Gauge.BROAD for section in result.bundle.sections)
    assert all(section.distance_km > 1 for section in result.bundle.sections)


def test_osm_import_rejects_checksum_drift(tmp_path: Path) -> None:
    osm_path, station_master_path = write_sources(tmp_path)

    with pytest.raises(GraphBuildError, match="OSM input checksum mismatch"):
        import_osm_network(
            osm_path,
            station_master_path,
            expected_osm_checksum="0" * 64,
            expected_station_master_checksum=sha256_file(station_master_path),
            dataset_id="railify-osm-test",
            dataset_name="Railify OSM test",
            dataset_version="1.0.0",
            osm_source_url="https://www.openstreetmap.org/copyright",
            station_source_name="Approved station fixture",
            station_source_url="https://example.com/stations",
            station_source_license="test-only",
            retrieved_at="2026-07-25T00:00:00Z",
        )


def test_osm_import_fails_when_station_coverage_is_below_gate(
    tmp_path: Path,
) -> None:
    osm_path, station_master_path = write_sources(tmp_path)
    station_master_path.write_text(
        STATION_MASTER + "DD,Delta,DL,Delhi,NR,Northern Railway\n",
        encoding="utf-8",
    )

    with pytest.raises(GraphBuildError, match="75.000%.*below 100.000%.*DD"):
        import_osm_network(
            osm_path,
            station_master_path,
            expected_osm_checksum=sha256_file(osm_path),
            expected_station_master_checksum=sha256_file(station_master_path),
            dataset_id="railify-osm-test",
            dataset_name="Railify OSM test",
            dataset_version="1.0.0",
            osm_source_url="https://www.openstreetmap.org/copyright",
            station_source_name="Approved station fixture",
            station_source_url="https://example.com/stations",
            station_source_license="test-only",
            retrieved_at="2026-07-25T00:00:00Z",
        )


def test_osm_gauge_parser_never_assumes_missing_gauge_is_broad() -> None:
    assert parse_gauge("1676") is Gauge.BROAD
    assert parse_gauge("1000") is Gauge.METER
    assert parse_gauge("762;610") is Gauge.NARROW
    assert parse_gauge(None, "narrow_gauge") is Gauge.NARROW
    assert parse_gauge(None, "rail") is Gauge.UNKNOWN


def test_station_candidate_export_includes_nodes_ways_and_review_failures(
    tmp_path: Path,
) -> None:
    osm_path = tmp_path / "candidates.osm"
    csv_path = tmp_path / "candidates.csv"
    report_path = tmp_path / "quality.json"
    osm_path.write_text(CANDIDATE_OSM_XML, encoding="utf-8")

    result = extract_station_candidates(
        osm_path,
        expected_osm_checksum=sha256_file(osm_path),
    )
    write_station_candidate_review(
        result,
        csv_path=csv_path,
        report_path=report_path,
    )

    assert len(result.candidates) == 5
    assert result.node_count == 4
    assert result.way_count == 1
    assert result.coded_candidate_count == 4
    assert result.missing_code_count == 1
    assert result.duplicate_codes == ["DUP"]
    with csv_path.open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    assert {row["osm_type"] for row in rows} == {"node", "way"}
    assert next(row for row in rows if row["code"] == "")["review_status"] == (
        "needs_review"
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["approval_status"] == "not_approved"
    assert report["candidate_checksum"] == result.candidate_checksum


def test_osm_import_accepts_station_identity_on_a_way(tmp_path: Path) -> None:
    osm_path = tmp_path / "way-station.osm"
    master_path = tmp_path / "stations.csv"
    osm_path.write_text(
        """<osm version="0.6">
<node id="1" lat="28" lon="77"/>
<node id="2" lat="28" lon="77.001"/>
<node id="3" lat="28" lon="77.01"><tag k="railway" v="station"/><tag k="ref" v="BB"/></node>
<way id="20"><nd ref="1"/><nd ref="2"/><tag k="railway" v="station"/><tag k="ref" v="AA"/></way>
<way id="10"><nd ref="1"/><nd ref="2"/><nd ref="3"/>
<tag k="railway" v="rail"/><tag k="gauge" v="1676"/></way>
</osm>""",
        encoding="utf-8",
    )
    master_path.write_text(
        """code,name,state_code,state_name,zone_code,zone_name
AA,Alpha,DL,Delhi,NR,Northern Railway
BB,Beta,DL,Delhi,NR,Northern Railway
""",
        encoding="utf-8",
    )

    result = import_osm_network(
        osm_path,
        master_path,
        expected_osm_checksum=sha256_file(osm_path),
        expected_station_master_checksum=sha256_file(master_path),
        dataset_id="railify-way-station",
        dataset_name="Way station fixture",
        dataset_version="1.0.0",
        osm_source_url="https://www.openstreetmap.org/copyright",
        station_source_name="Approved station fixture",
        station_source_url="https://example.com/stations",
        station_source_license="test-only",
        retrieved_at="2026-07-25T00:00:00Z",
    )

    assert [station.code for station in result.bundle.stations] == ["AA", "BB"]


def test_osm_import_rejects_ambiguous_station_ref(tmp_path: Path) -> None:
    osm_path, master_path = write_sources(tmp_path)
    osm_path.write_text(
        OSM_XML.replace(
            '<node id="2" lat="28.0000" lon="77.0100"/>',
            '<node id="2" lat="28.0000" lon="77.0100"><tag k="railway" '
            'v="station"/><tag k="ref" v="AA"/></node>',
        ),
        encoding="utf-8",
    )

    with pytest.raises(GraphBuildError, match="station code AA is ambiguous"):
        import_osm_network(
            osm_path,
            master_path,
            expected_osm_checksum=sha256_file(osm_path),
            expected_station_master_checksum=sha256_file(master_path),
            dataset_id="railify-osm-test",
            dataset_name="Railify OSM test",
            dataset_version="1.0.0",
            osm_source_url="https://www.openstreetmap.org/copyright",
            station_source_name="Approved station fixture",
            station_source_url="https://example.com/stations",
            station_source_license="test-only",
            retrieved_at="2026-07-25T00:00:00Z",
        )


def test_osm_import_bounds_snap_distance(tmp_path: Path) -> None:
    osm_path, master_path = write_sources(tmp_path)

    with pytest.raises(GraphBuildError, match="at most 5 km"):
        import_osm_network(
            osm_path,
            master_path,
            expected_osm_checksum=sha256_file(osm_path),
            expected_station_master_checksum=sha256_file(master_path),
            dataset_id="railify-osm-test",
            dataset_name="Railify OSM test",
            dataset_version="1.0.0",
            osm_source_url="https://www.openstreetmap.org/copyright",
            station_source_name="Approved station fixture",
            station_source_url="https://example.com/stations",
            station_source_license="test-only",
            retrieved_at="2026-07-25T00:00:00Z",
            max_snap_distance_km=5.1,
        )
