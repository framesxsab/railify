# Contributing

Use a focused branch and include tests for non-trivial behaviour.

Before opening a pull request:

```powershell
uv run ruff check .
uv run mypy app
uv run pytest
```

Do not commit secrets, personal data, or payloads from controlled Indian
Railways systems. Document source, licence, retrieval date, and transformation
for every dataset or derived artifact.
