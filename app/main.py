from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.data_contracts import load_bundle, validate_bundle

APP_DIR = Path(__file__).parent
DEMO_BUNDLE = load_bundle(APP_DIR.parent / "data" / "demo" / "north-central-demo.v1.json")

app = FastAPI(
    title="Railify",
    version="0.0.1",
    description="Open-source, provenance-aware railway graph intelligence.",
)


@app.get("/api/health", tags=["operations"])
def health() -> dict[str, str]:
    return {"status": "ok", "service": "railify", "phase": "1"}


@app.get("/api/network/demo", tags=["network"])
def demo_network() -> dict[str, object]:
    report = validate_bundle(DEMO_BUNDLE)
    return {
        "dataset": DEMO_BUNDLE.dataset.model_dump(mode="json"),
        "stations": [station.model_dump(mode="json") for station in DEMO_BUNDLE.stations],
        "sections": [section.model_dump(mode="json") for section in DEMO_BUNDLE.sections],
        "validation": {"is_valid": report.is_valid, "issues": []},
    }


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(APP_DIR / "static" / "index.html")
