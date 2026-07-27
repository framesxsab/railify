# Canonical database runbook

PostgreSQL/PostGIS stores immutable, provenance-bearing network versions.
FastAPI serves materialized snapshots, so database maintenance is outside the
request path.

## Local migration and import

Start only the local database:

```powershell
docker compose up -d database
$env:RAILIFY_DATABASE_URL = "postgresql+psycopg://railify:railify-local-only@127.0.0.1:5432/railify"
uv run alembic upgrade head
uv run python scripts/import_bundle_db.py `
  --bundle data/demo/north-central-demo.v1.json
```

The import prints its canonical content hash. Pin that exact value when
materializing a graph:

```powershell
uv run python scripts/build_graph_snapshot_from_db.py `
  --dataset-id railify-new-delhi-demo `
  --version 1.0.0 `
  --expected-content-hash "<hash printed by import>" `
  --output data/local/north-central-demo.graph.v1.json
```

Repeated identical imports return `already_imported`. Invalid topology is
recorded as quarantined without inserting network rows. Reusing a dataset ID
and semantic version with different content fails rather than overwriting
history.

## Spatial schema

The first Alembic migration enables PostGIS and creates:

- immutable datasets and dataset versions with classification, synthetic flag,
  content hash, licence, retrieval time, and provenance;
- station points and section LineStrings in SRID 4326;
- GIST indexes for station and section geometry;
- composite endpoint foreign keys that prevent sections referencing stations
  outside their dataset version;
- import-run evidence for accepted and quarantined bundles.

SQLite is used only for fast migration/import contract tests. Production
evidence requires running the same migration against PostgreSQL/PostGIS.

CI starts PostgreSQL 17 with PostGIS 3.5 and verifies migration, import, and
checksum-pinned graph materialization on every change. A local PostgreSQL 17 /
PostGIS 3.5 dump/restore drill also rebuilt the same pinned snapshot from a
fresh restore database. Repeat the drill with approved inputs and the target
host backup system before an operational release.

## Deployment

The Compose password is local-only. Managed deployments must inject a secret
database URL, restrict database network access, use separate migration and
runtime roles, run `alembic upgrade head` before the application rollout, and
back up PostgreSQL independently of graph artifacts. Never place credentials
in commands, logs, images, or committed environment files.
