# Railify

Open-source graph intelligence for Indian Railways: reproducible station and
section graphs, explainable routing, and provenance-aware analytics.

> Status: Phase 2 static graph pipeline with a bounded demo corridor. No
> source-derived national network, live operational data, delay forecasts, or
> planning recommendations are shipped yet.

## Run locally

```powershell
uv sync --all-groups
uv run uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000`. API health: `GET /api/health`.

## Principles

- Decision support only; never railway dispatch or safety control.
- Open code does not mean every upstream data source is redistributable.
- Every future dataset and derived result must retain provenance and licence.
- Build static, reproducible graph intelligence before live integrations or ML.

Read [implementation plan](docs/IMPLEMENTATION_PLAN.md),
[data policy](data/POLICY.md), [demo-data boundary](data/README.md), and
[contributing guide](CONTRIBUTING.md).

Build the checksum-pinned demo graph with:

```powershell
uv run python scripts/build_graph_snapshot.py
```

## Verification

```powershell
uv run ruff check .
uv run mypy app
uv run pytest
```
