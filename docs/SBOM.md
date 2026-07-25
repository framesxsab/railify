# SBOM generation

Generate dependency evidence from locked manifests at release time:

```powershell
uv export --frozen --no-dev --format requirements-txt --output-file output/sbom-python.txt
Set-Location frontend
npm.cmd ls --all --json | Out-File ..\output\sbom-node.json -Encoding utf8
```

`uv.lock` and `frontend/package-lock.json` are authoritative locked inputs.
Publish generated files with the release, not as manually maintained claims.
