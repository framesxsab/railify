import logging
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.data_contracts import load_forecast_evaluation, load_operational_history
from app.main import RATE_LIMIT_MAX_REQUESTS, SECURITY_HEADERS, STATIC_DIR, app, request_times


@pytest.fixture(autouse=True)
def clear_rate_limit_state() -> None:
    request_times.clear()
    with main_module.METRICS_LOCK:
        main_module.REQUEST_STATUS_COUNTS.clear()
        main_module.REQUEST_DURATION_SECONDS = 0.0
        main_module.REQUEST_OBSERVATION_COUNT = 0
        main_module.RATE_LIMITED_COUNT = 0
    yield
    request_times.clear()


def test_health_reports_service_state() -> None:
    response = TestClient(app).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "railify", "phase": "9"}
    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value


def test_readiness_reports_verified_graph_state() -> None:
    response = TestClient(app).get("/api/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["dataset_id"] == "railify-dual-corridor-v1"
    assert response.json()["coverage_label"] == "Phase 2 dual corridor (NDLS-CNB-PRYJ & SVDK-SINA)"
    assert response.json()["deployment_mode"] == "local"
    assert response.json()["data_use_scope"] == "pilot"
    assert response.json()["synthetic_inputs"] is True
    assert response.json()["snapshot_source"] in {"materialized_snapshot", "in_memory_rebuild"}


def test_metrics_exposes_bounded_low_cardinality_runtime_evidence() -> None:
    client = TestClient(app)
    assert client.get("/api/health").status_code == 200

    response = client.get("/api/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert 'railify_http_requests_total{status="200"} 1' in response.text
    assert "railify_http_request_duration_seconds_count 1" in response.text
    assert "railify_rate_limited_total 0" in response.text
    assert "path=" not in response.text


def test_configured_dataset_mismatch_fails_closed() -> None:
    history = load_operational_history(Path("data/demo/north-central-history.v1.json"))
    forecast = load_forecast_evaluation(
        Path("data/demo/north-central-forecast-evaluation.v2.json")
    )
    invalid_history = history.model_copy(
        update={
            "events": [history.events[0].model_copy(update={"station_code": "MISS"})]
        }
    )

    with pytest.raises(RuntimeError, match="unknown stations: MISS"):
        main_module.validate_runtime_datasets(
            main_module.DEMO_BUNDLE, invalid_history, forecast
        )


def test_static_only_runtime_disables_derived_layers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert (
        main_module.configured_optional_project_path("RAILIFY_HISTORY_PATH", "history.json")
        is not None
    )
    monkeypatch.setenv("RAILIFY_HISTORY_PATH", "")
    monkeypatch.setenv("RAILIFY_FORECAST_EVALUATION_PATH", "")

    assert (
        main_module.configured_optional_project_path("RAILIFY_HISTORY_PATH", "history.json")
        is None
    )
    assert main_module.configured_optional_project_path(
        "RAILIFY_FORECAST_EVALUATION_PATH", "forecast.json"
    ) is None
    main_module.validate_runtime_datasets(main_module.DEMO_BUNDLE, None, None)
    main_module.validate_deployment_configuration(
        "local",
        ("localhost",),
        main_module.GRAPH_DECLARATION,
        main_module.DEMO_BUNDLE,
        None,
        None,
    )


def test_disabled_derived_endpoints_explain_unavailability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "OPERATIONAL_ANALYTICS", None)
    monkeypatch.setattr(main_module, "FORECAST_EVALUATION", None)
    monkeypatch.setattr(main_module, "SCENARIO_ENGINE", None)
    client = TestClient(app)

    assert client.get("/api/analytics/summary").status_code == 503
    assert client.get("/api/analytics/summary").json()["detail"] == (
        "historical analytics input is not configured"
    )
    assert client.get("/api/forecasts/evaluation").status_code == 503
    assert client.post(
        "/api/scenarios/evaluate",
        json={
            "name": "Disabled history",
            "actions": [
                {
                    "kind": "maintenance_block",
                    "section_id": "section:NDLS-CSB",
                    "capacity_reduction_fraction": 0.25,
                }
            ],
        },
    ).status_code == 503


def test_configured_paths_cannot_escape_project_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAILIFY_GRAPH_MANIFEST", "../outside.json")

    with pytest.raises(ValueError, match="inside the project root"):
        main_module.configured_project_path("RAILIFY_GRAPH_MANIFEST", "unused.json")


def test_production_configuration_rejects_local_demo_and_synthetic_data() -> None:
    approved_hosts = ("railify.indianrail.gov.in",)
    operational_declaration = main_module.GRAPH_DECLARATION.model_copy(
        update={"use_scope": "operational", "approval_reference": "IR-DATA-APPROVAL-1"}
    )

    with pytest.raises(RuntimeError, match="deployed hostnames"):
        main_module.validate_deployment_configuration(
            "production",
            ("localhost",),
            operational_declaration,
            main_module.DEMO_BUNDLE,
            main_module.OPERATIONAL_HISTORY,
            main_module.FORECAST_DATASET,
        )
    with pytest.raises(RuntimeError, match="operational graph declaration"):
        main_module.validate_deployment_configuration(
            "production",
            approved_hosts,
            main_module.GRAPH_DECLARATION,
            main_module.DEMO_BUNDLE,
            main_module.OPERATIONAL_HISTORY,
            main_module.FORECAST_DATASET,
        )
    with pytest.raises(RuntimeError, match="refuses synthetic datasets"):
        main_module.validate_deployment_configuration(
            "production",
            approved_hosts,
            operational_declaration,
            main_module.DEMO_BUNDLE,
            main_module.OPERATIONAL_HISTORY,
            main_module.FORECAST_DATASET,
        )


def test_production_configuration_accepts_approved_non_synthetic_data() -> None:
    operational_declaration = main_module.GRAPH_DECLARATION.model_copy(
        update={"use_scope": "operational", "approval_reference": "IR-DATA-APPROVAL-1"}
    )
    network = main_module.DEMO_BUNDLE.model_copy(
        update={
            "dataset": main_module.DEMO_BUNDLE.dataset.model_copy(
                update={"synthetic": False}
            )
        }
    )
    history = main_module.OPERATIONAL_HISTORY.model_copy(
        update={
            "dataset": main_module.OPERATIONAL_HISTORY.dataset.model_copy(
                update={"synthetic": False}
            )
        }
    )
    forecast = main_module.FORECAST_DATASET.model_copy(
        update={
            "dataset": main_module.FORECAST_DATASET.dataset.model_copy(
                update={"synthetic": False}
            )
        }
    )

    main_module.validate_deployment_configuration(
        "production",
        ("railify.indianrail.gov.in",),
        operational_declaration,
        network,
        history,
        forecast,
    )


def test_home_serves_explorer_bundle() -> None:
    response = TestClient(app).get("/")

    if not (STATIC_DIR / "index.html").is_file():
        assert response.status_code == 503
        assert "npm run build" in response.text
        return

    assert response.status_code == 200
    assert "Railify · Graph Explorer" in response.text
    bundle = re.search(r'src="(?P<path>/assets/[^\"]+\.js)"', response.text)
    assert bundle is not None
    assert TestClient(app).get(bundle.group("path")).status_code == 200


def test_home_explains_when_the_source_frontend_has_not_been_built(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(main_module, "STATIC_DIR", tmp_path)

    response = TestClient(app).get("/")

    assert response.status_code == 503
    assert "npm run build" in response.text


def test_favicon_is_served_with_the_explorer() -> None:
    response = TestClient(app).get("/favicon.svg")

    if not (STATIC_DIR / "favicon.svg").is_file():
        assert response.status_code == 404
        return

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")


def test_demo_network_exposes_provenance_and_licence() -> None:
    response = TestClient(app).get("/api/network/current")

    assert response.status_code == 200
    body = response.json()
    assert body["validation"] == {"is_valid": True, "issues": []}
    assert body["dataset"]["classification"] == "open"
    assert body["stations"][0]["provenance"]["license"] == "ODbL-1.0"
    assert body["stations"][0]["provenance"]["source_url"].endswith("india.html")
    assert "Curved OSM" in body["sections"][0]["provenance"]["confidence"]


def test_demo_network_exposes_validation_issues(monkeypatch: pytest.MonkeyPatch) -> None:
    original = main_module.DEMO_BUNDLE
    invalid_section = original.sections[0].model_copy(
        update={"from_code": "NDLS", "id": "section:NDLS-ZZ", "to_code": "ZZ"}
    )
    monkeypatch.setattr(
        main_module,
        "DEMO_BUNDLE",
        original.model_copy(update={"sections": [invalid_section]}),
    )

    response = TestClient(app).get("/api/network/demo")

    assert response.status_code == 200
    assert response.json()["validation"] == {
        "is_valid": False,
        "issues": [
            {
                "severity": "error",
                "code": "unknown_section_endpoint",
                "message": "section references unknown station code(s): ZZ",
                "record_id": "section:NDLS-ZZ",
            }
        ],
    }


def test_station_code_input_is_bounded() -> None:
    response = TestClient(app).get(f"/api/stations/{'A' * 9}")

    assert response.status_code == 422


def test_static_requests_do_not_consume_public_api_quota() -> None:
    client = TestClient(app)
    for _ in range(RATE_LIMIT_MAX_REQUESTS):
        assert client.get("/").status_code in {200, 503}

    assert client.get("/api/health").status_code == 200


def test_rate_limit_logs_only_path_and_returns_retry_after(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = TestClient(app)
    caplog.set_level(logging.INFO, logger="railify.requests")
    assert client.get("/api/stations", params={"q": "do-not-log-this-value"}).status_code == 200
    for _ in range(RATE_LIMIT_MAX_REQUESTS - 1):
        assert client.get("/api/health").status_code == 200

    limited = client.get("/api/health")

    assert limited.status_code == 429
    assert limited.headers["retry-after"].isdigit()
    assert "do-not-log-this-value" not in caplog.text
    assert "status=429" in caplog.text


def test_rate_limit_client_state_is_lru_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "RATE_LIMIT_MAX_CLIENTS", 2)

    main_module.rate_limit_window("first").append(1.0)
    main_module.rate_limit_window("second").append(2.0)
    main_module.rate_limit_window("third").append(3.0)

    assert list(request_times) == ["second", "third"]


def test_unknown_host_is_rejected() -> None:
    response = TestClient(app).get("/api/health", headers={"host": "untrusted.example"})

    assert response.status_code == 400


def test_operational_analytics_exposes_fixture_limits_and_station_density() -> None:
    client = TestClient(app)

    summary = client.get("/api/analytics/summary")
    station = client.get("/api/analytics/stations/CSB")

    assert summary.status_code == 200
    assert summary.json()["coverage"]["label"] == "synthetic bounded history"
    assert summary.json()["section_utilisation"][0]["utilisation"] == 0.75
    assert station.status_code == 200
    assert station.json()["station_code"] == "CSB"


def test_connector_status_is_safe_and_disabled_by_default() -> None:
    response = TestClient(app).get("/api/connectors/status")

    assert response.status_code == 200
    assert response.json()["state"] == "disabled"
    assert response.json()["provider"] is None


def test_forecast_evaluation_refuses_to_release_synthetic_candidate() -> None:
    response = TestClient(app).get("/api/forecasts/evaluation")

    assert response.status_code == 200
    assert response.json()["release_status"] == "not_released"
    assert response.json()["candidate"] == "gradient-boosting-v1"
    assert response.json()["metric_gate_passed"] is True
    assert response.json()["registry"]["active_model_id"] is None


def test_scenario_endpoint_returns_an_estimate_without_mutating_sources() -> None:
    response = TestClient(app).post(
        "/api/scenarios/evaluate",
        json={
            "name": "Small block",
            "actions": [
                {
                    "kind": "maintenance_block",
                    "section_id": "section:NDLS-CSB",
                    "capacity_reduction_fraction": 0.25,
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["deltas"]["max_utilisation"] == 0.25
