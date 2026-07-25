# Contributing

Use a focused branch and include tests for non-trivial behaviour.

Before opening a pull request:

```powershell
uv run ruff check .
uv run mypy app
uv run pytest
uv run python scripts/build_graph_snapshot.py
Set-Location frontend
npm.cmd ci
npm.cmd run lint
npm.cmd run build
Set-Location ..
docker compose config --quiet
```

Do not commit secrets, personal data, or payloads from controlled Indian
Railways systems. Document source, licence, retrieval date, and transformation
for every dataset or derived artifact.
