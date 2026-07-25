import json

import pytest

from app.release_verification import (
    ProbeResponse,
    ReleaseVerificationError,
    verify_deployment,
)

CHECKSUM = "a" * 64
SECURITY_HEADERS = {
    "content-security-policy": "default-src 'self'; frame-ancestors 'none'",
    "permissions-policy": "camera=()",
    "referrer-policy": "no-referrer",
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
}


def response(body: dict[str, object] | None = None) -> ProbeResponse:
    return ProbeResponse(
        status=200,
        headers=SECURITY_HEADERS,
        body=json.dumps(body or {}).encode(),
    )


def production_fetcher(url: str) -> ProbeResponse:
    if url.endswith("/api/health"):
        return response({"status": "ok", "service": "railify", "phase": "9"})
    if url.endswith("/api/ready"):
        return response(
            {
                "status": "ready",
                "deployment_mode": "production",
                "synthetic_inputs": False,
                "dataset_id": "india-approved",
                "graph_checksum": CHECKSUM,
                "coverage_label": "approved coverage",
            }
        )
    if url.endswith("/api/graph"):
        return response({"graph_checksum": CHECKSUM})
    return response()


def test_release_verifier_proves_production_identity_and_headers() -> None:
    evidence = verify_deployment(
        "https://railify.example",
        expected_dataset_id="india-approved",
        expected_graph_checksum=CHECKSUM,
        fetcher=production_fetcher,
    )

    assert evidence.deployment_mode == "production"
    assert evidence.dataset_id == "india-approved"
    assert evidence.statuses == {
        "/api/health": 200,
        "/api/ready": 200,
        "/api/graph": 200,
        "/": 200,
    }
    assert "strict-transport-security" in evidence.verified_security_headers


def test_release_verifier_rejects_http_for_production() -> None:
    with pytest.raises(ReleaseVerificationError, match="requires HTTPS"):
        verify_deployment(
            "http://railify.example",
            expected_dataset_id="india-approved",
            expected_graph_checksum=CHECKSUM,
            fetcher=production_fetcher,
        )


def test_release_verifier_rejects_checksum_drift() -> None:
    with pytest.raises(ReleaseVerificationError, match="readiness graph checksum"):
        verify_deployment(
            "https://railify.example",
            expected_dataset_id="india-approved",
            expected_graph_checksum="b" * 64,
            fetcher=production_fetcher,
        )


def test_release_verifier_rejects_missing_security_header() -> None:
    def missing_hsts(url: str) -> ProbeResponse:
        result = production_fetcher(url)
        return ProbeResponse(
            status=result.status,
            headers={
                key: value
                for key, value in result.headers.items()
                if key != "strict-transport-security"
            },
            body=result.body,
        )

    with pytest.raises(ReleaseVerificationError, match="strict-transport-security"):
        verify_deployment(
            "https://railify.example",
            expected_dataset_id="india-approved",
            expected_graph_checksum=CHECKSUM,
            fetcher=missing_hsts,
        )
