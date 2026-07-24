from fastapi.testclient import TestClient

from app.main import app


def test_health_reports_service_state() -> None:
    response = TestClient(app).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "railify", "phase": "1"}


def test_home_serves_foundation_page() -> None:
    response = TestClient(app).get("/")

    assert response.status_code == 200
    assert "<h1>Railify</h1>" in response.text


def test_demo_network_exposes_provenance_and_licence() -> None:
    response = TestClient(app).get("/api/network/demo")

    assert response.status_code == 200
    body = response.json()
    assert body["validation"] == {"is_valid": True, "issues": []}
    assert body["dataset"]["classification"] == "open"
    assert body["stations"][0]["provenance"]["license"] == "ODbL-1.0"
    assert body["stations"][0]["provenance"]["source_url"].endswith("6131069513")
    assert "straight-line" in body["sections"][0]["provenance"]["confidence"]
