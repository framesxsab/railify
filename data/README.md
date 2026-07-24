# Demo data

`demo/north-central-demo.v1.json` contains two ODbL OpenStreetMap Indian
Railways station nodes retrieved through Overpass API on 2026-07-24. Its one
connecting section is a Railify-derived straight-line test link, not track
geometry or route distance. It must not be used for railway operations,
traveller advice, or national coverage claims.

Validate it from repository root:

```powershell
uv run python scripts/validate_demo_data.py
```

The next data milestone replaces this bounded source-derived fixture with a
reproducibly downloaded, licence-reviewed OSM/Geofabrik extract. Only then may
Railify present national geographic network coverage.
