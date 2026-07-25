from pathlib import Path

import pytest

from app.data_contracts import Gauge
from app.graph_snapshots import GraphBuildError
from app.osm_import import (
    OsmImportResult,
    import_osm_network,
    parse_gauge,
    sha256_file,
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
